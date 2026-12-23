# Store Operations Agent

A FastAPI-based operations agent built on top of `store_api` (`store-ops-starter-kit`) that investigates revenue and traffic anomalies, enforces deterministic policy checks at tool dispatch, pauses for durable human-in-the-loop (HITL) review, verifies mutations via read-back, and reports partial failures honestly[cite: 7].

## Architecture & Deterministic Boundaries

- **Mock Store API (`store_api.app:app`, port `8100`):** Seeded 30-day catalog (20 SKUs across `audio`, `home_office`, and `accessories`), metrics, change history, and fault injectors (`429`, validation errors, silent price drops, and eventual consistency lag)[cite: 4, 7].
- **Agent API (`api.main:app`, port `8002`):** FastAPI service backed by SQLite (`agent_state.db`) for durable run state, proposals, review decisions, and ordered event traces[cite: 7].
- **Deterministic vs. model responsibilities:**
  - **Deterministic code:** Snapshot retrieval, read-only SQL/analysis execution, `evaluate_policy()` gating (`allow` / `ask` / `block`), durable HITL pause/resume persistence, `429` retry with backoff, post-write read-back verification, status polling, and partial-failure reporting[cite: 7].
  - **LLM layer:** Tool selection, SQL drafting, diagnostic summaries, and plan revisions after rejection feedback—isolated behind the provider boundary so `mock` or live models can be swapped without changing policy or state invariants[cite: 7].

## Setup & Run

### 1. Mock Store API (`:8100`)
```powershell
cd "<path-to-repo>\store-ops-starter-kit - 01"
.\.venv\Scripts\python.exe -m uvicorn store_api.app:app --host 127.0.0.1 --port 8100
```

### 2. Agent API (`:8002`)
```powershell
cd "<path-to-repo>\store-ops-starter-kit - 01"
$env:STORE_API_BASE_URL = "http://127.0.0.1:8100"
$env:LLM_PROVIDER = "mock"
.\.venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8002
```

### 3. Smoke Test & Example Requests / Responses
```powershell
$body = '{"request":"Revenue is down about 20% recently even though traffic is roughly flat. Find out why and fix it."}'
$run = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8002/runs" -ContentType "application/json" -Body $body
$run | ConvertTo-Json -Depth 6
Invoke-RestMethod -Uri "http://127.0.0.1:8002/runs/$($run.run_id)/events" | ConvertTo-Json -Depth 6
```

```bash
curl -s -X POST http://127.0.0.1:8002/runs \
  -H "Content-Type: application/json" \
  -d '{"request":"Revenue is down about 20% recently even though traffic is roughly flat. Find out why and fix it."}'
```

Example `GET /runs/{id}/report` while still running or awaiting review (`409 Conflict`):
```json
{
  "detail": "Run is still running or awaiting review."
}
```

Example `GET /runs/{id}/report` after completion (grounded summary from `run_da11228fe2`):
```json
{
  "run_id": "run_da11228fe2",
  "status": "completed",
  "stage": "no_writes_needed",
  "proposals_pending_review": 0,
  "blocked_by_policy": [
    {
      "tool_name": "update_price",
      "args": { "product_id": "SKU-019", "price": 10.0, "reason": "test_oos_discount" },
      "rule_id": "MAX_PRICE_JUMP",
      "reason": "Price change exceeds 30%"
    }
  ],
  "executed": [],
  "failed": []
}
```

## Policy Rules & Analysis Sandbox Limits

- **Dispatch policy (`evaluate_policy()`):**
  - `allow`: Read-only and analysis calls[cite: 7].
  - `ask`: Write calls requiring human approval[cite: 7].
  - `block`: Unsafe writes enforced in code regardless of model output (price below `unit_cost`, single-step price change `> 30%` via `MAX_PRICE_JUMP`, restock orders `> $5,000`, and discounting out-of-stock SKUs such as `SKU-019`)[cite: 4, 7].
