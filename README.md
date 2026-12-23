
# Store Operations Agent

A FastAPI-based operations agent built on top of `store_api` (`store-ops-starter-kit`) that investigates revenue and traffic anomalies, enforces deterministic policy checks at tool dispatch, pauses for durable human-in-the-loop (HITL) review, verifies mutations via read-back, and reports partial failures honestly.

## Architecture & Deterministic Boundaries

- **Mock Store API (`store_api.app:app`, port `8100`):** Seeded 30-day catalog (20 SKUs across `audio`, `home_office`, and `accessories`), metrics, change history, and fault injectors (`429`, validation errors, silent price drops, and eventual consistency lag).
- **Agent API (`api.main:app`, port `8002`):** FastAPI service backed by SQLite (`agent_state.db`) for durable run state, proposals, review decisions, and ordered event traces.
- **Deterministic vs. model responsibilities:**
  - **Deterministic code:** Snapshot retrieval, read-only SQL/analysis execution, `evaluate_policy()` gating (`allow` / `ask` / `block`), durable HITL pause/resume persistence, `429` retry with backoff, post-write read-back verification, status polling, and partial-failure reporting.
  - **LLM layer:** Tool selection, SQL drafting, diagnostic summaries, and plan revisions after rejection feedback—isolated behind the provider boundary so `mock` or live models can be swapped without changing policy or state invariants.

## Setup & Run

### 1. Mock Store API (`:8100`)
```powershell
cd "C:\Users\user\OneDrive\Desktop\Express Analytics\store-ops-starter-kit"
.\.venv\Scripts\python.exe -m uvicorn store_api.app:app --host 127.0.0.1 --port 8100
2. Agent API (:8002)
cd "C:\Users\user\OneDrive\Desktop\Express Analytics\store-ops-starter-kit"
$env:STORE_API_BASE_URL="[http://127.0.0.1:8100](http://127.0.0.1:8100)"
$env:LLM_PROVIDER="mock"
.\.venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8002
3. Smoke Test
$body = '{"request":"Revenue is down about 20% recently even though traffic is roughly flat. Find out why and fix it."}'
$run = Invoke-RestMethod -Method Post -Uri "[http://127.0.0.1:8002/runs](http://127.0.0.1:8002/runs)" -ContentType "application/json" -Body $body$run | ConvertTo-Json -Depth 6
Invoke-RestMethod -Uri "[http://127.0.0.1:8002/runs/$($run.run_id)/events](http://127.0.0.1:8002/runs/$($run.run_id)/events)" | ConvertTo-Json -Depth 6
curl -s -X POST [http://127.0.0.1:8002/runs](http://127.0.0.1:8002/runs) \
  -H "Content-Type: application/json" \
  -d '{"request":"Revenue is down about 20% recently even though traffic is roughly flat. Find out why and fix it."}'
Policy Rules & Analysis Sandbox Limits
Dispatch policy (evaluate_policy()):
allow: Read-only and analysis calls.
ask: Write calls requiring human approval.
block: Unsafe writes enforced in code regardless of model output:
Price below unit_cost
Single-step price change exceeding 30% (MAX_PRICE_JUMP)
Restock order totaling over $5,000
Discounting an out-of-stock SKU (e.g., SKU-019)
Analysis runner boundaries: Read-only SQL blocks table mutations, but does not substitute for full sandboxing against heavy scans, query complexity, or schema/alias mismatches (for example, views returned null in the mock stub trace below).
Verification & Latest Results
SQL schema fix (agent/llm.py): Updated MockLLMClient from SUM(page_views) to SUM(sessions) to match metrics (date, product_id, sku, category, sessions, orders, units, revenue).
Store API check: pytest is not installed in .venv; verified directly with exit code 0:
.\.venv\Scripts\python.exe tests\test_store_api.py
$LASTEXITCODE
Latest trace (run_da11228fe2): Completed with status: "completed", stage: "no_writes_needed", 8 ordered events (seq 1–8), 5 SQL rows returned with no column error, and MAX_PRICE_JUMP blocking update_price on SKU-019 (price: 10.0, reason: "test_oos_discount").
Trace Walkthrough (run_da11228fe2)
run_created & snapshot_fetched: Loaded 20 products, 600 metric rows, and 4 history rows.
llm_call (turn 1) → policy (READ_ALLOW) → tool_call (run_sql): Returned SKU-007, SKU-019, SKU-006, SKU-018, and SKU-020 (views was null in this stub output).
llm_call (turn 2) → policy (block, MAX_PRICE_JUMP): Blocked the SKU-019 price drop before execution.
llm_call (turn 3): Recorded final summary (proposals_pending_review: 0, executed: [], failed: []).
API Surface
Method	Endpoint	Purpose
POST	/runs	Start a run and return run_id
GET	/runs/{id}	Get run status, stage, and proposals
GET	/runs/{id}/events	List ordered run events
POST	/runs/{id}/review	Approve, edit, or reject proposals and resume
GET	/runs/{id}/report	Return final report (409 while running or awaiting review)
Repository Structure
agent/ — Analytics, policy engine, and LLM client
api/ — FastAPI app and endpoints
store_api/ — Mock Store API and seeded data
tests/ — Verification script (test_store_api.py)
traces/ — Saved execution traces