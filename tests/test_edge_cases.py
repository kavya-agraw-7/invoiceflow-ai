from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
import hashlib
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.database import Base, get_db
from app.db_init import seed_synthetic_data
import app.main as app_main
from app.models import (
    DecisionType,
    Invoice,
    InvoiceLedger,
    POStatus,
    ProcessingRun,
    PurchaseOrder,
    ReviewAction,
    RunStatus,
    ValidationFinding,
)
from app.schemas.extraction import (
    ExtractedNumberField,
    ExtractedStringField,
    InvoiceExtractionResult,
    LineItem,
)
from app.services.pipeline import create_processing_run, execute_processing_run
from app.services.rules_engine import InvoiceRulesEngine


def _days_ago(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def _write_pdf(path: Path, label: str) -> bytes:
    c = canvas.Canvas(str(path))
    c.drawString(72, 720, f"Synthetic Edge Case Invoice — {label}")
    c.save()
    return path.read_bytes()


def _ext(
    invoice_number="INV-EDGE-1",
    invoice_date=None,
    vendor_name="Apex Cloud Infrastructure Inc.",
    vendor_tax_id="US-94-3829104",
    po_number="PO-2026-1001",
    currency="USD",
    subtotal=10000.0,
    tax_amount=800.0,
    tax_rate=8.0,
    total_amount=10800.0,
    include_line_items=True,
) -> InvoiceExtractionResult:
    inv_date = _days_ago(10) if invoice_date is None else invoice_date
    lines = (
        [LineItem(description="Cloud Services (Synthetic)", quantity=1.0, unit_price=subtotal, line_total=subtotal)]
        if include_line_items and subtotal is not None
        else []
    )
    return InvoiceExtractionResult(
        invoice_number=ExtractedStringField(
            value=invoice_number,
            confidence="MISSING" if invoice_number is None else "HIGH",
            evidence=invoice_number,
            needs_review=(invoice_number is None),
        ),
        invoice_date=ExtractedStringField(
            value=inv_date,
            confidence="MISSING" if inv_date is None else "HIGH",
            evidence=inv_date,
        ),
        vendor_name=ExtractedStringField(
            value=vendor_name,
            confidence="MISSING" if vendor_name is None else "HIGH",
            evidence=vendor_name,
        ),
        vendor_tax_id=ExtractedStringField(
            value=vendor_tax_id,
            confidence="MISSING" if vendor_tax_id is None else "HIGH",
            evidence=vendor_tax_id,
        ),
        purchase_order_number=ExtractedStringField(
            value=po_number,
            confidence="MISSING" if po_number is None else "HIGH",
            evidence=po_number,
        ),
        currency=ExtractedStringField(value=currency, confidence="HIGH", evidence=currency),
        line_items=lines,
        subtotal=ExtractedNumberField(
            value=subtotal,
            confidence="MISSING" if subtotal is None else "HIGH",
            evidence=str(subtotal) if subtotal is not None else None,
        ),
        tax_amount=ExtractedNumberField(
            value=tax_amount,
            confidence="MISSING" if tax_amount is None else "HIGH",
            evidence=str(tax_amount) if tax_amount is not None else None,
        ),
        tax_rate=ExtractedNumberField(
            value=tax_rate,
            confidence="MISSING" if tax_rate is None else "HIGH",
            evidence=str(tax_rate) if tax_rate is not None else None,
        ),
        total_amount=ExtractedNumberField(
            value=total_amount,
            confidence="MISSING" if total_amount is None else "HIGH",
            evidence=str(total_amount) if total_amount is not None else None,
        ),
    )


class _StubExtractor:
    def __init__(self, result: InvoiceExtractionResult):
        self._result = result
        self.last_model_used = "edge_stub"

    def extract_from_pdf(self, _pdf_path: Path, pdf_info=None) -> InvoiceExtractionResult:
        return self._result


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "edge_cases.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA busy_timeout=5000;")
        cur.close()

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    with factory() as db:
        seed_synthetic_data(db)

    def _override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    samples_dir = tmp_path / "samples"
    samples_dir.mkdir()
    _write_pdf(samples_dir / "demo_preview.pdf", "read-only preview")

    monkeypatch.setattr(settings, "test_mode", True)
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")
    monkeypatch.setattr(settings, "enable_demo_reset", True)
    monkeypatch.setattr(app_main, "SAMPLE_PDF_DIR", samples_dir)
    monkeypatch.setattr(app_main, "SessionLocal", factory)
    monkeypatch.setattr(app_main, "init_db", lambda: {"vendors_created": 0, "purchase_orders_created": 0})
    app_main.app.dependency_overrides[get_db] = _override_get_db

    try:
        with TestClient(app_main.app) as client:
            yield client, factory, tmp_path
    finally:
        app_main.app.dependency_overrides.clear()
        engine.dispose()


