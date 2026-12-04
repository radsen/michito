# 🚨 URGENT — P0 INCIDENT & REMEDIATION PLAN: DR Zero-Yield, Unchecked Pre-Payment & HITL Alert Storm

> **Priority:** `P0 — BLOCKER / URGENT` (Tackle FIRST thing tomorrow / Monday morning before any live traffic or demos!)  
> **Incident Reference:** Staging Order `ord_20261204_f595c7` (`2026-12-04 18:16–18:22`)  
> **Client Impact:** Buyer (`Andres Londoño`, `auxiliar.operaciones@tinkko.com`) was allowed to complete a Wompi payment of **`$276,592 COP`** for an order with **`0/50` verified leads**, received *"Deliverables unlocked"*, hit HTTP 404 on CSV/PDF download (`prospects.csv` & `executive_dossier.pdf` missing in `michito-staging-deliverables`), and triggered **8 duplicate P1 HITL alerts** in 2 minutes.  
> **Status:** Root causes verified line-by-line · Ready for immediate implementation.

---

## 1. Incident Timeline (`ord_20261204_f595c7`)

- **Prompt:** *"Deseo 100 proveedores en el pais de la republica dominicana que vendan lockers o casilleros para empresa, estos proveedores pueden estar en cualquier parte de la republica dominicana"*
- **18:16** — Order created (`status="intake_submitted"`, `verified_yield=0`), Slack feed erroneously displayed `City: Medellín` and `Requested Leads: 50` (down from 100), and API immediately issued a live Wompi `integrity_signature` for `$276,592 COP`.
- **18:19** — Wompi payment confirmed (`Transaction Id: 12229217-1796426374-51126`). Webhook marked order `paid` and announced *"Deliverables unlocked"* despite `delivery.csv_path = None` and `verified_yield = 0`.
- **18:20–18:22** — **8 duplicate** `[P1 - HITL REVIEW]` Slack cards fired (`hitl_ord_20261204_f595c7_b72833`, `_ad075d`, `_52c3ce`, `_681eb9`, `_6a8b94`, `_ee6436`, `_1ad21b`, `_5909e5`), all reporting `Coverage: Santo Domingo (DO) | Yield: 0/50 (Reviewed: 0, Rejected: 0)`.
- **18:22** — Buyer attempted to download CSV and PDF 3 times → HTTP 404 (`MISSING DELIVERABLE DOWNLOAD ATTEMPT`).

---

## 2. Verified Root Causes (Exact File & Line References)

### Bug #1 (P0 — Financial / Trust Blocker): Checkout Allowed Payment Before Leads Existed
1. **Hardcoded Fake Depth Probe for Non-CO Countries:**
   - `backend/src/entrypoints/api/main.py:586-588` (`probe_prospecting_depth`) never probes Dominican Republic (`DO`) or Ecuador (`EC`). It returns hardcoded `local_sample = 35` and `national_sample = 200`, misleading buyers AND capping 100-lead prompts down to `recommended_max = 50`.
2. **Wompi Integrity Signature Generated on `verified_yield = 0`:**
   - `backend/src/entrypoints/api/main.py:1095-1126` (`POST /api/v1/orders`) and `main.py:1218-1225` (`GET /api/v1/orders/{order_id}`) emit a live Wompi `integrity_signature` immediately on `status="intake_submitted"` before harvesting completes.
3. **Blind "Deliverables Unlocked" on Webhook:**
   - `backend/src/entrypoints/api/main.py:1753-1807` (`POST /api/v1/webhooks/wompi`) unconditionally unlocks the order and sends *"Deliverables unlocked"* even when `delivery.csv_path` is `None` and `verified_yield == 0`.

### Bug #2 (P0 — Infinite Retry / Alert Storm): 8 Duplicate HITL Tickets in 2 Minutes
1. **`mark_processing` Is Not an Atomic Lock:**
   - `backend/src/adapters/db/sql_order_adapter.py:552` includes `"processing"` in the allowed transitions (`order_obj.status not in (..., "processing", "paid")`). Concurrent workers/requests all pass the lock simultaneously!
2. **`fetch_queued_orders` Ignores `pending_hitl_review` on Paid Orders:**
   - `backend/src/adapters/db/sql_order_adapter.py:433-436` matches `or_(status == "paid", payment_status == "approved")` + `delivery_csv_path IS NULL`. Even after `mark_pending_hitl_review()` sets `status = "pending_hitl_review"`, `payment_status` stays `"approved"`, causing the worker to re-pick the order endlessly.
3. **Download Endpoint Re-Runs Harvester Synchronously:**
   - `backend/src/entrypoints/api/main.py:1593-1596` (`GET /api/v1/orders/{order_id}/download/{file_type}`) invokes `daemon.process_order(order)` inline on every failed download click.
4. **Zero HITL Deduplication per Order:**
   - `backend/src/adapters/db/sql_order_adapter.py:2445` generates a fresh `hitl_{order_id}_{uuid[:6]}` every time without checking whether an `open` HITL review already exists for `order_id`.

### Bug #3 (P0 — Data Engine): Why Dominican Republic (`DO`) Returned `0/50` (`Reviewed: 0, Rejected: 0`)
1. **`DgcpDrAdapter` Scans Only 5 Unfiltered Recent Contract Pages:**
   - `backend/src/adapters/registries/dominican_republic/dgcp_dr_adapter.py:173-215` calls `GET /contratos?page=1..5&limit=100` (500 newest generic government contracts across the country) with **no server-side search/rubro parameter**, then filters in Python memory for `"lockers"` / `"casilleros"`.
   - `dgcp_dr_adapter.py:82-87` silently catches all HTTP/timeout/403/429 errors and returns `{}` with zero logging.
