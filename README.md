# InvoiceFlow AI

**Scenario (assumption):** Meridian Components, a mid-size company, receives about 400 vendor invoices a month as PDFs by email, and a 2-person AP team matches each one to a PO sheet by hand. InvoiceFlow AI takes the PDF and returns **Approve / Hold / Reject** with reasons, evidence, a next step and a drafted email. Design in one line: **the LLM reads, plain code decides, everything is logged.**

End-to-end Accounts Payable (AP) invoice processing automation built for the **Zamp AI Solutions Analyst Case Study (PS-1: Finance / AP — Invoice Processing)**.

InvoiceFlow AI accepts real invoice PDFs (clean digital or scanned images), extracts structured fields with **Google Gemini**, runs a **deterministic Python rules engine** against vendor master data and Purchase Orders (POs), commits approved balances atomically to a PO ledger, drafts vendor follow-up emails, and streams every stage live to the UI.

* **Live App:** https://invoiceflow-ai-ufez.onrender.com
* **Health Check:** https://invoiceflow-ai-ufez.onrender.com/api/health
* **GitHub Repository:** https://github.com/kavya-agraw-7/invoiceflow-ai
* **Current Version:** `v1.1.0`

> **Hosting note:** The live link runs on Render's Free tier (`Docker`, single service). Inactive instances spin down, so the first visit can take ~50 seconds or longer to wake up. Disk storage is ephemeral across spin-downs and redeploys; on startup, the app automatically re-seeds the baseline 5 vendors and 5 purchase orders. `ENABLE_DEMO_RESET` is set to `false` on the public instance so reviewers do not accidentally wipe another reviewer's test runs.

---

## Why This Design

AP teams deal with messy, inconsistent vendor PDFs alongside strict procurement rules. Pure LLM workflows risk hallucinating numbers or making inconsistent financial decisions, while pure rule engines break on varied layouts and scanned documents. InvoiceFlow AI separates the two responsibilities:

1. **Multimodal LLM (`google-genai`)** handles unstructured perception—reading digital and scanned PDFs without guessing smudged values.
2. **Deterministic Python rules engine + SQLite transactions** handles financial logic—exact decimal math, tolerance bands, duplicate checks, tax validation, optimistic-locked PO commits, and immutable audit snapshots.

---

## End-to-End Process Map (6 Stages)

```text
  PDF Upload / Sample Selection
               │
               ▼
        ┌─────────────┐
        │  1. INGEST  │  Validate %PDF header, size (≤20 MB), structure, SHA-256 hash
        └──────┬──────┘
               ▼
        ┌─────────────┐
        │  2. EXTRACT │  Gemini multimodal extraction (or fixture mode in TEST_MODE)
        └──────┬──────┘  Flags scanned PDFs; leaves unreadable fields as null
               ▼
        ┌─────────────┐
        │ 3. VALIDATE │  Required fields, date sanity, tax/line-item math, vendor/alias & Tax ID checks
        └──────┬──────┘
               ▼
        ┌─────────────┐
        │  4. MATCH   │  4-tier duplicate checks, PO lookup (explicit/implied), split-PO balance
        └──────┬──────┘
               ▼
        ┌─────────────┐
        │  5. DECIDE  │  APPROVE / HOLD / REJECT + frozen snapshot + atomic PO ledger commit
        └──────┬──────┘
               ▼
        ┌─────────────┐
        │  6. NOTIFY  │  Generate local draft vendor email + reasoning & audit trail export
        └─────────────┘
```

