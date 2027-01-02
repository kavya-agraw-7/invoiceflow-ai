from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.database import Base, get_db
from app.db_init import seed_synthetic_data
import app.main as app_main


def _pdf_bytes(tmp_path: Path, label: str) -> bytes:
    path = tmp_path / f"{label}.pdf"
    c = canvas.Canvas(str(path))
    c.drawString(72, 720, f"Synthetic API Test PDF — {label}")
    c.save()
    return path.read_bytes()


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "api_integration.db"
    test_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(test_engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA busy_timeout=5000;")
        cur.close()

    Base.metadata.create_all(bind=test_engine)
    test_session_local = sessionmaker(
        bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    with test_session_local() as db:
        seed_synthetic_data(db)

    def _override_get_db():
        db = test_session_local()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(settings, "test_mode", True)
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")
    monkeypatch.setattr(settings, "enable_demo_reset", True)
    monkeypatch.setattr(app_main, "SessionLocal", test_session_local)
    monkeypatch.setattr(app_main, "init_db", lambda: {"vendors_created": 0, "purchase_orders_created": 0})
    app_main.app.dependency_overrides[get_db] = _override_get_db

    try:
        with TestClient(app_main.app) as test_client:
            yield test_client, tmp_path
    finally:
        app_main.app.dependency_overrides.clear()
        test_engine.dispose()


def test_health_and_dashboard_stats(client):
    test_client, _ = client
    res = test_client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["ai_provider"] == "google-gemini"
    assert "gemini_fallback_models" in body
    assert body["database"]["vendors"] == 5
    assert body["database"]["purchase_orders"] == 5

    stats = test_client.get("/api/dashboard/stats")
    assert stats.status_code == 200
    assert stats.json()["counts"]["total"] == 0


def test_upload_validation_rejects_bad_files(client):
    test_client, _ = client
    assert (
        test_client.post("/api/invoices/upload", files={"file": ("notes.txt", b"hello", "text/plain")}).status_code
        == 400
    )
    assert (
        test_client.post(
            "/api/invoices/upload", files={"file": ("empty.pdf", b"", "application/pdf")}
        ).status_code
        == 400
    )
    assert (
        test_client.post(
            "/api/invoices/upload", files={"file": ("fake.pdf", b"not really a pdf", "application/pdf")}
        ).status_code
        == 400
    )


def test_upload_process_sync_and_po_endpoint(client):
    test_client, tmp_path = client
    upload = test_client.post(
        "/api/invoices/upload",
        files={"file": ("01_valid_invoice.pdf", _pdf_bytes(tmp_path, "valid1"), "application/pdf")},
    )
    assert upload.status_code == 200
    inv_id = upload.json()["id"]

    run_res = test_client.post(f"/api/invoices/{inv_id}/process?sync=true")
    assert run_res.status_code == 202
    assert run_res.json()["status"] == "COMPLETED"
    assert run_res.json()["decision"] == "APPROVE"

    pos = test_client.get("/api/purchase-orders")
    assert pos.status_code == 200
    po_1003 = next(p for p in pos.json()["purchase_orders"] if p["po_number"] == "PO-2026-1003")
    assert po_1003["invoiced_amount"] == 10800.0

    detail = test_client.get(f"/api/invoices/{inv_id}")
    assert detail.status_code == 200
    assert detail.json()["notification_draft"]["auto_sent"] is False


def test_hitl_review_policy_simulator_csv_and_reset(client):
    test_client, tmp_path = client

    # Seed baseline invoice (APPROVE) then near-duplicate (HOLD).
    inv1 = test_client.post(
        "/api/invoices/upload",
        files={"file": ("01_valid_invoice.pdf", _pdf_bytes(tmp_path, "base"), "application/pdf")},
    ).json()["id"]
    assert test_client.post(f"/api/invoices/{inv1}/process?sync=true").json()["decision"] == "APPROVE"

    inv2 = test_client.post(
        "/api/invoices/upload",
        files={"file": ("03_near_duplicate_invoice.pdf", _pdf_bytes(tmp_path, "near"), "application/pdf")},
    ).json()["id"]
    assert test_client.post(f"/api/invoices/{inv2}/process?sync=true").json()["decision"] == "HOLD"

    # Invalid simulator band rejected; valid band returns dry-run result.
    assert (
        test_client.post(
            f"/api/invoices/{inv2}/simulate-policy",
            json={"approve_max_pct": 10.0, "hold_max_pct": 5.0},
        ).status_code
        == 400
    )
    sim = test_client.post(
        f"/api/invoices/{inv2}/simulate-policy",
        json={"approve_max_pct": 5.0, "hold_max_pct": 15.0},
    )
    assert sim.status_code == 200
    assert sim.json()["simulated_decision"] == "HOLD"

    # Manual review approves HOLD invoice and commits PO balance transactionally.
    rev = test_client.post(
        f"/api/invoices/{inv2}/review",
        json={
            "reviewer_name": "Kavya Tester",
            "action": "APPROVE",
            "reason": "Verified formatting variant with vendor accounts team.",
        },
    )
    assert rev.status_code == 200
    assert rev.json()["previous_decision"] == "HOLD"
    assert rev.json()["decision"] == "APPROVE"
    assert rev.json()["ledger"]["ledger_status"] == "COMMITTED"

    # Second review on an already-APPROVED invoice returns 409 Conflict.
    assert (
        test_client.post(
            f"/api/invoices/{inv2}/review",
            json={"reviewer_name": "Kavya Tester", "action": "REJECT", "reason": "Duplicate review check."},
        ).status_code
        == 409
    )

    detail = test_client.get(f"/api/invoices/{inv2}").json()
    assert len(detail["review_actions"]) == 1

    # Formula injection neutralization + CSV export check.
    assert app_main._csv_safe("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    csv_res = test_client.get("/api/audit-trail/export.csv")
    assert csv_res.status_code == 200
    assert "text/csv" in csv_res.headers["content-type"]
    assert "INV-2026-0042" in csv_res.text

    # Demo reset restores clean synthetic seed state.
    reset_res = test_client.post("/api/admin/reset-demo")
    assert reset_res.status_code == 200
    assert reset_res.json()["vendors_created"] == 5
    assert reset_res.json()["purchase_orders_created"] == 5
    assert test_client.get("/api/dashboard/stats").json()["counts"]["total"] == 0


def test_audit_guards_block_delete_reprocess_and_recover_interrupted(client):
    from app.models import DecisionType, Invoice, ProcessingRun, RunStatus

    test_client, _ = client

    def _sample(name):
        return test_client.post("/api/invoices/select-sample", json={"filename": name}).json()["id"]

    done_id = _sample("01_valid_invoice.pdf")
    run = test_client.post(f"/api/invoices/{done_id}/process?sync=true").json()
    assert run["decision"] == "APPROVE"
    assert test_client.delete(f"/api/invoices/{done_id}").status_code == 409
    assert test_client.post(f"/api/invoices/{done_id}/process").status_code == 409

    stuck_id = _sample("02_duplicate_invoice.pdf")
    with app_main.SessionLocal() as db:
        db.add(ProcessingRun(invoice_id=stuck_id, status=RunStatus.RUNNING))
        db.commit()

    app_main._fail_interrupted_runs()

    with app_main.SessionLocal() as db:
        assert db.get(Invoice, stuck_id).decision == DecisionType.ERROR