2. **`DgiiRncAdapter` Always Returns `[]` in Staging/Prod:**
   - `backend/src/adapters/registries/dominican_republic/dgii_rnc_adapter.py:29` defaults `DGII_USE_LIVE_API="false"`, and synthetic fallbacks are disabled in staging/prod.

### Bug #4 (P1 — Intake Parsing & Reporting)
1. **National Scope Detection Is Colombia-Only:**
   - `backend/src/entrypoints/api/main.py:971-976` and `backend/src/entrypoints/workers/order_worker_daemon.py:343-348` miss phrases like *"cualquier parte de la republica dominicana"*, collapsing national DR queries down to `Santo Domingo (DO)`.
2. **Slack Intake Feed Hardcodes Fallback `City: Medellín`:**
   - `backend/src/entrypoints/api/main.py:1071` reads `order_obj.get("city") or "Medellín"`, whereas `city` is stored under `order_obj["request"]["city"]`.

---

## 3. Execution Plan (Priority Order — Tomorrow / Monday First Thing)

### Step 1 — P0 Pre-Payment Guard & Honest UX (Zero Charged-Without-Leads Orders)
- [ ] **`main.py` (`POST /api/v1/orders`, `GET /api/v1/orders/{order_id}`):** Only compute and return Wompi `integrity_signature` when `status in ("awaiting_payment", "ready_for_review")` **AND** `verified_yield > 0` **AND** deliverables exist (`csv_path` or GCS blob verified).
- [ ] **Web Client (`clients/web`):** Disable/hide Wompi Checkout until `status === "awaiting_payment"` and `verified_yield > 0`. If a paid order ever enters `pending_hitl_review`, render a clear *"Auditoría prioritaria / Garantía de reembolso 100%"* banner instead of broken CSV/PDF download buttons.
- [ ] **`main.py` (`POST /api/v1/webhooks/wompi`):** If `APPROVED` arrives for an order with `verified_yield == 0` / no deliverables, fire a `P0 — PAID ORDER WITHOUT DELIVERABLES (REFUND/FULFILL REQUIRED)` alert instead of claiming *"Deliverables unlocked"*.

### Step 2 — P0 Atomic Locking, Queue Safety & HITL Deduplication
- [ ] **`sql_order_adapter.py` (`mark_processing`):** Remove `"processing"` and `"pending_hitl_review"` from allowed source statuses; use an atomic conditional `UPDATE ... WHERE order_id = :id AND status IN (...)` and require `rowcount == 1`.
- [ ] **`sql_order_adapter.py` (`fetch_queued_orders`):** Explicitly exclude `OrderModel.status.in_(["processing", "pending_hitl_review", "failed", "completed", "fulfilled"])` even when `payment_status == "approved"`.
- [ ] **`sql_order_adapter.py` (`create_hitl_review_item`) & `order_worker_daemon.py`:** Enforce at most **1 open HITL review item per `order_id`** (upsert/update counters if already open; suppress duplicate P1 Slack cards).
- [ ] **`main.py` (`GET /api/v1/orders/{order_id}/download/{file_type}`):** Remove inline `daemon.process_order(order)` on download clicks; return `409 Conflict` if order is `pending_hitl_review` or `processing`.

### Step 3 — P0/P1 Fix Dominican Republic (`DO`) Sourcing & Honest Depth Probe
- [ ] **`dgcp_dr_adapter.py`:**
  - Log HTTP errors/timeouts/status codes explicitly in `_query_api`.
  - Query DGCP's **Supplier Directory (`/proveedores`)** and server-side rubro/keyword filters instead of scanning only 5 unindexed pages of `/contratos`.
  - Support `city="Nacional"` / `"all"` across all Dominican provinces.
- [ ] **DGII Bulk RNC Lakehouse Ingestion (`dgii_rnc_adapter.py` + ingestion script):**
  - Index the official public **DGII RNC active taxpayer catalog** (`RNC`, `razon_social`, `nombre_comercial`, `actividad_economica`, `estado`) into Michito's PostgreSQL `companies` table for fast, nationwide DR full-text + CIIU lookup (especially for commercial niches like lockers/furniture that rarely appear in the latest 500 gov contracts).
- [ ] **`main.py` (`POST /api/v1/prospecting/probe-depth`):** Replace hardcoded `local_sample = 35, national_sample = 200` for `DO`/`EC` with real Lakehouse + live registry count queries.

### Step 4 — P1 Parsing Fixes & Automated Regression Tests
- [ ] **Country-Agnostic National Scope (`main.py` & `order_worker_daemon.py`):** Elevate `geographic_scope = "national"` for *"cualquier parte"*, *"todo el país"*, *"toda la república"*, *"república dominicana"* (without specific city), *"todo ecuador"*, etc.
- [ ] **Fix Slack Feed City (`main.py:1071`):** Read `(order_obj.get("request") or {}).get("city") or order_obj.get("city")`.
- [ ] **Regression Tests (`backend/tests/`):**
  1. `test_no_wompi_signature_when_zero_yield_or_intake_submitted`
  2. `test_mark_processing_atomic_lock_and_hitl_deduplication` (concurrent calls + `fetch_queued_orders` skips `pending_hitl_review` even when `payment_status == "approved"`)
  3. `test_dr_national_lockers_prompt_parsing_and_honest_depth_probe`

---

## 4. Immediate Staging Cleanup Note
- Verify staging order `ord_20261204_f595c7` was a test/QA Wompi sandbox transaction (`12229217-1796426374-51126`) and resolve/dismiss its 8 open staging HITL records once Step 2 is deployed.