| Stage | What Happens | Key Decision Points & Guards | Output |
| --- | --- | --- | --- |
| **1. INGEST** | Accepts an uploaded PDF (chunked read, max 20 MB) or selected sample PDF, inspects PDF structure (`max_pdf_pages=15`), stores file safely, and records SHA-256 hash. | Rejects empty files, non-PDF headers (`%PDF` missing), oversized files, or malformed PDFs. | Stored PDF + `PENDING` invoice record. |
| **2. EXTRACT** | Sends PDF to Gemini (`gemini-3.6-flash` with fallback: `gemini-3.5-flash-lite`) or returns deterministic fixtures when `TEST_MODE=true`. | Flags `likely_scanned` documents and avoids fabricating unreadable/smudged values (e.g., returns `null` for smudged Tax ID). | Structured JSON with confidence tags and evidence snippets. |
| **3. VALIDATE** | Runs deterministic checks on required fields, invoice dates, tax math, line items, vendor status, and Tax ID consistency. | Holds missing required fields (`REQ_FIELDS`) and scan-scoped unreadable Tax IDs; flags bundled/total-only invoices (`UNITEMIZED_TOTAL`); handles decimal-fraction tax rates (e.g., `0.08`) within `$0.05` rounding; rejects negative totals, suspended/unknown vendors, and spoofed Tax IDs. Any arithmetic mismatch beyond `$0.05` is held. | Per-rule `ValidationFinding` records (`severity`, `passed`, `evidence_json`, `suggested_action`). |
| **4. MATCH** | Runs 4-tier duplicate detection (cross-currency aware) and matches the invoice to a PO (explicit or candidate-only implied reference). | Rejects exact duplicates and closed/cancelled POs; holds formatting-variant near-duplicates (e.g., `INV 2026 42` vs `INV-2026-0042`) and implied PO matches; enforces single currency per PO; checks the charged tax rate against the PO and cumulative split-PO balances against configurable tolerances (`≤2%` over approve, `>2%–10%` hold, `>10%` reject; a split-billing overrun is held). | Matched PO reference (or mismatch/duplicate findings). |
| **5. DECIDE** | Computes final decision with plain-English reasoning, writes an immutable `ProcessingRun` snapshot, and (on `APPROVE`) commits the amount to `InvoiceLedger` / `PurchaseOrder`. | Uses optimistic locking (`version` compare-and-swap) and a unique active-run constraint so concurrent runs or HITL overrides cannot double-commit or revive cancelled POs. | `APPROVE`, `HOLD`, or `REJECT` + ledger commit (only on `APPROVE`). |
| **6. NOTIFY** | Drafts a contextual vendor email reflecting the decision, failed rule codes, and missing fields. | Drafts remain strictly local (no external emails are sent automatically). | Copy-ready email draft + CSV-exportable audit trail. |

---

## Deliberate Edge Cases & Synthetic Test Fixtures

Thirteen synthetic PDFs are included in `sample_data/pdfs/` so reviewers can test both clean and edge-case flows immediately from the **Upload Invoice** screen (browsing previews is read-only and does not create orphan database rows):

| Sample PDF | Scenario Covered | Expected Behavior / Design Rationale |
| --- | --- | --- |
| `01_valid_invoice.pdf` | Happy path (`INV-2026-0042`, Meridian Data Analytics Corp, `PO-2026-1003`, `$10,800.00`) | **APPROVE** — passes all checks and commits `$10,800.00` to `PO-2026-1003`. |
| `02_duplicate_invoice.pdf` | Exact duplicate invoice submission | **REJECT** — caught by duplicate detection to prevent double payment. |
| `03_near_duplicate_invoice.pdf` | Formatting variant (`INV 2026 42` vs `INV-2026-0042`, `$10,800.00`) | **HOLD** — held for AP review instead of auto-rejecting formatting differences; reviewer can manually override while keeping the original run snapshot frozen. |
| `04_missing_invoice_number.pdf` | Missing critical invoice identifier | Caught by required-field validation (`REQ_FIELDS`) and routed out of auto-approval. |
| `05_unknown_vendor.pdf` | Unapproved / unknown vendor submission | Blocked against vendor master list instead of paying an unverified payee. |
| `06_invalid_tax.pdf` | Tax calculation mismatch | **HOLD** — `8%` of `$5,000` is `$400`, invoice states `$950`. |
| `07_exceeds_po_balance.pdf` | Invoice exceeds remaining PO balance | Evaluated against configured tolerance bands (`≤2%` / `10%` demo policy). |
| `08a_multi_po_inv1_30k.pdf` | Split-PO invoice 1 (`INV-PO1-001`, Apex Cloud, `PO-2026-1001`, `$30,000.00`) | **APPROVE** — cumulative invoiced moves to `$30,000.00` / `$100,000.00`. |
| `08b_multi_po_inv2_40k.pdf` | Split-PO invoice 2 (`INV-PO1-002`, Apex Cloud, `PO-2026-1001`, `$40,000.00`) | **APPROVE** — cumulative invoiced moves to `$70,000.00` / `$100,000.00`. |
| `08c_multi_po_inv3_50k.pdf` | Split-PO invoice 3 (`INV-PO1-003`, Apex Cloud, `PO-2026-1001`, `$50,000.00`) | **HOLD** — split billing: `$50,000` against a remaining `$30,000.00` on `PO-2026-1001`. |
| `09_scanned_invoice.pdf` | Skewed scan with **no invoice number** and an implied PO ("as per quote") | **HOLD** — missing values stay `null`, `PO-2026-1003` is suggested with a visible score, and a vendor email is drafted. |
| `10_tax_rate_mismatch.pdf` | Tax charged at `18%`, PO agreed `8%` (the arithmetic itself is correct) | **HOLD** — `PO_TAX_RATE`. |
| `11_over_po_tolerance.pdf` | `$10,230` against a `$10,000` PO (`2.3%` over) | **HOLD** — manager review band. |

