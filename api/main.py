import json
import os
import uuid
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from agent.db import StoreDB, utc_now
from agent.llm import AnthropicLLMClient
from agent.loop import StoreOpsAgentLoop
from agent.policy import PolicyDecision, evaluate_policy
from agent.store_client import StoreClient

app = FastAPI(title="Store Ops Agent API")

db = StoreDB("agent_state.db")
store = StoreClient(os.getenv("STORE_API_BASE_URL", "http://127.0.0.1:8001"))
llm = AnthropicLLMClient()
loop = StoreOpsAgentLoop(db=db, store=store, llm=llm)


class CreateRunRequest(BaseModel):
    request: str


class ReviewDecision(BaseModel):
    proposal_id: str
    action: str  # "approve" | "edit" | "reject"
    edited_args: dict | None = None
    comment: str | None = None


class ReviewRequest(BaseModel):
    decisions: list[ReviewDecision]


@app.post("/runs")
def create_run(body: CreateRunRequest):
    run_id = f"run_{uuid.uuid4().hex[:10]}"
    now = utc_now()
    with db._connect() as conn:
        conn.execute(
            "INSERT INTO runs (id, request, status, stage, report_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, body.request, "running", "starting", None, now, now),
        )
    db.append_event(run_id, "run_created", {"request": body.request})
    return loop.investigate_and_propose(run_id, body.request)


@app.get("/runs/{run_id}")
def get_run(run_id: str):
    with db._connect() as conn:
        run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        proposals = conn.execute("SELECT * FROM proposals WHERE run_id = ?", (run_id,)).fetchall()
    return {
        "id": run["id"],
        "request": run["request"],
        "status": run["status"],
        "stage": run["stage"],
        "proposals": [dict(p) for p in proposals],
    }


@app.get("/runs/{run_id}/events")
def get_events(run_id: str):
    with db._connect() as conn:
        run = conn.execute("SELECT id FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        rows = conn.execute("SELECT * FROM events WHERE run_id = ? ORDER BY seq ASC", (run_id,)).fetchall()
    return [
        {
            "seq": r["seq"],
            "event_type": r["event_type"],
            "payload": json.loads(r["payload_json"]),
            "latency_ms": r["latency_ms"],
            "tokens_in": r["tokens_in"],
            "tokens_out": r["tokens_out"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


@app.post("/runs/{run_id}/review")
def review_run(run_id: str, body: ReviewRequest):
    with db._connect() as conn:
        run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")

        for d in body.decisions:
            prop = conn.execute(
                "SELECT * FROM proposals WHERE id = ? AND run_id = ?",
                (d.proposal_id, run_id),
            ).fetchone()
            if not prop:
                raise HTTPException(status_code=404, detail=f"Proposal {d.proposal_id} not found")

            final_args = json.loads(prop["args_json"])
            if d.action == "edit" and d.edited_args is not None:
                final_args = d.edited_args
                policy_res = evaluate_policy(prop["tool_name"], final_args)
                if policy_res.decision == PolicyDecision.BLOCK:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Edited proposal blocked by policy ({policy_res.rule_id}): {policy_res.reason}",
                    )

            conn.execute(
                """
                UPDATE proposals
                SET review_status = ?,
                    reviewer_comment = ?,
                    args_json = ?
                WHERE id = ? AND run_id = ?
                """,
                (d.action, d.comment, json.dumps(final_args), d.proposal_id, run_id),
            )

    db.append_event(run_id, "review_submitted", {"decisions": [d.model_dump() for d in body.decisions]})
    report = loop.execute_reviewed_proposals(run_id)
    return {"run_id": run_id, "status": "completed" if report["overall_success"] else "partial_failure", "report": report}


@app.get("/runs/{run_id}/report")
def get_report(run_id: str):
    with db._connect() as conn:
        run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        if run["status"] in {"running", "awaiting_review", "executing"}:
            raise HTTPException(status_code=409, detail="Run is not finished yet")
    return {
        "run_id": run["id"],
        "status": run["status"],
        "report": json.loads(run["report_json"]) if run["report_json"] else {"summary": "No report generated yet."},
    }