def _stage_invoice(factory, tmp_path: Path, filename: str, salt: str) -> int:
    pdf_path = tmp_path / filename
    data = _write_pdf(pdf_path, salt)
    with factory() as db:
        inv = Invoice(
            original_filename=filename,
            stored_filepath=str(pdf_path),
            file_hash=hashlib.sha256(data).hexdigest(),
            file_size_bytes=len(data),
            decision=DecisionType.PENDING,
            is_synthetic=True,
        )
        db.add(inv)
        db.commit()
        db.refresh(inv)
        return inv.id


def _run_stub(factory, invoice_id: int, extraction: InvoiceExtractionResult):
    with factory() as db:
        run = create_processing_run(db, invoice_id=invoice_id, test_mode=True)
        run_id = run.id
    execute_processing_run(
        run_id=run_id,
        session_factory=factory,
        extractor_factory=lambda _tm: _StubExtractor(extraction),
        rules_engine=InvoiceRulesEngine(),
    )
    with factory() as db:
        inv = db.execute(select(Invoice).where(Invoice.id == invoice_id)).scalar_one()
        run = db.execute(select(ProcessingRun).where(ProcessingRun.id == run_id)).scalar_one()
        findings = db.execute(
            select(ValidationFinding).where(ValidationFinding.run_id == run_id)
        ).scalars().all()
        return inv, run, findings


def test_vendor_name_spoofing_via_real_tax_id_holds(env):
    _, factory, tmp_path = env
    inv_id = _stage_invoice(factory, tmp_path, "spoof_name.pdf", "sn1")
    inv, _, findings = _run_stub(
        factory,
        inv_id,
        _ext(vendor_name="Evil Shell LLC", vendor_tax_id="US-94-3829104", po_number=None),
    )
    failed = {f.rule_code for f in findings if not f.passed}
    assert inv.decision == DecisionType.HOLD
    assert "VENDOR_NAME_TAX_ID_CONFLICT" in failed


def test_negative_tax_and_subtotal_rejected(env):
    _, factory, tmp_path = env
    inv_id = _stage_invoice(factory, tmp_path, "neg_tax.pdf", "nt1")
    inv, _, findings = _run_stub(
        factory,
        inv_id,
        _ext(subtotal=1000.0, tax_rate=-10.0, tax_amount=-100.0, total_amount=900.0),
    )
    failed = {f.rule_code for f in findings if not f.passed}
    assert inv.decision == DecisionType.REJECT
    assert "INVALID_AMOUNT" in failed


def test_unitemized_total_emits_warning(env):
    _, factory, tmp_path = env
    inv_id = _stage_invoice(factory, tmp_path, "unitemized.pdf", "ui1")
    inv, _, findings = _run_stub(
        factory,
        inv_id,
        _ext(subtotal=None, tax_amount=None, tax_rate=None, total_amount=500.0, include_line_items=False),
    )
    codes = {f.rule_code for f in findings}
    assert inv.decision == DecisionType.APPROVE
    assert "UNITEMIZED_TOTAL" in codes


def test_cross_currency_same_vendor_amount_date_not_duplicate(env):
    _, factory, tmp_path = env
    usd_id = _stage_invoice(factory, tmp_path, "usd_bill.pdf", "cu1")
    usd_inv, _, _ = _run_stub(
        factory,
        usd_id,
        _ext(invoice_number="INV-USD-1", currency="USD", subtotal=10000.0, tax_amount=0.0, tax_rate=0.0, total_amount=10000.0),
    )
    assert usd_inv.decision == DecisionType.APPROVE

    inr_id = _stage_invoice(factory, tmp_path, "inr_bill.pdf", "cu2")
    _, _, inr_findings = _run_stub(
        factory,
        inr_id,
        _ext(
            invoice_number="INV-INR-1",
            currency="INR",
            po_number=None,
            subtotal=10000.0,
            tax_amount=0.0,
            tax_rate=0.0,
            total_amount=10000.0,
        ),
    )
    failed = {f.rule_code for f in inr_findings if not f.passed}
    assert "DUPLICATE_SUSPICIOUS" not in failed


def test_near_duplicate_lists_match_decisions_approve_first(env):
    _, factory, tmp_path = env
    id1 = _stage_invoice(factory, tmp_path, "base.pdf", "nd1")
    inv1, _, _ = _run_stub(factory, id1, _ext(invoice_number="INV-2026-0042"))
    assert inv1.decision == DecisionType.APPROVE

    id2 = _stage_invoice(factory, tmp_path, "exact.pdf", "nd2")
    inv2, _, _ = _run_stub(factory, id2, _ext(invoice_number="INV-2026-0042"))
    assert inv2.decision == DecisionType.REJECT

    id3 = _stage_invoice(factory, tmp_path, "near.pdf", "nd3")
    inv3, _, findings = _run_stub(factory, id3, _ext(invoice_number="INV 2026 42"))
    assert inv3.decision == DecisionType.HOLD
    near = next(f for f in findings if f.rule_code == "DUPLICATE_NEAR")
    assert f"#{id1} (INV-2026-0042, APPROVE)" in near.message
    assert f"#{id2} (INV-2026-0042, REJECT)" in near.message
    assert near.message.index("APPROVE") < near.message.index("REJECT")