**The four headline edge cases:** split invoicing (`08a–c`), near-duplicate (`03`), scanned invoice with missing fields and implied PO (`09`), and tax/amount traps (`10`, `11`, `06`).

Additional backend edge cases covered by the automated `pytest` suite include Tax ID spoofing conflicts, negative-amount rejection, cross-currency duplicate filtering, closed/cancelled PO guards, ledger drift checks, concurrent review compare-and-swap conflicts, prompt-injection/payment-diversion signals, and CSV formula-injection neutralization.

---

## Seeded Baseline Purchase Orders (Synthetic)

| PO Number | Vendor | Total Amount | Initial Status |
| --- | --- | ---: | --- |
| `PO-2026-1001` | Apex Cloud Infrastructure Inc. | `$100,000.00` | `OPEN` |
| `PO-2026-1002` | Northstar Office Supplies LLC | `$25,000.00` | `OPEN` |
| `PO-2026-1003` | Meridian Data Analytics Corp | `$60,000.00` | `OPEN` |
| `PO-2026-1004` | Summit Logistics Partners Ltd | `$15,000.00` | `CLOSED` (`$15,000.00` invoiced, `$0.00` remaining) |
| `PO-2026-1005` | Summit Logistics Partners Ltd | `$10,000.00` | `OPEN` |

Agreed tax rates: `1002`–`1004` are `8%`, `1005` is `0%`, `1001` has none fixed.

*(5 synthetic vendors are seeded alongside these 5 POs on database initialization.)*

---

## UI Overview

* **Dashboard:** Live KPI summary (Total, Approved + dollar total, Held for Review, Rejected), searchable/filterable Invoice History (only unprocessed or errored uploads can be deleted; decided invoices are kept for audit and duplicate detection), Recent Processing Runs (immutable snapshots), Audit Trail, CSV export, and Refresh.
* **Upload Invoice:** Drag-and-drop PDF upload for testing any real invoice, plus read-only previews of all 13 synthetic sample PDFs.
* **Live Processing:** Real-time Server-Sent Events (SSE) stream showing each of the 6 stages executing, live validation findings as they land, the source PDF alongside, a `Cache hit` badge when a stored extraction is reused, a retry button for failed runs, and the generated notification draft.
* **POs & Vendors:** approved vendor master (aliases, Tax ID, status), and Cumulative invoiced amounts, progress bars, remaining balances, statuses (`OPEN`, `PARTIALLY INVOICED`, `CLOSED`), and a Details drawer showing ledger commit history and linked invoices.
* **Audit Slide-Over Drawer:** Per-invoice decision summary, inline PDF preview, **Human-in-the-Loop (HITL) Manual Review** (`APPROVE` / `REJECT` with reviewer name, reason, and optional PO assignment or explicit non-PO exception—logged separately so the original run snapshot stays frozen), **Tolerance Policy Simulator** (dry-run sliders for `approve_max_pct` and `hold_max_pct` without mutating stored data), extracted fields with confidence badges, and copyable email draft.

---

## Tech Stack & Architecture

