"""Automated end-to-end verifier against a running InvoiceFlow AI backend.

Usage:
  # With TEST_MODE=false (runs 2 PDFs only to protect Gemini quota):
  python scripts/verify_e2e.py --live-smoke --keep-data

  # With TEST_MODE=true (runs all 11 samples, SSE, HITL, simulator, CSV, DELETE):
  python scripts/verify_e2e.py
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


class CheckRunner:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    def check(self, name: str, condition: bool, detail: str = "") -> None:
        if condition:
            self.passed += 1
            print(f"[PASS] {name}" + (f" — {detail}" if detail else ""))
        else:
            self.failed += 1
            print(f"[FAIL] {name}" + (f" — {detail}" if detail else ""))

    def summary(self) -> int:
        print(f"\nSummary: {self.passed} passed, {self.failed} failed")
        return 0 if self.failed == 0 else 1


def _request_raw(
    base_url: str,
    method: str,
    path: str,
    body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 60,
) -> Tuple[int, bytes, Dict[str, str]]:
    req_headers = dict(headers or {})
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=body,
        headers=req_headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), {k.lower(): v for k, v in exc.headers.items()}
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Could not reach {base_url}{path}. Is Uvicorn running on port 8000? ({exc})"
        ) from exc


def request_json(
    base_url: str,
    method: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 60,
) -> Tuple[int, Any]:
    body: Optional[bytes] = None
    headers: Dict[str, str] = {}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, raw, _ = _request_raw(base_url, method, path, body=body, headers=headers, timeout=timeout)
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return status, raw.decode("utf-8", errors="replace")


def upload_multipart(
    base_url: str,
    filename: str,
    content: bytes,
    content_type: str = "application/pdf",
) -> Tuple[int, Any]:
    boundary = "----InvoiceFlowE2EBoundary7MA4YWxkTrZu0gW"
    parts = [
        f"--{boundary}\r\n".encode("utf-8"),
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode("utf-8"),
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"),
        content,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    status, raw, _ = _request_raw(base_url, "POST", "/api/invoices/upload", body=body, headers=headers)
    try:
        return status, json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return status, raw.decode("utf-8", errors="replace")


def stream_run_sse(base_url: str, run_id: int, timeout: int = 120) -> Dict[str, Any]:
    url = f"{base_url.rstrip('/')}/api/runs/{run_id}/stream"
    req = urllib.request.Request(url, headers={"Accept": "text/event-stream"}, method="GET")
    event_types: List[str] = []
    findings_updates = 0
    stage_updates = 0
    run_complete: Optional[Dict[str, Any]] = None

    current_event = "message"
    data_lines: List[str] = []

    def _flush() -> bool:
        nonlocal current_event, data_lines, findings_updates, stage_updates, run_complete
        if not data_lines:
            current_event = "message"
            return False
        raw_data = "\n".join(data_lines)
        event_types.append(current_event)
        if current_event == "findings_update":
            findings_updates += 1
        elif current_event == "stage_update":
            stage_updates += 1
        elif current_event == "run_complete":
            run_complete = json.loads(raw_data)
            data_lines = []
            current_event = "message"
            return True
        data_lines = []
        current_event = "message"
        return False

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if line.startswith(":"):
                continue
            if line == "":
                if _flush():
                    break
                continue
            if line.startswith("event:"):
                current_event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].lstrip())
        _flush()

    return {
        "event_types": event_types,
        "findings_updates": findings_updates,
        "stage_updates": stage_updates,
        "run_complete": run_complete,
    }


def start_and_stream_sample(base_url: str, filename: str, timeout: int = 120) -> Dict[str, Any]:
    status, inv = request_json(base_url, "POST", "/api/invoices/select-sample", {"filename": filename})
    if status != 200 or not isinstance(inv, dict):
        raise RuntimeError(f"select-sample failed for {filename}: {status} {inv}")
    invoice_id = inv["id"]

    status, started = request_json(base_url, "POST", f"/api/invoices/{invoice_id}/process")
    if status != 202 or not isinstance(started, dict):
        raise RuntimeError(f"process start failed for {filename}: {status} {started}")
    run_id = started["run_id"]

    sse = stream_run_sse(base_url, run_id, timeout=timeout)
    _, run_detail = request_json(base_url, "GET", f"/api/runs/{run_id}")
    return {
        "invoice_id": invoice_id,
        "run_id": run_id,
        "sse": sse,
        "run_detail": run_detail,
    }


def run_sync_sample(base_url: str, filename: str) -> Dict[str, Any]:
    status, inv = request_json(base_url, "POST", "/api/invoices/select-sample", {"filename": filename})
    if status != 200 or not isinstance(inv, dict):
        raise RuntimeError(f"select-sample failed for {filename}: {status} {inv}")
    invoice_id = inv["id"]

    status, run = request_json(base_url, "POST", f"/api/invoices/{invoice_id}/process?sync=true")
    if status not in (200, 202) or not isinstance(run, dict):
        raise RuntimeError(f"sync process failed for {filename}: {status} {run}")
    _, detail = request_json(base_url, "GET", f"/api/runs/{run['id']}")
    return {"invoice_id": invoice_id, "run_id": run["id"], "run": run, "detail": detail}


def reset_demo(base_url: str, runner: CheckRunner) -> bool:
    status, body = request_json(base_url, "POST", "/api/admin/reset-demo")
    ok = status == 200 and isinstance(body, dict) and body.get("status") == "reset_complete"
    runner.check("POST /api/admin/reset-demo", ok, f"status={status} body={body}")
    return ok


def verify_live_smoke(base_url: str, runner: CheckRunner, keep_data: bool) -> int:
    print(f"=== Live Gemini Smoke Test ({base_url}) ===\n")
    status, health = request_json(base_url, "GET", "/api/health")
    runner.check("GET /api/health returns 200", status == 200, f"status={status}")
    if status != 200 or not isinstance(health, dict):
        return runner.summary()

    runner.check("Health version is 1.1.0", health.get("version") == "1.1.0", str(health.get("version")))
    runner.check("TEST_MODE is false", health.get("test_mode") is False, f"test_mode={health.get('test_mode')}")
    runner.check(
        "Gemini API key configured",
        health.get("gemini_api_configured") is True,
        f"model={health.get('gemini_model')}",
    )
    if health.get("test_mode") is True or not health.get("gemini_api_configured"):
        print("\nAborting live smoke test: set TEST_MODE=false and GEMINI_API_KEY in .env, then restart Uvicorn.")
        return runner.summary()

    if not reset_demo(base_url, runner):
        return runner.summary()

    for filename in ("01_valid_invoice.pdf", "09_scanned_invoice.pdf"):
        print(f"\n--- Live SSE run: {filename} ---")
        res = start_and_stream_sample(base_url, filename, timeout=120)
        sse = res["sse"]
        detail = res["run_detail"]
        rc = sse["run_complete"] or {}

        runner.check(
            f"{filename}: SSE stream emitted run_complete",
            sse["run_complete"] is not None,
            f"stages={sse['stage_updates']} findings_events={sse['findings_updates']}",
        )
        runner.check(
            f"{filename}: run status COMPLETED",
            detail.get("status") == "COMPLETED",
            f"status={detail.get('status')} decision={detail.get('decision')} err={detail.get('error_message')}",
        )

        extract_ev = next((e for e in detail.get("events", []) if e["stage"] == "EXTRACT"), None)
        ext_out = (extract_ev or {}).get("output_json") or {}
        extracted = ext_out.get("extracted") or {}
        runner.check(
            f"{filename}: EXTRACT used google-gemini",
            ext_out.get("provider") == "google-gemini",
            f"provider={ext_out.get('provider')} model={ext_out.get('model')}",
        )

        tax_id = (extracted.get("vendor_tax_id") or {}).get("value")
        inv_num = (extracted.get("invoice_number") or {}).get("value")
        total = (extracted.get("total_amount") or {}).get("value")
        print(
            f"    Extracted -> invoice_number={inv_num!r}, total={total!r}, "
            f"vendor_tax_id={tax_id!r}, decision={rc.get('decision')}"
        )
        print(f"    Reason    -> {detail.get('decision_reason')}")

        if filename == "01_valid_invoice.pdf":
            runner.check(
                "01_valid_invoice.pdf: extracted invoice_number & total_amount",
                bool(inv_num) and total is not None,
                f"invoice_number={inv_num!r} total={total!r}",
            )
            runner.check(
                "01_valid_invoice.pdf: decision is APPROVE",
                detail.get("decision") == "APPROVE",
                f"actual={detail.get('decision')}",
            )
        else:
            runner.check(
                "09_scanned_invoice.pdf: flagged for review (HOLD) rather than auto-approved",
                detail.get("decision") == "HOLD",
                f"actual={detail.get('decision')}",
            )
            runner.check(
                "09_scanned_invoice.pdf: smudged vendor_tax_id stayed null",
                tax_id is None,
                f"actual={tax_id!r}",
            )

    csv_status, csv_body, csv_headers = _request_raw(base_url, "GET", "/api/audit-trail/export.csv")
    runner.check(
        "CSV export returns 200 text/csv",
        csv_status == 200 and "text/csv" in csv_headers.get("content-type", ""),
        f"bytes={len(csv_body)}",
    )

    if not keep_data:
        reset_demo(base_url, runner)
    else:
        print("\nKeeping live smoke-test records in SQLite (--keep-data) so you can inspect them at http://localhost:5173.")

    return runner.summary()


def verify_full_offline(base_url: str, runner: CheckRunner, keep_data: bool) -> int:
    print(f"=== Full Automated Offline E2E Verification ({base_url}) ===\n")
    status, health = request_json(base_url, "GET", "/api/health")
    runner.check("GET /api/health returns 200", status == 200)
    if status != 200 or not isinstance(health, dict):
        return runner.summary()

    if health.get("test_mode") is not True:
        print(
            "\nAborting full suite because TEST_MODE is false (would consume 11+ live Gemini API calls).\n"
            "Use --live-smoke for live mode, or switch TEST_MODE=true and restart Uvicorn."
        )
        return 2

    if not reset_demo(base_url, runner):
        return runner.summary()

    # Check required samples exist
    status, samples_resp = request_json(base_url, "GET", "/api/samples")
    available = {s["filename"] for s in (samples_resp or {}).get("samples", [])}
    expected_files = [
        "01_valid_invoice.pdf",
        "02_duplicate_invoice.pdf",
        "03_near_duplicate_invoice.pdf",
        "04_missing_invoice_number.pdf",
        "05_unknown_vendor.pdf",
        "06_invalid_tax.pdf",
        "07_exceeds_po_balance.pdf",
        "08a_multi_po_inv1_30k.pdf",
        "08b_multi_po_inv2_40k.pdf",
        "08c_multi_po_inv3_50k.pdf",
        "09_scanned_invoice.pdf",
    ]
    missing = [f for f in expected_files if f not in available]
    runner.check("All 11 synthetic sample PDFs available", not missing, f"missing={missing}" if missing else "11/11")
    if missing:
        return runner.summary()

    # Read-only sample preview leaves 0 DB rows
    p_status, p_body, p_headers = _request_raw(base_url, "GET", "/api/samples/01_valid_invoice.pdf/pdf")
    _, stats_after_preview = request_json(base_url, "GET", "/api/dashboard/stats")
    runner.check(
        "Sample preview returns PDF without creating orphan PENDING row",
        p_status == 200
        and "application/pdf" in p_headers.get("content-type", "")
        and len(p_body) > 0
        and stats_after_preview["counts"]["total"] == 0,
        f"total={stats_after_preview['counts']['total']}",
    )

    # Invalid uploads rejected with 400
    bad_ext_status, _ = upload_multipart(base_url, "notes.txt", b"hello", "text/plain")
    bad_pdf_status, _ = upload_multipart(base_url, "fake.pdf", b"not a real pdf", "application/pdf")
    runner.check(
        "Upload rejects non-PDF and corrupt PDF with 400",
        bad_ext_status == 400 and bad_pdf_status == 400,
        f"txt={bad_ext_status} corrupt_pdf={bad_pdf_status}",
    )

    # Pending upload can be deleted cleanly
    s_pend, pend_inv = request_json(
        base_url, "POST", "/api/invoices/select-sample", {"filename": "01_valid_invoice.pdf"}
    )
    del_status, _ = request_json(base_url, "DELETE", f"/api/invoices/{pend_inv['id']}")
    _, stats_after_del = request_json(base_url, "GET", "/api/dashboard/stats")
    runner.check(
        "DELETE removes pending invoice cleanly",
        s_pend == 200 and del_status == 200 and stats_after_del["counts"]["total"] == 0,
        f"delete_status={del_status} total={stats_after_del['counts']['total']}",
    )

    # Run 01 via async + real SSE stream
    r1 = start_and_stream_sample(base_url, "01_valid_invoice.pdf")
    inv1_id = r1["invoice_id"]
    runner.check(
        "01_valid_invoice.pdf via SSE -> APPROVE",
        r1["run_detail"]["decision"] == "APPROVE"
        and r1["sse"]["run_complete"] is not None
        and r1["sse"]["findings_updates"] >= 1,
        f"decision={r1['run_detail']['decision']} findings_events={r1['sse']['findings_updates']}",
    )

    # Approved/committed invoice cannot be deleted
    del_committed, _ = request_json(base_url, "DELETE", f"/api/invoices/{inv1_id}")
    runner.check("DELETE blocks committed/approved invoice with 409", del_committed == 409, f"status={del_committed}")

    # Run remaining 10 samples synchronously
    expected = [
        ("02_duplicate_invoice.pdf", "REJECT", "DUPLICATE_EXACT"),
        ("03_near_duplicate_invoice.pdf", "HOLD", "DUPLICATE_NEAR"),
        ("04_missing_invoice_number.pdf", "HOLD", "REQ_FIELDS"),
        ("05_unknown_vendor.pdf", "REJECT", "VENDOR_APPROVED"),
        ("06_invalid_tax.pdf", "REJECT", "TAX_CALCULATION"),
        ("07_exceeds_po_balance.pdf", "REJECT", "PO_BALANCE"),
        ("08a_multi_po_inv1_30k.pdf", "APPROVE", None),
        ("08b_multi_po_inv2_40k.pdf", "APPROVE", None),
        ("08c_multi_po_inv3_50k.pdf", "REJECT", "PO_BALANCE"),
        ("09_scanned_invoice.pdf", "HOLD", "EXTRACTION_CONFIDENCE"),
    ]
    results: Dict[str, Dict[str, Any]] = {"01_valid_invoice.pdf": r1}
    for filename, exp_decision, exp_rule in expected:
        res = run_sync_sample(base_url, filename)
        results[filename] = res
        decision = res["run"]["decision"]
        failed_codes = {f["rule_code"] for f in res["detail"]["findings"] if not f["passed"]}
        ok = decision == exp_decision and (exp_rule is None or exp_rule in failed_codes)
        runner.check(
            f"{filename} -> {exp_decision}" + (f" ({exp_rule})" if exp_rule else ""),
            ok,
            f"actual={decision} failed_rules={sorted(failed_codes)}",
        )

    # Check near-duplicate match status sorting (APPROVE listed before REJECT)
    near_findings = results["03_near_duplicate_invoice.pdf"]["detail"]["findings"]
    near_f = next((f for f in near_findings if f["rule_code"] == "DUPLICATE_NEAR"), None)
    near_msg = (near_f or {}).get("message", "")
    runner.check(
        "DUPLICATE_NEAR lists APPROVE before REJECT",
        "APPROVE" in near_msg and "REJECT" in near_msg and near_msg.index("APPROVE") < near_msg.index("REJECT"),
        near_msg,
    )

    # Check KPI counts before HITL override
    _, stats_pre = request_json(base_url, "GET", "/api/dashboard/stats")
    c = stats_pre["counts"]
    runner.check(
        "Dashboard KPIs match 11 samples (3 approved, 3 held, 5 rejected)",
        c["total"] == 11 and c["approved"] == 3 and c["held"] == 3 and c["rejected"] == 5 and c["pending"] == 0,
        str(c),
    )

    # Check exact cumulative PO balances
    _, pos_resp = request_json(base_url, "GET", "/api/purchase-orders")
    po_map = {po["po_number"]: po for po in pos_resp["purchase_orders"]}
    po1 = po_map["PO-2026-1001"]
    po3 = po_map["PO-2026-1003"]
    runner.check(
        "PO-2026-1003 balance after $10,800 commit",
        po3["invoiced_amount"] == 10800.0 and po3["remaining_balance"] == 49200.0,
        f"invoiced={po3['invoiced_amount']} remaining={po3['remaining_balance']}",
    )
    runner.check(
        "PO-2026-1001 cumulative balance (30k+40k approved, 50k rejected)",
        po1["invoiced_amount"] == 70000.0 and po1["remaining_balance"] == 30000.0,
        f"invoiced={po1['invoiced_amount']} remaining={po1['remaining_balance']}",
    )

    # Tolerance Policy Simulator on 07_exceeds_po_balance.pdf (29.6% overage)
    inv7_id = results["07_exceeds_po_balance.pdf"]["invoice_id"]
    sim_status, sim = request_json(
        base_url,
        "POST",
        f"/api/invoices/{inv7_id}/simulate-policy",
        {"approve_max_pct": 35.0, "hold_max_pct": 50.0},
    )
    changed_codes = {ch["rule_code"] for ch in (sim or {}).get("changed_rules", [])}
    runner.check(
        "Policy simulator reports current/latest/simulated and updates PO_BALANCE",
        sim_status == 200
        and sim.get("current_decision") == "REJECT"
        and sim.get("latest_run_decision") == "REJECT"
        and "PO_BALANCE" in changed_codes,
        f"sim_decision={(sim or {}).get('simulated_decision')} changed={sorted(changed_codes)}",
    )

    # HITL override on 03_near_duplicate_invoice.pdf + immutable run snapshot + double-review 409
    inv3_id = results["03_near_duplicate_invoice.pdf"]["invoice_id"]
    rev_payload = {
        "reviewer_name": "E2E Verifier",
        "action": "REJECT",
        "reason": "Confirmed formatting variant of approved INV-2026-0042.",
    }
    rev1_status, rev1 = request_json(base_url, "POST", f"/api/invoices/{inv3_id}/review", rev_payload)
    rev2_status, _ = request_json(base_url, "POST", f"/api/invoices/{inv3_id}/review", rev_payload)
    _, audit = request_json(base_url, "GET", f"/api/audit-trail?invoice_id={inv3_id}")
    runner.check(
        "HITL review succeeds once (200) and blocks duplicate review (409)",
        rev1_status == 200 and rev2_status == 409 and rev1.get("decision") == "REJECT",
        f"first={rev1_status} second={rev2_status}",
    )
    runner.check(
        "Original ProcessingRun snapshot stays HOLD while override is logged separately",
        audit["audit_entries"][0]["decision"] == "HOLD"
        and audit["audit_entries"][0]["current_invoice_decision"] == "REJECT"
        and audit["review_actions"][0]["action"] == "REJECT",
        f"run_dec={audit['audit_entries'][0]['decision']} live_dec={audit['audit_entries'][0]['current_invoice_decision']}",
    )

    # CSV export includes RUN and MANUAL_REVIEW rows
    csv_status, csv_bytes, csv_headers = _request_raw(base_url, "GET", "/api/audit-trail/export.csv")
    csv_text = csv_bytes.decode("utf-8", errors="replace")
    runner.check(
        "Audit CSV export contains header, RUN, and MANUAL_REVIEW records",
        csv_status == 200
        and "text/csv" in csv_headers.get("content-type", "")
        and "record_type" in csv_text
        and "\nRUN," in csv_text
        and "\nMANUAL_REVIEW," in csv_text,
        f"bytes={len(csv_bytes)}",
    )

    if not keep_data:
        reset_demo(base_url, runner)
    else:
        print("\nKeeping test records in SQLite (--keep-data) for visual inspection at http://localhost:5173.")

    return runner.summary()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run E2E verification against InvoiceFlow AI.")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Backend base URL")
    parser.add_argument(
        "--live-smoke",
        action="store_true",
        help="Run safe 2-PDF live Gemini smoke test (requires TEST_MODE=false).",
    )
    parser.add_argument(
        "--keep-data",
        action="store_true",
        help="Leave test records in SQLite for inspecting in the UI afterwards.",
    )
    args = parser.parse_args()

    runner = CheckRunner()
    try:
        if args.live_smoke:
            return verify_live_smoke(args.url, runner, keep_data=args.keep_data)
        return verify_full_offline(args.url, runner, keep_data=args.keep_data)
    except Exception as exc:
        print(f"\n[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())