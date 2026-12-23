import json
import time
import uuid
from pathlib import Path
from typing import Any

from agent.analysis import ReadOnlyStoreAnalytics
from agent.db import StoreDB, utc_now
from agent.llm import AnthropicLLMClient
from agent.policy import PolicyDecision, evaluate_policy
from agent.store_client import StoreClient

SYSTEM_PROMPT = """You are a Store Operations Agent for Express Analytics.
Investigate store revenue drops using verified data and read-only SQL—never guess numbers.
1. Fetch products, metrics, and change history using read tools.
2. Run SQL queries via run_sql to compute exact revenue/traffic trends and identify affected SKUs.
3. Propose concrete fixes using propose_write_action (do NOT assume writes execute immediately; they require policy checks and human approval).
4. Once proposals are ready, provide a concise grounded summary of your findings.
"""

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "run_sql",
        "description": "Execute a read-only SELECT/WITH SQL query over the fetched 'products' and 'metrics' tables.",
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
        },
    },
    {
        "name": "propose_write_action",
        "description": "Propose a store write for policy evaluation and human approval.",
        "input_schema": {
            "type": "object",
            "properties": {
                "tool_name": {
                    "type": "string",
                    "enum": ["update_price", "update_status", "create_restock_order"],
                },
                "args": {"type": "object"},
                "evidence": {"type": "string"},
                "reasoning": {"type": "string"},
            },
            "required": ["tool_name", "args", "evidence", "reasoning"],
        },
    },
]