* **Single-service cloud layout:** Multi-stage root `Dockerfile` builds React/Vite with `node:22-bookworm-slim` and runs FastAPI with `python:3.11-slim`, serving both `/api/*` and the compiled SPA (`frontend/dist/`) on `${PORT:-8000}`.
* **Backend:** Python 3.11, FastAPI `0.115.6`, Uvicorn `0.34.0`, SQLAlchemy `2.0.36`, Pydantic `2.10.4` / `pydantic-settings` `2.7.1`, `sse-starlette` `2.2.1`, `google-genai`, `pypdf` `5.1.0`, `reportlab` `4.2.5`, `pillow` `11.1.0`.
* **Frontend:** React `19.3.0`, TypeScript `6.0.0`, Vite `8.4.6`, Tailwind CSS `4.3.5`, `lucide-react` `1.95.0`.
* **Database:** SQLite with `PRAGMA foreign_keys=ON`, WAL journal mode, and `busy_timeout=5000`. Supports persistent volumes via `DATA_DIR` or `RAILWAY_VOLUME_MOUNT_PATH`.
* **Testing:** `pytest` `8.3.4`, `httpx` `0.28.1`, `anyio`, plus end-to-end verification script `scripts/verify_e2e.py`.

---

## Core API Endpoints

| Method & Path | Purpose |
| --- | --- |
| `GET /api/health` | Service status, active Gemini model/fallbacks, `test_mode`, policy defaults, DB counts |
| `GET /api/dashboard/stats` | Aggregated invoice counts, total approved amount, recent immutable runs |
| `POST /api/invoices/upload` | Upload and validate a real PDF invoice (`multipart/form-data`) |
| `GET /api/samples` · `GET /api/samples/{filename}/pdf` | List and preview synthetic sample PDFs without mutating the DB |
| `POST /api/invoices/select-sample` | Queue a synthetic sample PDF for processing |
| `GET /api/invoices` · `GET /api/invoices/{id}` · `DELETE /api/invoices/{id}` | List, inspect, or delete uncommitted invoices (`409` on active runs or committed PO ledger entries) |
| `GET /api/invoices/{id}/pdf` | Inline PDF preview of an uploaded invoice |
| `POST /api/invoices/{id}/process` | Start async 6-stage pipeline (`?sync=true` supported) |
| `GET /api/runs` · `GET /api/runs/{run_id}` | List or inspect immutable processing run snapshots |
| `GET /api/runs/{run_id}/stream` | Real-time SSE stream (`stage_update`, `findings_update`, `run_complete`) |
| `POST /api/invoices/{id}/review` | Atomic HITL override (`APPROVE` / `REJECT`) for `HOLD` invoices with CAS locking |
| `POST /api/invoices/{id}/simulate-policy` | Dry-run tolerance policy slider evaluation (`hold_max_pct` capped at 100%) |
| `GET /api/purchase-orders` · `GET /api/purchase-orders/{id}` | PO balances, statuses, ledger entries, linked invoices |
| `GET /api/vendors` | Master vendor directory |
| `GET /api/audit-trail` · `GET /api/audit-trail/export.csv` | Run + override audit history and formula-injection-safe CSV export |
| `POST /api/admin/reset-demo` | Reset and re-seed demo data (returns `403` when `ENABLE_DEMO_RESET=false`) |

---

## Configuration (Environment Variables)

Copy `.env.example` to `.env` for local runs. Never commit `.env` or real API keys.

| Variable | Default | Description |
| --- | --- | --- |
| `GEMINI_API_KEY` | `""` | Google Gemini API key (backend-only) |
| `GEMINI_MODEL` | `gemini-3.6-flash` | Primary multimodal extraction model |
| `GEMINI_FALLBACK_MODELS` | `gemini-3.5-flash-lite` | Comma-separated fallback models |
| `MAX_PDF_PAGES` | `15` | Maximum allowed PDF pages per upload |
| `EXTRACTION_CACHE_ENABLED` | `true` | Reuse the extraction of a byte-identical file; rules always re-run |
| `TEST_MODE` | `false` | Set `true` to use deterministic offline fixture extraction |
| `DATA_DIR` | *(unset)* | Optional persistent volume root for SQLite and `uploads/` (auto-detects `RAILWAY_VOLUME_MOUNT_PATH`) |
| `DATABASE_URL` | `sqlite:///./invoiceflow.db` | SQLAlchemy database connection string |
| `UPLOAD_DIR` | `./uploads` | Directory for stored invoice PDFs |
| `TOLERANCE_APPROVE_PCT` | `2.0` | Upper variance % for automatic approval (demo assumption) |
| `TOLERANCE_HOLD_PCT` | `10.0` | Upper variance % for manual hold; above rejects (demo assumption) |
| `TAX_ROUNDING_TOLERANCE` | `0.05` | Absolute rounding tolerance for tax math |
| `MAX_FUTURE_INVOICE_DAYS` | `7` | Max allowed days an invoice date can sit in the future |
| `MAX_INVOICE_AGE_DAYS` | `730` | Max allowed invoice age in days |
| `ENABLE_DEMO_RESET` | `true` | Enables `/api/admin/reset-demo` (set `false` on shared deployments) |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Allowed origins for local split-server dev |