def test_closed_po_self_reprocess_stays_approved(env):
    _, factory, tmp_path = env
    inv_id = _stage_invoice(factory, tmp_path, "full_po.pdf", "fp1")
    full_ext = _ext(
        invoice_number="INV-FULL-PO",
        vendor_name="Summit Logistics Partners Ltd",
        vendor_tax_id="US-33-6012948",
        po_number="PO-2026-1005",
        subtotal=10000.0,
        tax_amount=0.0,
        tax_rate=0.0,
        total_amount=10000.0,
    )
    inv_first, _, _ = _run_stub(factory, inv_id, full_ext)
    assert inv_first.decision == DecisionType.APPROVE

    with factory() as db:
        po = db.execute(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-1005")).scalar_one()
        assert po.status == POStatus.CLOSED

    inv_second, _, findings_second = _run_stub(factory, inv_id, full_ext)
    assert inv_second.decision == DecisionType.APPROVE
    po_status_finding = next(f for f in findings_second if f.rule_code == "PO_STATUS")
    assert po_status_finding.passed is True

    with factory() as db:
        commits = db.execute(select(InvoiceLedger).where(InvoiceLedger.invoice_id == inv_id)).scalars().all()
        assert len(commits) == 1


def test_ledger_amount_drift_on_rerun_holds(env):
    _, factory, tmp_path = env
    inv_id = _stage_invoice(factory, tmp_path, "drift.pdf", "ld1")
    inv1, _, _ = _run_stub(
        factory,
        inv_id,
        _ext(invoice_number="INV-DRIFT", subtotal=20000.0, tax_amount=0.0, tax_rate=0.0, total_amount=20000.0),
    )
    assert inv1.decision == DecisionType.APPROVE

    inv2, _, findings2 = _run_stub(
        factory,
        inv_id,
        _ext(invoice_number="INV-DRIFT", subtotal=35000.0, tax_amount=0.0, tax_rate=0.0, total_amount=35000.0),
    )
    failed = {f.rule_code for f in findings2 if not f.passed}
    assert inv2.decision == DecisionType.HOLD
    assert "LEDGER_AMOUNT_DRIFT" in failed

    with factory() as db:
        entry = db.execute(select(InvoiceLedger).where(InvoiceLedger.invoice_id == inv_id)).scalar_one()
        assert entry.amount == Decimal("20000.00")


def test_partial_unique_index_blocks_second_active_run(env):
    _, factory, tmp_path = env
    inv_id = _stage_invoice(factory, tmp_path, "lock.pdf", "lk1")
    with factory() as db1:
        run1 = create_processing_run(db1, invoice_id=inv_id, test_mode=True)
        assert run1.status == RunStatus.PENDING
    with factory() as db2:
        with pytest.raises(IntegrityError):
            create_processing_run(db2, invoice_id=inv_id, test_mode=True)


def test_hitl_review_guards_po_less_cancelled_snapshot_and_audit(env):
    client, factory, tmp_path = env
    inv_id = _stage_invoice(factory, tmp_path, "poless_hold.pdf", "ph1")

    with factory() as db:
        inv = db.execute(select(Invoice).where(Invoice.id == inv_id)).scalar_one()
        inv.decision = DecisionType.HOLD
        inv.extracted_invoice_number = "INV-POLESS-1"
        inv.extracted_vendor_name = "Apex Cloud Infrastructure Inc."
        inv.currency = "USD"
        inv.total_amount = Decimal("5000.00")
        inv.po_id = None
        run = ProcessingRun(
            invoice_id=inv_id,
            status=RunStatus.COMPLETED,
            decision=DecisionType.HOLD,
            decision_reason="PO missing",
            test_mode=True,
        )
        db.add(run)
        cancelled_po = db.execute(
            select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-1004")
        ).scalar_one()
        cancelled_po.status = POStatus.CANCELLED
        cancelled_po_id = cancelled_po.id
        db.commit()

    # Must assign PO or check allow_non_po
    no_po = client.post(
        f"/api/invoices/{inv_id}/review",
        json={"reviewer_name": "Kavya Tester", "action": "APPROVE", "reason": "Missing PO check."},
    )
    assert no_po.status_code == 400

    # Cannot revive a CANCELLED PO
    cancelled = client.post(
        f"/api/invoices/{inv_id}/review",
        json={
            "reviewer_name": "Kavya Tester",
            "action": "APPROVE",
            "reason": "Testing cancelled PO guard.",
            "po_id": cancelled_po_id,
        },
    )
    assert cancelled.status_code == 409

    # Non-PO exception succeeds while keeping original ProcessingRun snapshot as HOLD
    ok = client.post(
        f"/api/invoices/{inv_id}/review",
        json={
            "reviewer_name": "Kavya Tester",
            "action": "APPROVE",
            "reason": "Executive non-PO exception approved.",
            "allow_non_po": True,
        },
    )
    assert ok.status_code == 200
    assert ok.json()["ledger"]["ledger_status"] == "NON_PO_EXCEPTION"

    audit = client.get(f"/api/audit-trail?invoice_id={inv_id}").json()
    assert audit["audit_entries"][0]["decision"] == "HOLD"
    assert audit["audit_entries"][0]["current_invoice_decision"] == "APPROVE"
    assert audit["review_actions"][0]["action"] == "APPROVE"


def test_concurrent_manual_review_only_one_succeeds(env):
    _, factory, tmp_path = env
    inv_id = _stage_invoice(factory, tmp_path, "race_review.pdf", "rr1")

    with factory() as db:
        po = db.execute(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-1003")).scalar_one()
        inv = db.execute(select(Invoice).where(Invoice.id == inv_id)).scalar_one()
        inv.decision = DecisionType.HOLD
        inv.extracted_invoice_number = "INV-RACE-REV"
        inv.currency = "USD"
        inv.total_amount = Decimal("4000.00")
        inv.po_id = po.id
        db.add(
            ProcessingRun(
                invoice_id=inv_id,
                status=RunStatus.COMPLETED,
                decision=DecisionType.HOLD,
                decision_reason="Needs manual sign-off",
                test_mode=True,
            )
        )
        db.commit()

    def _submit(name: str) -> int:
        with TestClient(app_main.app) as c:
            res = c.post(
                f"/api/invoices/{inv_id}/review",
                json={"reviewer_name": name, "action": "APPROVE", "reason": "Concurrent sign-off test."},
            )
            return res.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(_submit, ["Reviewer A", "Reviewer B"]))

    assert statuses == [200, 409]
    with factory() as db:
        assert len(db.execute(select(ReviewAction).where(ReviewAction.invoice_id == inv_id)).scalars().all()) == 1
        assert len(db.execute(select(InvoiceLedger).where(InvoiceLedger.invoice_id == inv_id)).scalars().all()) == 1


def test_sample_preview_no_orphan_delete_guards_simulator_and_stats(env):
    client, _, tmp_path = env

    # Read-only sample preview does not insert an Invoice row
    prev = client.get("/api/samples/demo_preview.pdf/pdf")
    assert prev.status_code == 200
    assert prev.headers["content-type"] == "application/pdf"
    assert client.get("/api/dashboard/stats").json()["counts"]["total"] == 0

    # Pending upload can be deleted cleanly
    up_pending = client.post(
        "/api/invoices/upload",
        files={"file": ("pending.pdf", _write_pdf(tmp_path / "p.pdf", "p"), "application/pdf")},
    )
    pending_id = up_pending.json()["id"]
    assert client.delete(f"/api/invoices/{pending_id}").status_code == 200
    assert client.get("/api/dashboard/stats").json()["counts"]["total"] == 0

    # Approved/committed invoice cannot be deleted; total_approved_amount updates
    inv1 = client.post(
        "/api/invoices/upload",
        files={"file": ("01_valid_invoice.pdf", _write_pdf(tmp_path / "v.pdf", "v"), "application/pdf")},
    ).json()["id"]
    assert client.post(f"/api/invoices/{inv1}/process?sync=true").json()["decision"] == "APPROVE"
    assert client.delete(f"/api/invoices/{inv1}").status_code == 409
    assert client.get("/api/dashboard/stats").json()["total_approved_amount"] == 10800.0

    # Simulator exposes both current_decision and latest_run_decision
    inv2 = client.post(
        "/api/invoices/upload",
        files={"file": ("03_near_duplicate_invoice.pdf", _write_pdf(tmp_path / "n.pdf", "n"), "application/pdf")},
    ).json()["id"]
    assert client.post(f"/api/invoices/{inv2}/process?sync=true").json()["decision"] == "HOLD"
    sim = client.post(
        f"/api/invoices/{inv2}/simulate-policy",
        json={"approve_max_pct": 5.0, "hold_max_pct": 15.0},
    )
    assert sim.status_code == 200
    assert sim.json()["current_decision"] == "HOLD"
    assert sim.json()["latest_run_decision"] == "HOLD"