class StoreOpsAgentLoop:
    def __init__(
        self,
        db: StoreDB,
        store: StoreClient,
        llm: AnthropicLLMClient,
        traces_dir: str = "traces",
    ) -> None:
        self.db = db
        self.store = store
        self.llm = llm
        self.traces_dir = Path(traces_dir)
        self.traces_dir.mkdir(parents=True, exist_ok=True)

    def _set_run_state(
        self,
        run_id: str,
        status: str,
        stage: str,
        report: dict[str, Any] | None = None,
    ) -> None:
        with self.db._connect() as conn:
            conn.execute(
                """
                UPDATE runs
                SET status = ?, stage = ?, report_json = COALESCE(?, report_json), updated_at = ?
                WHERE id = ?
                """,
                (status, stage, json.dumps(report) if report is not None else None, utc_now(), run_id),
            )

    def _find_product(self, products: list[dict], product_id: str | None) -> dict | None:
        if not product_id:
            return None
        for p in products:
            pid = p.get("id") or p.get("product_id")
            if pid == product_id or p.get("sku") == product_id:
                return p
        return None

    def investigate_and_propose(self, run_id: str, request_text: str, max_turns: int = 8) -> dict[str, Any]:
        self._set_run_state(run_id, "running", "fetching_snapshot")

        t0 = time.perf_counter()
        products = self.store.list_products()
        metrics = self.store.get_metrics()
        history = self.store.get_change_history()
        self.db.append_event(
            run_id,
            "snapshot_fetched",
            {
                "product_count": len(products),
                "metric_rows": len(metrics.get("metrics", metrics) if isinstance(metrics, dict) else metrics),
                "history_rows": len(history.get("history", history) if isinstance(history, dict) else history),
            },
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

        analytics = ReadOnlyStoreAnalytics(products, metrics)
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": (
                    f"Manager request: {request_text}\n"
                    f"Catalog SKUs available: {[p.get('sku') or p.get('id') for p in products[:20]]}"
                ),
            }
        ]

        proposals_created: list[dict[str, Any]] = []
        blocked_actions: list[dict[str, Any]] = []
        summary_text = ""

        for turn in range(max_turns):
            self._set_run_state(run_id, "running", f"llm_turn_{turn + 1}")
            t_llm = time.perf_counter()
            resp = self.llm.chat(system=SYSTEM_PROMPT, messages=messages, tools=TOOLS_SCHEMA)
            llm_ms = int((time.perf_counter() - t_llm) * 1000)

            self.db.append_event(
                run_id,
                "llm_call",
                {"turn": turn + 1, "text": resp.text, "tool_calls": [tc.name for tc in resp.tool_calls]},
                latency_ms=llm_ms,
                tokens_in=resp.tokens_in,
                tokens_out=resp.tokens_out,
            )

            if resp.text:
                summary_text = resp.text

            if not resp.tool_calls:
                break

            assistant_blocks: list[dict[str, Any]] = []
            if resp.text:
                assistant_blocks.append({"type": "text", "text": resp.text})
            for tc in resp.tool_calls:
                assistant_blocks.append(
                    {"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments}
                )
            messages.append({"role": "assistant", "content": assistant_blocks})

            tool_results: list[dict[str, Any]] = []
            for tc in resp.tool_calls:
                if tc.name == "run_sql":
                    sql = tc.arguments.get("sql", "")
                    policy_res = evaluate_policy("run_sql", {"sql": sql})
                    self.db.append_event(run_id, "policy", policy_res.model_dump())
                    try:
                        rows = analytics.query(sql)
                        result_payload = {"rows": rows, "row_count": len(rows)}
                    except Exception as exc:
                        result_payload = {"error": str(exc)}
                    self.db.append_event(run_id, "tool_call", {"tool": "run_sql", "result": result_payload})
                    tool_results.append(
                        {"type": "tool_result", "tool_use_id": tc.id, "content": json.dumps(result_payload)}
                    )

                elif tc.name == "propose_write_action":
                    tool_name = tc.arguments["tool_name"]
                    args = dict(tc.arguments.get("args", {}))
                    evidence = tc.arguments.get("evidence", "")
                    reasoning = tc.arguments.get("reasoning", "")
                    product_id = args.get("product_id")
                    product = self._find_product(products, product_id)

                    policy_res = evaluate_policy(tool_name, args, product=product)
                    self.db.append_event(
                        run_id,
                        "policy",
                        {"tool_name": tool_name, "product_id": product_id, **policy_res.model_dump()},
                    )

                    if policy_res.decision == PolicyDecision.BLOCK:
                        blocked_item = {
                            "tool_name": tool_name,
                            "args": args,
                            "rule_id": policy_res.rule_id,
                            "reason": policy_res.reason,
                        }
                        blocked_actions.append(blocked_item)
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tc.id,
                                "content": json.dumps({"status": "blocked", **blocked_item}),
                            }
                        )
                        continue

                    prop_id = f"prop_{uuid.uuid4().hex[:8]}"
                    with self.db._connect() as conn:
                        conn.execute(
                            """
                            INSERT INTO proposals (
                                id, run_id, tool_name, args_json, evidence, reasoning,
                                policy_decision, review_status, execution_status
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 'pending')
                            """,
                            (
                                prop_id,
                                run_id,
                                tool_name,
                                json.dumps(args),
                                evidence,
                                reasoning,
                                policy_res.decision.value,
                            ),
                        )
                    proposal_rec = {"id": prop_id, "tool_name": tool_name, "args": args}
                    proposals_created.append(proposal_rec)
                    self.db.append_event(run_id, "proposal_created", proposal_rec)
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tc.id,
                            "content": json.dumps({"status": "queued_for_approval", "proposal_id": prop_id}),
                        }
                    )

            messages.append({"role": "user", "content": tool_results})

        next_status = "awaiting_review" if proposals_created else "completed"
        next_stage = "pending_human_review" if proposals_created else "no_writes_needed"
        report = {
            "summary": summary_text,
            "proposals_pending_review": len(proposals_created),
            "blocked_by_policy": blocked_actions,
            "executed": [],
            "failed": [],
        } if not proposals_created else None

        self._set_run_state(run_id, next_status, next_stage, report=report)
        self.export_trace(run_id)
        return {"run_id": run_id, "status": next_status, "proposals": proposals_created}

    def execute_reviewed_proposals(self, run_id: str) -> dict[str, Any]:
        self._set_run_state(run_id, "executing", "applying_approved_writes")
        products = self.store.list_products()

        with self.db._connect() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            rows = conn.execute("SELECT * FROM proposals WHERE run_id = ?", (run_id,)).fetchall()

        succeeded: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []

        for row in rows:
            prop_id = row["id"]
            review_status = row["review_status"]
            tool_name = row["tool_name"]
            args = json.loads(row["args_json"])

            if review_status == "rejected":
                rejected.append({"proposal_id": prop_id, "comment": row["reviewer_comment"]})
                continue

            if review_status not in {"approve", "edit"}:
                continue

            product = self._find_product(products, args.get("product_id"))
            policy_res = evaluate_policy(tool_name, args, product=product)
            if policy_res.decision == PolicyDecision.BLOCK:
                err = {"proposal_id": prop_id, "tool_name": tool_name, "error": policy_res.reason}
                failed.append(err)
                self._mark_proposal_execution(prop_id, "failed", err)
                self.db.append_event(run_id, "execution_blocked", err)
                continue

            t_exec = time.perf_counter()
            if tool_name == "update_price":
                res = self.store.set_price_verified(args["product_id"], float(args["price"]))
            elif tool_name == "update_status":
                res = self.store.set_status_verified(args["product_id"], str(args["status"]))
            elif tool_name == "create_restock_order":
                order = self.store.create_restock_order(args)
                res = {"ok": True, "order": order}
            else:
                res = {"ok": False, "error": f"Unsupported tool {tool_name}"}

            exec_ms = int((time.perf_counter() - t_exec) * 1000)
            self.db.append_event(run_id, "readback", {"proposal_id": prop_id, **res}, latency_ms=exec_ms)

            if res.get("ok"):
                self._mark_proposal_execution(prop_id, "succeeded", res)
                succeeded.append({"proposal_id": prop_id, "tool_name": tool_name, "result": res})
            else:
                self._mark_proposal_execution(prop_id, "failed", res)
                failed.append({"proposal_id": prop_id, "tool_name": tool_name, "error": res})

        final_status = "partial_failure" if failed else "completed"
        report = {
            "request": run["request"] if run else "",
            "overall_success": len(failed) == 0,
            "succeeded_count": len(succeeded),
            "failed_count": len(failed),
            "rejected_count": len(rejected),
            "succeeded": succeeded,
            "failed": failed,
            "rejected": rejected,
        }
        self._set_run_state(run_id, final_status, "finished", report=report)
        self.export_trace(run_id)
        return report

    def _mark_proposal_execution(self, prop_id: str, status: str, readback: dict[str, Any]) -> None:
        with self.db._connect() as conn:
            conn.execute(
                "UPDATE proposals SET execution_status = ?, readback_json = ? WHERE id = ?",
                (status, json.dumps(readback), prop_id),
            )

    def export_trace(self, run_id: str) -> Path:
        with self.db._connect() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            proposals = conn.execute("SELECT * FROM proposals WHERE run_id = ?", (run_id,)).fetchall()
            events = conn.execute("SELECT * FROM events WHERE run_id = ? ORDER BY seq ASC", (run_id,)).fetchall()
        trace = {
            "run": dict(run) if run else None,
            "proposals": [dict(p) for p in proposals],
            "events": [dict(e) for e in events],
        }
        out_path = self.traces_dir / f"{run_id}.json"
        out_path.write_text(json.dumps(trace, indent=2), encoding="utf-8")
        return out_path