---

## Running Locally & Verifying

### 1. Backend (FastAPI)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
Copy-Item .env.example .env
# Add your GEMINI_API_KEY in .env (or set TEST_MODE=true for offline fixtures)
uvicorn app.main:app --app-dir backend --reload --port 8000
```

### 2. Frontend (React + Vite)

In a second terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173` (Vite proxies `/api` requests to port `8000`).

### 3. Automated Tests & Smoke Verification

```powershell
# Run full unit & integration suite (63 tests)
python -m pytest -v

# Optional live smoke test against a running server (~2 Gemini API calls)
python scripts/verify_e2e.py --url https://invoiceflow-ai-ufez.onrender.com --live-smoke --keep-data
```

---

## Assumptions, Limitations & What I Would Build Next

**Explicit Assumptions**
* **Configurable tolerance policy:** `≤2%` auto-approve, `>2%–10%` hold, `>10%` reject, and `$0.05` tax rounding are demo policy defaults, not universal accounting standards.
* **Single-currency PO matching:** Invoices must match the PO currency; automated FX conversion is intentionally out of scope for this version.
* **Local drafts only:** Vendor follow-up emails are generated as copyable drafts and never sent automatically.
* **Human-in-the-loop authority:** `HOLD` decisions never commit to the PO ledger automatically; an explicit manual override records the reviewer name, reason, and audit trail separately from the frozen AI run snapshot.

**Current Limitations**
* **Tax-inclusive / embedded tax:** Separated tax lines and decimal-fraction rates (e.g., `0.08`) are validated, but tax-inclusive totals are not automatically back-calculated into pre-tax subtotal and tax.
* **Credit memos:** Routed out for manual handling rather than automatically netted against PO balances.
* **Demo persistence & auth:** SQLite is used without multi-user authentication/RBAC; on Render's Free tier, uploaded PDFs and runs reset after idle spin-down or redeploy.
* **Latency:** A first-time live extraction typically takes 10–60 seconds, longer when Gemini returns 503/504 and the app falls back to another model.
* **Single process:** The duplicate-check-and-commit step is serialised with an in-process lock; several workers would need a database-level lock.
* **One invoice per PDF**, and a bare `$` with no ISO currency code may be held as a missing currency.
* **API quotas:** Live extraction depends on Gemini API availability and quota; `TEST_MODE=true` provides a deterministic offline fallback for demos.

**What I Would Build Next**
1. Automated email inbox ingestion (IMAP / Gmail / Microsoft Graph webhook) so PDFs enter Stage 1 with zero manual upload.
2. PostgreSQL + object storage (S3 / Azure Blob) with authentication, RBAC, and multi-entity tenant isolation.
3. Tax-inclusive back-calculation, credit-memo netting, and scheduled FX rate lookup for multi-currency POs.
4. ERP / AP system webhooks and outbound email approval queues with vendor reply tracking.
5. Per-vendor confidence thresholds and feedback loops from historical HITL overrides.

---

## Project Structure

```text
invoiceflow-ai/
├── backend/
│   ├── app/
│   │   ├── config.py          # Environment & volume-aware settings
│   │   ├── database.py        # SQLAlchemy engine & SQLite WAL pragmas
│   │   └── main.py            # FastAPI routes, SSE stream, SPA serving
│   └── requirements.txt
├── frontend/                  # React 19 + TypeScript + Vite 8 + Tailwind 4 UI
├── sample_data/pdfs/          # 13 synthetic invoice PDFs (happy path + edge cases)
├── scripts/
│   ├── generate_samples.py    # Synthetic PDF generator
│   └── verify_e2e.py          # Automated E2E & live smoke verifier
├── tests/                     # 63 pytest unit & integration tests
├── Dockerfile                 # Multi-stage single-service cloud build
├── .env.example               # Template environment configuration (no secrets)
├── .gitattributes             # Binary PDF protection & LF line endings
├── .gitignore
├── .dockerignore
├── pyproject.toml
└── README.md
```