- **Analysis runner boundaries:** Read-only SQL blocks table mutations, but does not substitute for full sandboxing against heavy scans, query complexity, or schema/alias mismatches (for example, `views` returned `null` in the mock stub trace below)[cite: 7].
- **Grounded numbers:** Final reports should reference values returned by SQL/tool outputs rather than model arithmetic; verify in tests/evals that reported SKUs and aggregates match the seeded snapshot[cite: 4, 7].

## Verification & Latest Results

- **SQL schema fix (`agent/llm.py`):** Updated `MockLLMClient` from `SUM(page_views)` to `SUM(sessions)` to match `metrics (date, product_id, sku, category, sessions, orders, units, revenue)`[cite: 7].
- **Store API check:** `pytest` was not installed in `.venv` during the last verification run; verified directly with exit code `0`[cite: 7]:
  ```powershell
  .\.venv\Scripts\python.exe tests\test_store_api.py
  $LASTEXITCODE
  ```
- **Eval suite status (to fill with exact CI/local run output):** Add your single-command eval invocation here (for example, `.\.venv\Scripts\python.exe -m unittest ...` or `pytest` after installing `dev` extras) and paste the pass/fail output covering:
  1. Seeded diagnosis accuracy (`SKU` IDs and metrics)[cite: 4]
  2. Policy blocks (below `unit_cost`, `> 30%` jump, OOS discount on `SKU-019`)[cite: 4, 7]
  3. Resilience (`429` backoff, eventual consistency polling, `first_write` retry)[cite: 4]
  4. Honest failure reporting under `silent_price_fail_mode="always"`[cite: 4]
  5. Grounded-numbers check against seed data[cite: 4]

## Trace Walkthrough (`run_da11228fe2`)

- `run_created` & `snapshot_fetched`: Loaded 20 products, 600 metric rows, and 4 history rows[cite: 3, 7].
- `llm_call` (turn 1) -> `policy` (`READ_ALLOW`) -> `tool_call` (`run_sql`): Returned `SKU-007`, `SKU-019`, `SKU-006`, `SKU-018`, and `SKU-020` (`views` was `null` in this stub output)[cite: 3, 7].
- `llm_call` (turn 2) -> `policy` (`block`, `MAX_PRICE_JUMP`): Blocked the `SKU-019` price drop (`10.0`, `test_oos_discount`) before execution[cite: 3, 7].
- `llm_call` (turn 3): Recorded final summary (`proposals_pending_review: 0`, `executed: []`, `failed: []`)[cite: 3, 7].

## API Surface

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `POST` | `/runs` | Start a run and return `run_id`[cite: 4, 7] |
| `GET` | `/runs/{id}` | Get run status, stage, and proposals[cite: 4, 7] |
| `GET` | `/runs/{id}/events` | List ordered run events[cite: 4, 7] |
| `POST` | `/runs/{id}/review` | Approve, edit, or reject proposals and resume[cite: 4, 7] |
| `GET` | `/runs/{id}/report` | Return final report (`409` while running or awaiting review)[cite: 4, 7] |

## What I'd Improve Next & Trade-Offs

- **Shopify / production gaps:** Real storefronts introduce OAuth/token rotation, stricter GraphQL cost-based throttling, webhook-driven eventual consistency, multi-location inventory reservations, and non-atomic partial rollbacks (requiring compensating writes or manual incident queues).
- **Key trade-offs:** SQLite (`agent_state.db`) keeps local HITL persistence simple and zero-config, at the cost of concurrent writer locking and horizontal scaling; the deterministic stub (`mock` LLM) makes policy/fault regression checks repeatable, though it can mask prompt/schema drift unless paired with live-model smoke evals[cite: 3, 4, 7].

## Repository Structure

- `agent/` — Analytics, policy engine, and LLM client[cite: 7]
- `api/` — FastAPI app and endpoints[cite: 7]
- `store_api/` — Mock Store API and seeded data[cite: 7]
- `tests/` — Verification script (`test_store_api.py`)[cite: 7]
- `traces/` — Saved execution traces[cite: 7]
