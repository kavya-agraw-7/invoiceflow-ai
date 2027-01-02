import asyncio
from contextlib import asynccontextmanager
import csv
from decimal import Decimal, ROUND_HALF_UP
import hashlib
from io import StringIO
import json
from pathlib import Path
import shutil
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Literal, Optional
import uuid

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, desc, func, or_, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, selectinload
from sse_starlette.sse import EventSourceResponse

from app.config import settings
from app.database import SessionLocal, get_db
from app.db_init import init_db, seed_synthetic_data
from app.models import (
    DecisionType,
    FindingSeverity,
    Invoice,
    InvoiceLedger,
    LedgerEntryType,
    POStatus,
    ProcessingEvent,
    ProcessingRun,
    PurchaseOrder,
    ReviewAction,
    RunStatus,
    ValidationFinding,
    Vendor,
)
from app.schemas.api import SelectSampleRequest
from app.services.extraction import ExtractionError, inspect_pdf_bytes
from app.services.notifications import generate_notification_draft
from app.services.pipeline import create_processing_run, execute_processing_run, utc_now
from app.services.rules_engine import InvoiceRulesEngine, RuleFinding
from app.utils.normalization import sanitize_filename


MAX_UPLOAD_BYTES = 20 * 1024 * 1024
UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MB
PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PDF_DIR = PROJECT_ROOT / "sample_data" / "pdfs"
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"


class ReviewRequest(BaseModel):
    reviewer_name: str = Field(min_length=2, max_length=120)
    action: Literal["APPROVE", "REJECT"]
    reason: str = Field(min_length=5, max_length=1000)
    po_id: Optional[int] = None
    allow_non_po: bool = False


class SimulatePolicyRequest(BaseModel):
    approve_max_pct: float = Field(ge=0.0, le=50.0)
    hold_max_pct: float = Field(ge=0.0, le=100.0)


def _csv_safe(value: Any) -> str:
    """Neutralize Excel formula injection on untrusted extracted strings."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _unlink_if_managed(filepath: Optional[str]) -> None:
    if not filepath:
        return
    try:
        upload_root = settings.upload_dir.resolve()
        candidate = Path(filepath).resolve()
        if candidate.is_file() and candidate.is_relative_to(upload_root):
            candidate.unlink(missing_ok=True)
    except OSError:
        pass


def _fail_interrupted_runs() -> None:
    """A restart kills worker threads; close their runs so they can be retried."""
    msg = "[INTERRUPTED] Server restarted while this run was in progress. Retry the invoice."
    with SessionLocal() as db:
        stale = db.execute(
            select(ProcessingRun).where(
                ProcessingRun.status.in_([RunStatus.PENDING, RunStatus.RUNNING])
            )
        ).scalars().all()
        for run in stale:
            run.status = RunStatus.FAILED
            run.decision = DecisionType.ERROR
            run.decision_reason = run.error_message = msg
            run.completed_at = utc_now()
            if run.invoice and run.invoice.decision == DecisionType.PENDING:
                run.invoice.decision = DecisionType.ERROR
                run.invoice.decision_reason = msg
        db.commit()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    init_db()
    _fail_interrupted_runs()
    yield


app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _serialize_po(po: PurchaseOrder) -> Dict[str, Any]:
    return {
        "id": po.id,
        "po_number": po.po_number,
        "vendor_id": po.vendor_id,
        "vendor_name": po.vendor.name if po.vendor else "",
        "description": po.description,
        "currency": po.currency,
        "total_amount": float(po.total_amount),
        "tax_rate": float(po.tax_rate) if po.tax_rate is not None else None,
        "invoiced_amount": float(po.invoiced_amount),
        "remaining_balance": float(po.remaining_balance),
        "status": po.status.value,
        "is_synthetic": po.is_synthetic,
        "updated_at": po.updated_at.isoformat() if po.updated_at else None,
    }


def _serialize_finding(f: ValidationFinding) -> Dict[str, Any]:
    return {
        "id": f.id,
        "run_id": f.run_id,
        "invoice_id": f.invoice_id,
        "rule_code": f.rule_code,
        "rule_name": f.rule_name,
        "severity": f.severity.value,
        "passed": f.passed,
        "message": f.message,
        "evidence_json": f.evidence_json,
        "suggested_action": f.suggested_action,
        "created_at": f.created_at.isoformat() if f.created_at else None,
    }


def _serialize_event(e: ProcessingEvent) -> Dict[str, Any]:
    return {
        "id": e.id,
        "run_id": e.run_id,
        "stage": e.stage.value,
        "status": e.status.value,
        "started_at": e.started_at.isoformat() if e.started_at else None,
        "completed_at": e.completed_at.isoformat() if e.completed_at else None,
        "output_json": e.output_json,
        "error_message": e.error_message,
    }


def _serialize_invoice_summary(inv: Invoice, latest_run_id: Optional[int]) -> Dict[str, Any]:
    return {
        "id": inv.id,
        "original_filename": inv.original_filename,
        "extracted_invoice_number": inv.extracted_invoice_number,
        "invoice_date": inv.invoice_date.isoformat() if inv.invoice_date else None,
        "vendor_id": inv.vendor_id,
        "extracted_vendor_name": inv.extracted_vendor_name,
        "po_id": inv.po_id,
        "extracted_po_number": inv.extracted_po_number,
        "currency": inv.currency,
        "total_amount": float(inv.total_amount) if inv.total_amount is not None else None,
        "decision": inv.decision.value,
        "decision_reason": inv.decision_reason,
        "suggested_next_action": inv.suggested_next_action,
        "is_synthetic": inv.is_synthetic,
        "latest_run_id": latest_run_id,
        "created_at": inv.created_at.isoformat() if inv.created_at else None,
        "updated_at": inv.updated_at.isoformat() if inv.updated_at else None,
    }


def _serialize_run_summary(run: ProcessingRun) -> Dict[str, Any]:
    """Read immutable decision snapshot stored on ProcessingRun, not live invoice state."""
    inv = run.invoice
    return {
        "id": run.id,
        "invoice_id": run.invoice_id,
        "original_filename": inv.original_filename if inv else "",
        "invoice_number": inv.extracted_invoice_number if inv else None,
        "vendor_name": inv.extracted_vendor_name if inv else None,
        "decision": run.decision.value,
        "current_invoice_decision": inv.decision.value if inv else DecisionType.PENDING.value,
        "status": run.status.value,
        "current_stage": run.current_stage.value if run.current_stage else None,
        "test_mode": run.test_mode,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "error_message": run.error_message,
    }


@app.get("/api/health")
def health_check(db: Session = Depends(get_db)) -> dict:
    vendor_count = db.execute(select(func.count(Vendor.id))).scalar_one()
    po_count = db.execute(select(func.count(PurchaseOrder.id))).scalar_one()
    return {
        "status": "ok",
        "app": settings.app_name,
        "version": settings.app_version,
        "test_mode": settings.test_mode,
        "ai_provider": "google-gemini",
        "gemini_model": settings.gemini_model,
        "gemini_fallback_models": settings.fallback_model_list,
        "gemini_api_configured": bool(settings.gemini_api_key),
        "enable_demo_reset": settings.enable_demo_reset,
        "tolerance_policy": {
            "approve_max_pct": float(settings.tolerance_approve_pct),
            "hold_max_pct": float(settings.tolerance_hold_pct),
        },
        "database": {"connected": True, "vendors": vendor_count, "purchase_orders": po_count},
    }


@app.get("/api/dashboard/stats")
def dashboard_stats(db: Session = Depends(get_db)) -> dict:
    counts = {
        "total": db.execute(select(func.count(Invoice.id))).scalar_one(),
        "approved": db.execute(
            select(func.count(Invoice.id)).where(Invoice.decision == DecisionType.APPROVE)
        ).scalar_one(),
        "held": db.execute(
            select(func.count(Invoice.id)).where(Invoice.decision == DecisionType.HOLD)
        ).scalar_one(),
        "rejected": db.execute(
            select(func.count(Invoice.id)).where(Invoice.decision == DecisionType.REJECT)
        ).scalar_one(),
        "errors": db.execute(
            select(func.count(Invoice.id)).where(Invoice.decision == DecisionType.ERROR)
        ).scalar_one(),
        "pending": db.execute(
            select(func.count(Invoice.id)).where(Invoice.decision == DecisionType.PENDING)
        ).scalar_one(),
    }
    total_approved_amount = db.execute(
        select(func.coalesce(func.sum(Invoice.total_amount), 0)).where(
            Invoice.decision == DecisionType.APPROVE
        )
    ).scalar_one()
    recent_runs = db.execute(
        select(ProcessingRun)
        .options(selectinload(ProcessingRun.invoice))
        .order_by(desc(ProcessingRun.started_at), desc(ProcessingRun.id))
        .limit(10)
    ).scalars().all()
    return {
        "counts": counts,
        "total_approved_amount": float(total_approved_amount),
        "test_mode": settings.test_mode,
        "gemini_model": settings.gemini_model,
        "enable_demo_reset": settings.enable_demo_reset,
        "tolerance_policy": {
            "approve_max_pct": float(settings.tolerance_approve_pct),
            "hold_max_pct": float(settings.tolerance_hold_pct),
            "note": "Configurable demo assumptions, not universal accounting rules.",
        },
        "recent_runs": [_serialize_run_summary(r) for r in recent_runs],
    }


@app.post("/api/invoices/upload")
async def upload_invoice(file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict:
    filename = sanitize_filename(file.filename)
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files (.pdf) are supported.")

    chunks: List[bytes] = []
    total_size = 0
    while True:
        chunk = await file.read(UPLOAD_CHUNK_SIZE)
        if not chunk:
            break
        total_size += len(chunk)
        if total_size > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="PDF exceeds 20 MB upload limit.")
        chunks.append(chunk)

    data = b"".join(chunks)
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Invalid PDF header (%PDF missing).")

    try:
        inspect_pdf_bytes(data, strict_structure=True)
    except ExtractionError as exc:
        raise HTTPException(status_code=400, detail=f"[{exc.code}] {exc.message}") from exc

    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    dest = (settings.upload_dir / f"{uuid.uuid4().hex}_{filename}").resolve()
    dest.write_bytes(data)

    inv = Invoice(
        original_filename=filename,
        stored_filepath=str(dest),
        file_hash=hashlib.sha256(data).hexdigest(),
        file_size_bytes=len(data),
        decision=DecisionType.PENDING,
        is_synthetic=False,
    )
    db.add(inv)
    db.commit()
    db.refresh(inv)
    return _serialize_invoice_summary(inv, latest_run_id=None)


@app.get("/api/samples")
def list_sample_invoices() -> dict:
    if not SAMPLE_PDF_DIR.exists():
        return {"samples": []}
    return {
        "samples": [
            {
                "filename": pdf.name,
                "size_bytes": pdf.stat().st_size,
                "label": pdf.stem.replace("_", " ").title(),
                "is_synthetic": True,
            }
            for pdf in sorted(SAMPLE_PDF_DIR.glob("*.pdf"))
        ]
    }


@app.get("/api/samples/{filename}/pdf")
def preview_sample_pdf(filename: str):
    """Read-only preview so browsing sample PDFs never creates orphan PENDING DB rows."""
    safe_name = sanitize_filename(filename)
    if not safe_name.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Sample filename must be a .pdf file.")

    source_dir = SAMPLE_PDF_DIR.resolve()
    source_path = (source_dir / safe_name).resolve()
    if not source_path.is_relative_to(source_dir) or not source_path.exists():
        raise HTTPException(status_code=404, detail=f"Sample PDF '{safe_name}' not found.")

    return FileResponse(
        path=source_path,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{safe_name}"'},
    )


@app.post("/api/invoices/select-sample")
def select_sample_invoice(payload: SelectSampleRequest, db: Session = Depends(get_db)) -> dict:
    safe_name = sanitize_filename(payload.filename)
    if not safe_name.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Sample filename must be a .pdf file.")

    source_dir = SAMPLE_PDF_DIR.resolve()
    source_path = (source_dir / safe_name).resolve()
    if not source_path.is_relative_to(source_dir) or not source_path.exists():
        raise HTTPException(status_code=404, detail=f"Sample PDF '{safe_name}' not found.")

    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    dest = (settings.upload_dir / f"{uuid.uuid4().hex}_{safe_name}").resolve()
    shutil.copy2(source_path, dest)
    data = dest.read_bytes()

    inv = Invoice(
        original_filename=safe_name,
        stored_filepath=str(dest),
        file_hash=hashlib.sha256(data).hexdigest(),
        file_size_bytes=len(data),
        decision=DecisionType.PENDING,
        is_synthetic=True,
    )
    db.add(inv)
    db.commit()
    db.refresh(inv)
    return _serialize_invoice_summary(inv, latest_run_id=None)


@app.get("/api/invoices")
def list_invoices(
    decision: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    vendor_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
) -> dict:
    stmt = select(Invoice).order_by(desc(Invoice.created_at), desc(Invoice.id))
    if decision and decision.upper() != "ALL":
        try:
            stmt = stmt.where(Invoice.decision == DecisionType(decision.upper()))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid decision filter: {decision}")
    if vendor_id is not None:
        stmt = stmt.where(Invoice.vendor_id == vendor_id)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                Invoice.original_filename.ilike(pattern),
                Invoice.extracted_invoice_number.ilike(pattern),
                Invoice.extracted_vendor_name.ilike(pattern),
                Invoice.extracted_po_number.ilike(pattern),
            )
        )

    invoices = db.execute(stmt).scalars().all()
    latest_runs = dict(
        db.execute(
            select(ProcessingRun.invoice_id, func.max(ProcessingRun.id)).group_by(
                ProcessingRun.invoice_id
            )
        ).all()
    )
    return {
        "invoices": [_serialize_invoice_summary(inv, latest_runs.get(inv.id)) for inv in invoices]
    }


@app.get("/api/invoices/{invoice_id}")
def get_invoice_detail(invoice_id: int, db: Session = Depends(get_db)) -> dict:
    inv = db.execute(
        select(Invoice)
        .options(
            selectinload(Invoice.processing_runs).selectinload(ProcessingRun.events),
            selectinload(Invoice.findings),
        )
        .where(Invoice.id == invoice_id)
    ).scalar_one_or_none()
    if inv is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")

    reviews = db.execute(
        select(ReviewAction)
        .where(ReviewAction.invoice_id == inv.id)
        .order_by(desc(ReviewAction.created_at), desc(ReviewAction.id))
    ).scalars().all()
    runs = sorted(inv.processing_runs, key=lambda r: r.id, reverse=True)
    return {
        **_serialize_invoice_summary(inv, runs[0].id if runs else None),
        "file_hash": inv.file_hash,
        "file_size_bytes": inv.file_size_bytes,
        "extracted_vendor_tax_id": inv.extracted_vendor_tax_id,
        "subtotal": float(inv.subtotal) if inv.subtotal is not None else None,
        "tax_amount": float(inv.tax_amount) if inv.tax_amount is not None else None,
        "tax_rate": float(inv.tax_rate) if inv.tax_rate is not None else None,
        "extracted_json": inv.extracted_json,
        "decision_evidence": inv.decision_evidence,
        "notification_draft": inv.notification_draft,
        "runs": [
            {
                **_serialize_run_summary(r),
                "decision_reason": r.decision_reason,
                "suggested_next_action": r.suggested_next_action,
                "events": [_serialize_event(ev) for ev in sorted(r.events, key=lambda x: x.id)],
            }
            for r in runs
        ],
        "findings": [_serialize_finding(f) for f in sorted(inv.findings, key=lambda x: x.id)],
        "review_actions": [
            {
                "id": ra.id,
                "reviewer_name": ra.reviewer_name,
                "action": ra.action.value,
                "previous_decision": ra.previous_decision.value,
                "reason": ra.reason,
                "ledger_status": ra.ledger_status,
                "created_at": ra.created_at.isoformat() if ra.created_at else None,
            }
            for ra in reviews
        ],
    }


@app.delete("/api/invoices/{invoice_id}")
def delete_invoice(invoice_id: int, db: Session = Depends(get_db)) -> dict:
    """Remove accidental or uncommitted uploads without resetting the entire database."""
    inv = db.execute(select(Invoice).where(Invoice.id == invoice_id)).scalar_one_or_none()
    if inv is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")

    active_run = db.execute(
        select(ProcessingRun.id).where(
            ProcessingRun.invoice_id == invoice_id,
            ProcessingRun.status.in_([RunStatus.PENDING, RunStatus.RUNNING]),
        )
    ).scalar_one_or_none()
    if active_run is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot delete invoice #{invoice_id} while run #{active_run} is active.",
        )

    ledger_commit = db.execute(
        select(InvoiceLedger.id).where(
            InvoiceLedger.invoice_id == invoice_id,
            InvoiceLedger.entry_type == LedgerEntryType.COMMIT,
        )
    ).scalar_one_or_none()
    if ledger_commit is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot delete invoice #{invoice_id} because it has committed PO ledger entries.",
        )

    if inv.decision not in (DecisionType.PENDING, DecisionType.ERROR):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Invoice #{invoice_id} has a recorded {inv.decision.value} decision and is kept "
                "for audit and duplicate detection."
            ),
        )

    filepath = inv.stored_filepath
    run_ids = db.execute(
        select(ProcessingRun.id).where(ProcessingRun.invoice_id == invoice_id)
    ).scalars().all()

    db.execute(delete(ReviewAction).where(ReviewAction.invoice_id == invoice_id))
    db.execute(delete(ValidationFinding).where(ValidationFinding.invoice_id == invoice_id))
    if run_ids:
        db.execute(delete(ProcessingEvent).where(ProcessingEvent.run_id.in_(run_ids)))
    db.execute(delete(ProcessingRun).where(ProcessingRun.invoice_id == invoice_id))
    db.execute(delete(Invoice).where(Invoice.id == invoice_id))
    db.commit()

    _unlink_if_managed(filepath)
    return {"status": "deleted", "invoice_id": invoice_id}


@app.get("/api/invoices/{invoice_id}/pdf")
def preview_invoice_pdf(invoice_id: int, db: Session = Depends(get_db)):
    inv = db.execute(select(Invoice).where(Invoice.id == invoice_id)).scalar_one_or_none()
    if inv is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    path = Path(inv.stored_filepath)
    if not path.exists():
        raise HTTPException(status_code=404, detail="PDF file not found on disk.")
    safe_dl = sanitize_filename(inv.original_filename)
    return FileResponse(
        path=path,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{safe_dl}"'},
    )


@app.post("/api/invoices/{invoice_id}/review")
def review_held_invoice(
    invoice_id: int, payload: ReviewRequest, db: Session = Depends(get_db)
) -> dict:
    """
    Atomic single-transaction HITL override for HOLD invoices.
    Uses CAS on invoices.decision and purchase_orders.version so concurrent reviews
    and PO updates cannot double-approve, double-commit, or revive CANCELLED POs.
    """
    reviewer = payload.reviewer_name.strip()
    reason = payload.reason.strip()
    if len(reviewer) < 2:
        raise HTTPException(status_code=400, detail="reviewer_name must be at least 2 characters.")
    if len(reason) < 5:
        raise HTTPException(status_code=400, detail="reason must be at least 5 characters.")

    new_decision = DecisionType(payload.action)
    max_retries = 8

    for attempt in range(max_retries):
        try:
            inv = db.execute(select(Invoice).where(Invoice.id == invoice_id)).scalar_one_or_none()
            if inv is None:
                raise HTTPException(status_code=404, detail="Invoice not found.")
            if inv.decision != DecisionType.HOLD:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Only HOLD invoices can be manually reviewed "
                        f"(current decision: {inv.decision.value})."
                    ),
                )

            target_po_id = payload.po_id if payload.po_id is not None else inv.po_id
            po: Optional[PurchaseOrder] = None
            ledger_info: Dict[str, Any] = {"ledger_status": "NOT_APPLICABLE"}
            currency_mismatch_override = False
            needs_new_commit = False
            commit_amount = Decimal("0.00")
            latest_run_id = db.execute(
                select(func.max(ProcessingRun.id)).where(ProcessingRun.invoice_id == inv.id)
            ).scalar_one_or_none()

            if new_decision == DecisionType.APPROVE:
                if inv.total_amount is None or inv.total_amount <= Decimal("0.00"):
                    raise HTTPException(
                        status_code=400,
                        detail="Cannot approve an invoice with a missing or non-positive total amount.",
                    )
                commit_amount = inv.total_amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                if target_po_id is None:
                    if not payload.allow_non_po:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                "No Purchase Order is linked to this invoice. Assign a PO "
                                "(po_id) or explicitly confirm allow_non_po=true."
                            ),
                        )
                    ledger_info = {"ledger_status": "NON_PO_EXCEPTION"}
                else:
                    po = db.execute(
                        select(PurchaseOrder).where(PurchaseOrder.id == target_po_id)
                    ).scalar_one_or_none()
                    if po is None:
                        raise HTTPException(status_code=404, detail=f"Purchase order #{target_po_id} not found.")
                    if po.status == POStatus.CANCELLED:
                        raise HTTPException(
                            status_code=409,
                            detail=f"Cannot approve against CANCELLED purchase order '{po.po_number}'.",
                        )

                    if inv.vendor_id is not None and po.vendor_id != inv.vendor_id:
                        raise HTTPException(
                            status_code=409,
                            detail=f"PO '{po.po_number}' belongs to a different vendor than this invoice.",
                        )

                    other_commit = db.execute(
                        select(InvoiceLedger).where(
                            InvoiceLedger.invoice_id == inv.id,
                            InvoiceLedger.po_id != po.id,
                            InvoiceLedger.entry_type == LedgerEntryType.COMMIT,
                        )
                    ).scalar_one_or_none()
                    if other_commit is not None:
                        raise HTTPException(
                            status_code=409,
                            detail=(
                                f"Invoice #{inv.id} already has a ledger commit on PO "
                                f"#{other_commit.po_id}."
                            ),
                        )

                    currency_mismatch_override = bool(
                        inv.currency and po.currency.upper() != inv.currency.upper()
                    )

                    existing_same = db.execute(
                        select(InvoiceLedger).where(
                            InvoiceLedger.po_id == po.id,
                            InvoiceLedger.invoice_id == inv.id,
                            InvoiceLedger.entry_type == LedgerEntryType.COMMIT,
                        )
                    ).scalar_one_or_none()
                    if existing_same is not None:
                        ledger_info = {
                            "ledger_status": "ALREADY_COMMITTED_IDEMPOTENT",
                            "po_number": po.po_number,
                            "committed_amount": float(existing_same.amount),
                            "po_invoiced_amount": float(po.invoiced_amount),
                            "po_remaining_balance": float(po.total_amount - po.invoiced_amount),
                        }
                    else:
                        if latest_run_id is None:
                            raise HTTPException(
                                status_code=409,
                                detail="Cannot commit PO ledger entry without a processing run.",
                            )
                        needs_new_commit = True
                        projected_invoiced = (po.invoiced_amount + commit_amount).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        projected_status = (
                            POStatus.CLOSED
                            if projected_invoiced >= po.total_amount
                            else POStatus.PARTIALLY_INVOICED
                        )
                        ledger_info = {
                            "ledger_status": "COMMITTED",
                            "po_number": po.po_number,
                            "committed_amount": float(commit_amount),
                            "po_invoiced_amount": float(projected_invoiced),
                            "po_remaining_balance": float(po.total_amount - projected_invoiced),
                            "po_status": projected_status.value,
                        }

            new_reason = f"[Manual Override by {reviewer}] {reason}"
            next_action = (
                "Proceed to scheduled payment under manual override."
                if new_decision == DecisionType.APPROVE
                else "Archive rejection and send updated draft notification."
            )
            new_evidence = {
                **(inv.decision_evidence or {}),
                "manual_override": {
                    "reviewer": reviewer,
                    "previous_decision": DecisionType.HOLD.value,
                    "new_decision": new_decision.value,
                    "reason": reason,
                    "assigned_po_number": po.po_number if po else None,
                    "allow_non_po": payload.allow_non_po if new_decision == DecisionType.APPROVE else False,
                    "currency_mismatch_override": currency_mismatch_override,
                },
                "ledger": ledger_info,
            }

            vendor = (
                db.execute(select(Vendor).where(Vendor.id == inv.vendor_id)).scalar_one_or_none()
                if inv.vendor_id
                else None
            )
            draft_invoice = SimpleNamespace(
                id=inv.id,
                extracted_invoice_number=inv.extracted_invoice_number,
                extracted_vendor_name=inv.extracted_vendor_name,
                extracted_po_number=po.po_number if po else inv.extracted_po_number,
                currency=inv.currency,
                total_amount=inv.total_amount,
                decision=new_decision,
                decision_reason=new_reason,
                suggested_next_action=next_action,
            )
            draft = generate_notification_draft(
                invoice=draft_invoice,  # type: ignore[arg-type]
                vendor=vendor,
                failed_checks=["MANUAL_OVERRIDE"] if new_decision == DecisionType.REJECT else [],
                missing_fields=[],
            )

            # Atomic CAS on Invoice claims the review slot and serializes concurrent reviewers.
            inv_cas = db.execute(
                update(Invoice)
                .where(Invoice.id == invoice_id, Invoice.decision == DecisionType.HOLD)
                .values(
                    decision=new_decision,
                    po_id=target_po_id if new_decision == DecisionType.APPROVE else inv.po_id,
                    decision_reason=new_reason,
                    suggested_next_action=next_action,
                    decision_evidence=new_evidence,
                    notification_draft=draft,
                    updated_at=utc_now(),
                )
            )
            if inv_cas.rowcount == 0:
                db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="Invoice was already reviewed or is no longer in HOLD status.",
                )

            if needs_new_commit and po is not None and latest_run_id is not None:
                projected_invoiced = (po.invoiced_amount + commit_amount).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                projected_status = (
                    POStatus.CLOSED
                    if projected_invoiced >= po.total_amount
                    else POStatus.PARTIALLY_INVOICED
                )
                po_cas = db.execute(
                    update(PurchaseOrder)
                    .where(
                        PurchaseOrder.id == po.id,
                        PurchaseOrder.version == po.version,
                        PurchaseOrder.status != POStatus.CANCELLED,
                    )
                    .values(
                        invoiced_amount=projected_invoiced,
                        status=projected_status,
                        version=po.version + 1,
                        updated_at=utc_now(),
                    )
                )
                if po_cas.rowcount == 0:
                    db.rollback()
                    time.sleep(0.02 * (attempt + 1))
                    continue

                db.add(
                    InvoiceLedger(
                        po_id=po.id,
                        invoice_id=inv.id,
                        run_id=latest_run_id,
                        amount=commit_amount,
                        entry_type=LedgerEntryType.COMMIT,
                    )
                )

            review = ReviewAction(
                invoice_id=invoice_id,
                reviewer_name=reviewer,
                action=new_decision,
                previous_decision=DecisionType.HOLD,
                reason=reason,
                ledger_status=str(ledger_info.get("ledger_status")),
            )
            db.add(review)
            db.commit()
            db.refresh(review)

            return {
                "invoice_id": invoice_id,
                "previous_decision": DecisionType.HOLD.value,
                "decision": new_decision.value,
                "po_id": target_po_id if new_decision == DecisionType.APPROVE else inv.po_id,
                "ledger": ledger_info,
                "review_id": review.id,
            }

        except HTTPException:
            db.rollback()
            raise
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail="Concurrent ledger or review conflict detected. Refresh and retry.",
            ) from exc
        except OperationalError as exc:
            db.rollback()
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                time.sleep(0.05 * (attempt + 1))
                continue
            raise

    raise HTTPException(
        status_code=503,
        detail="Could not acquire optimistic lock to complete review. Please retry.",
    )


@app.post("/api/invoices/{invoice_id}/simulate-policy")
def simulate_tolerance_policy(
    invoice_id: int, payload: SimulatePolicyRequest, db: Session = Depends(get_db)
) -> dict:
    if payload.hold_max_pct < payload.approve_max_pct:
        raise HTTPException(
            status_code=400, detail="hold_max_pct must be greater than or equal to approve_max_pct."
        )

    inv = db.execute(select(Invoice).where(Invoice.id == invoice_id)).scalar_one_or_none()
    if inv is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")

    latest_run = db.execute(
        select(ProcessingRun)
        .where(ProcessingRun.invoice_id == invoice_id)
        .order_by(desc(ProcessingRun.id))
        .limit(1)
    ).scalar_one_or_none()
    if latest_run is None:
        raise HTTPException(status_code=404, detail="No processing runs found for this invoice.")

    stored = db.execute(
        select(ValidationFinding)
        .where(ValidationFinding.run_id == latest_run.id)
        .order_by(ValidationFinding.id)
    ).scalars().all()

    sim_engine = InvoiceRulesEngine(
        approve_tolerance_pct=Decimal(str(payload.approve_max_pct)),
        hold_tolerance_pct=Decimal(str(payload.hold_max_pct)),
    )
    simulated_findings: List[RuleFinding] = []
    changed_rules: List[Dict[str, Any]] = []

    for f in stored:
        new_sev = sim_engine.re_evaluate_variance_finding(f.rule_code, f.evidence_json)
        sev = new_sev if new_sev is not None else f.severity
        passed = f.passed if new_sev is None else (sev in (FindingSeverity.INFO, FindingSeverity.WARN))
        if sev != f.severity:
            changed_rules.append({"rule_code": f.rule_code, "from": f.severity.value, "to": sev.value})
        simulated_findings.append(
            RuleFinding(
                rule_code=f.rule_code,
                rule_name=f.rule_name,
                severity=sev,
                passed=passed,
                message=f.message,
                evidence_json=f.evidence_json or {},
                suggested_action=f.suggested_action,
            )
        )

    sim_result = sim_engine.decide(simulated_findings)
    return {
        "invoice_id": invoice_id,
        "current_decision": inv.decision.value,
        "latest_run_decision": latest_run.decision.value,
        "policy": {
            "approve_max_pct": payload.approve_max_pct,
            "hold_max_pct": payload.hold_max_pct,
        },
        "simulated_decision": sim_result.decision.value,
        "reason": sim_result.reason,
        "changed_rules": changed_rules,
        "note": "hold_max_pct caps at 100%; larger variances remain REJECT.",
    }


@app.post("/api/invoices/{invoice_id}/process", status_code=202)
def start_invoice_processing(
    invoice_id: int, sync: bool = Query(default=False), db: Session = Depends(get_db)
) -> dict:
    inv = db.execute(select(Invoice).where(Invoice.id == invoice_id)).scalar_one_or_none()
    if inv is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")

    finalised = (
        inv.decision == DecisionType.APPROVE
        or db.execute(select(ReviewAction.id).where(ReviewAction.invoice_id == inv.id)).first()
    )
    if finalised:
        raise HTTPException(
            status_code=409,
            detail=f"Invoice #{inv.id} is already approved or manually reviewed and cannot be re-processed.",
        )

    active_run = db.execute(
        select(ProcessingRun.id).where(
            ProcessingRun.invoice_id == inv.id,
            ProcessingRun.status.in_([RunStatus.PENDING, RunStatus.RUNNING]),
        )
    ).scalar_one_or_none()
    if active_run is not None:
        raise HTTPException(
            status_code=409, detail=f"Invoice #{inv.id} already has an active run (#{active_run})."
        )

    try:
        run = create_processing_run(db, invoice_id=inv.id, test_mode=settings.test_mode)
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail=f"Invoice #{inv.id} already has an active processing run."
        ) from exc

    if sync:
        execute_processing_run(run.id, session_factory=SessionLocal)
        db.expire_all()
        refreshed = db.execute(
            select(ProcessingRun)
            .options(selectinload(ProcessingRun.invoice))
            .where(ProcessingRun.id == run.id)
        ).scalar_one()
        return _serialize_run_summary(refreshed)

    worker = threading.Thread(
        target=execute_processing_run, args=(run.id, SessionLocal), daemon=True
    )
    worker.start()
    return {
        "run_id": run.id,
        "invoice_id": inv.id,
        "status": run.status.value,
        "test_mode": run.test_mode,
        "stream_url": f"/api/runs/{run.id}/stream",
    }


@app.get("/api/runs")
def list_runs(
    limit: int = Query(default=25, ge=1, le=200), db: Session = Depends(get_db)
) -> dict:
    runs = db.execute(
        select(ProcessingRun)
        .options(selectinload(ProcessingRun.invoice))
        .order_by(desc(ProcessingRun.started_at), desc(ProcessingRun.id))
        .limit(limit)
    ).scalars().all()
    return {"runs": [_serialize_run_summary(r) for r in runs]}


@app.get("/api/runs/{run_id}")
def get_run_detail(run_id: int, db: Session = Depends(get_db)) -> dict:
    run = db.execute(
        select(ProcessingRun)
        .options(
            selectinload(ProcessingRun.invoice),
            selectinload(ProcessingRun.events),
            selectinload(ProcessingRun.findings),
        )
        .where(ProcessingRun.id == run_id)
    ).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail="Processing run not found.")

    return {
        **_serialize_run_summary(run),
        "events": [_serialize_event(e) for e in sorted(run.events, key=lambda x: x.id)],
        "findings": [_serialize_finding(f) for f in sorted(run.findings, key=lambda x: x.id)],
        "notification_draft": run.invoice.notification_draft if run.invoice else None,
        "decision_reason": run.decision_reason,
        "decision_evidence": run.invoice.decision_evidence if run.invoice else None,
        "suggested_next_action": run.suggested_next_action,
    }


@app.get("/api/runs/{run_id}/stream")
async def stream_processing_run(run_id: int, request: Request):
    with SessionLocal() as check_db:
        exists = check_db.execute(
            select(ProcessingRun.id).where(ProcessingRun.id == run_id)
        ).scalar_one_or_none()
        if exists is None:
            raise HTTPException(status_code=404, detail="Processing run not found.")

    async def event_generator():
        last_snapshots: Dict[str, str] = {}
        last_findings_count = -1
        while True:
            if await request.is_disconnected():
                break

            with SessionLocal() as db:
                run = db.execute(
                    select(ProcessingRun)
                    .options(
                        selectinload(ProcessingRun.invoice),
                        selectinload(ProcessingRun.events),
                        selectinload(ProcessingRun.findings),
                    )
                    .where(ProcessingRun.id == run_id)
                ).scalar_one_or_none()
                if run is None:
                    yield {"event": "error", "data": json.dumps({"message": "Run disappeared."})}
                    break

                serialized_findings = [
                    _serialize_finding(f) for f in sorted(run.findings, key=lambda x: x.id)
                ]
                if len(serialized_findings) != last_findings_count:
                    last_findings_count = len(serialized_findings)
                    yield {
                        "event": "findings_update",
                        "data": json.dumps({"findings": serialized_findings}),
                    }

                for ev in sorted(run.events, key=lambda x: x.id):
                    snapshot = json.dumps(_serialize_event(ev), sort_keys=True)
                    if last_snapshots.get(ev.stage.value) != snapshot:
                        last_snapshots[ev.stage.value] = snapshot
                        yield {"event": "stage_update", "data": snapshot}

                if run.status in (RunStatus.COMPLETED, RunStatus.FAILED):
                    done_payload = {
                        **_serialize_run_summary(run),
                        "findings": serialized_findings,
                        "decision_reason": run.decision_reason,
                        "suggested_next_action": run.suggested_next_action,
                        "notification_draft": run.invoice.notification_draft if run.invoice else None,
                    }
                    yield {"event": "run_complete", "data": json.dumps(done_payload)}
                    break

            await asyncio.sleep(0.15)

    return EventSourceResponse(
        event_generator(),
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/purchase-orders")
def list_purchase_orders(db: Session = Depends(get_db)) -> dict:
    pos = db.execute(
        select(PurchaseOrder)
        .options(selectinload(PurchaseOrder.vendor))
        .order_by(PurchaseOrder.po_number)
    ).scalars().all()
    return {"purchase_orders": [_serialize_po(po) for po in pos]}


@app.get("/api/purchase-orders/{po_id}")
def get_purchase_order_detail(po_id: int, db: Session = Depends(get_db)) -> dict:
    po = db.execute(
        select(PurchaseOrder)
        .options(
            selectinload(PurchaseOrder.vendor),
            selectinload(PurchaseOrder.invoices),
            selectinload(PurchaseOrder.ledger_entries).selectinload(InvoiceLedger.invoice),
        )
        .where(PurchaseOrder.id == po_id)
    ).scalar_one_or_none()
    if po is None:
        raise HTTPException(status_code=404, detail="Purchase order not found.")

    return {
        **_serialize_po(po),
        "vendor": {
            "id": po.vendor.id,
            "name": po.vendor.name,
            "tax_id": po.vendor.tax_id,
            "email": po.vendor.email,
            "status": po.vendor.status.value,
        },
        "ledger_entries": [
            {
                "id": entry.id,
                "po_id": entry.po_id,
                "invoice_id": entry.invoice_id,
                "invoice_number": entry.invoice.extracted_invoice_number if entry.invoice else None,
                "run_id": entry.run_id,
                "amount": float(entry.amount),
                "entry_type": entry.entry_type.value,
                "created_at": entry.created_at.isoformat() if entry.created_at else None,
            }
            for entry in sorted(po.ledger_entries, key=lambda e: e.id, reverse=True)
        ],
        "linked_invoices": [
            _serialize_invoice_summary(inv, latest_run_id=None)
            for inv in sorted(po.invoices, key=lambda i: i.id, reverse=True)
        ],
    }


@app.get("/api/vendors")
def list_vendors(db: Session = Depends(get_db)) -> dict:
    vendors = db.execute(select(Vendor).order_by(Vendor.name)).scalars().all()
    return {
        "vendors": [
            {
                "id": v.id,
                "name": v.name,
                "tax_id": v.tax_id,
                "aliases": v.aliases or [],
                "email": v.email,
                "status": v.status.value,
                "payment_terms_days": v.payment_terms_days,
                "is_synthetic": v.is_synthetic,
            }
            for v in vendors
        ]
    }


@app.get("/api/audit-trail")
def get_audit_trail(
    invoice_id: Optional[int] = Query(default=None),
    decision: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    stmt = (
        select(ProcessingRun)
        .options(selectinload(ProcessingRun.invoice), selectinload(ProcessingRun.findings))
        .order_by(desc(ProcessingRun.started_at), desc(ProcessingRun.id))
        .limit(limit)
    )
    if invoice_id is not None:
        stmt = stmt.where(ProcessingRun.invoice_id == invoice_id)

    filter_decision: Optional[DecisionType] = None
    if decision and decision.upper() != "ALL":
        try:
            filter_decision = DecisionType(decision.upper())
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid decision filter: {decision}")
        stmt = stmt.where(ProcessingRun.decision == filter_decision)

    runs = db.execute(stmt).scalars().all()

    rev_stmt = (
        select(ReviewAction)
        .order_by(desc(ReviewAction.created_at), desc(ReviewAction.id))
        .limit(limit)
    )
    if invoice_id is not None:
        rev_stmt = rev_stmt.where(ReviewAction.invoice_id == invoice_id)
    if filter_decision is not None:
        rev_stmt = rev_stmt.where(ReviewAction.action == filter_decision)
    reviews = db.execute(rev_stmt).scalars().all()

    inv_map: Dict[int, Invoice] = {}
    rev_inv_ids = {ra.invoice_id for ra in reviews}
    if rev_inv_ids:
        for inv in db.execute(select(Invoice).where(Invoice.id.in_(rev_inv_ids))).scalars().all():
            inv_map[inv.id] = inv

    return {
        "audit_entries": [
            {
                **_serialize_run_summary(r),
                "decision_reason": r.decision_reason,
                "suggested_next_action": r.suggested_next_action,
                "findings": [_serialize_finding(f) for f in sorted(r.findings, key=lambda x: x.id)],
            }
            for r in runs
        ],
        "review_actions": [
            {
                "id": ra.id,
                "invoice_id": ra.invoice_id,
                "invoice_number": (
                    inv_map[ra.invoice_id].extracted_invoice_number
                    if ra.invoice_id in inv_map
                    else None
                ),
                "original_filename": (
                    inv_map[ra.invoice_id].original_filename if ra.invoice_id in inv_map else ""
                ),
                "reviewer_name": ra.reviewer_name,
                "action": ra.action.value,
                "previous_decision": ra.previous_decision.value,
                "reason": ra.reason,
                "ledger_status": ra.ledger_status,
                "created_at": ra.created_at.isoformat() if ra.created_at else None,
            }
            for ra in reviews
        ],
    }


@app.get("/api/audit-trail/export.csv")
def export_audit_trail_csv(decision: Optional[str] = Query(default=None), db: Session = Depends(get_db)):
    filter_decision: Optional[DecisionType] = None
    if decision and decision.upper() != "ALL":
        try:
            filter_decision = DecisionType(decision.upper())
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid decision filter: {decision}")

    run_stmt = (
        select(ProcessingRun)
        .options(selectinload(ProcessingRun.invoice), selectinload(ProcessingRun.findings))
        .order_by(desc(ProcessingRun.started_at), desc(ProcessingRun.id))
    )
    rev_stmt = select(ReviewAction).order_by(desc(ReviewAction.created_at), desc(ReviewAction.id))
    if filter_decision is not None:
        run_stmt = run_stmt.where(ProcessingRun.decision == filter_decision)
        rev_stmt = rev_stmt.where(ReviewAction.action == filter_decision)

    runs = db.execute(run_stmt).scalars().all()
    reviews = db.execute(rev_stmt).scalars().all()

    inv_map: Dict[int, Invoice] = {}
    rev_inv_ids = {ra.invoice_id for ra in reviews}
    if rev_inv_ids:
        for inv in db.execute(select(Invoice).where(Invoice.id.in_(rev_inv_ids))).scalars().all():
            inv_map[inv.id] = inv

    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "record_type", "run_id", "invoice_id", "filename", "invoice_number",
        "vendor_name", "po_number", "currency", "total_amount", "run_status",
        "decision", "current_invoice_decision", "reviewer_name", "failed_rules",
        "reason", "test_mode", "started_at", "completed_at",
    ])
    for r in runs:
        inv = r.invoice
        failed_codes = ";".join(f.rule_code for f in r.findings if not f.passed)
        writer.writerow([
            "RUN",
            r.id,
            r.invoice_id,
            _csv_safe(inv.original_filename if inv else ""),
            _csv_safe(inv.extracted_invoice_number if inv else ""),
            _csv_safe(inv.extracted_vendor_name if inv else ""),
            _csv_safe(inv.extracted_po_number if inv else ""),
            _csv_safe(inv.currency if inv else ""),
            float(inv.total_amount) if inv and inv.total_amount is not None else "",
            r.status.value,
            r.decision.value,
            inv.decision.value if inv else "",
            "",
            _csv_safe(failed_codes),
            _csv_safe(r.decision_reason),
            r.test_mode,
            r.started_at.isoformat() if r.started_at else "",
            r.completed_at.isoformat() if r.completed_at else "",
        ])

    for ra in reviews:
        inv = inv_map.get(ra.invoice_id)
        writer.writerow([
            "MANUAL_REVIEW",
            "",
            ra.invoice_id,
            _csv_safe(inv.original_filename if inv else ""),
            _csv_safe(inv.extracted_invoice_number if inv else ""),
            _csv_safe(inv.extracted_vendor_name if inv else ""),
            _csv_safe(inv.extracted_po_number if inv else ""),
            _csv_safe(inv.currency if inv else ""),
            float(inv.total_amount) if inv and inv.total_amount is not None else "",
            "OVERRIDE",
            ra.action.value,
            inv.decision.value if inv else "",
            _csv_safe(ra.reviewer_name),
            "",
            _csv_safe(ra.reason),
            "",
            ra.created_at.isoformat() if ra.created_at else "",
            ra.created_at.isoformat() if ra.created_at else "",
        ])

    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="invoiceflow_audit_trail.csv"'},
    )


@app.post("/api/admin/reset-demo")
def reset_demo_data(db: Session = Depends(get_db)) -> dict:
    if not settings.enable_demo_reset:
        raise HTTPException(status_code=403, detail="Demo reset is disabled by configuration.")

    active = db.execute(
        select(ProcessingRun.id).where(
            ProcessingRun.status.in_([RunStatus.PENDING, RunStatus.RUNNING])
        )
    ).scalars().first()
    if active is not None:
        raise HTTPException(status_code=409, detail=f"Cannot reset while run #{active} is still active.")

    db.execute(delete(ReviewAction))
    db.execute(delete(InvoiceLedger))
    db.execute(delete(ValidationFinding))
    db.execute(delete(ProcessingEvent))
    db.execute(delete(ProcessingRun))
    db.execute(delete(Invoice))
    db.execute(delete(PurchaseOrder))
    db.execute(delete(Vendor))
    db.commit()

    upload_root = settings.upload_dir.resolve()
    if upload_root.exists():
        for entry in upload_root.iterdir():
            if entry.is_file() and entry.resolve().is_relative_to(upload_root):
                entry.unlink(missing_ok=True)

    summary = seed_synthetic_data(db)
    return {"status": "reset_complete", **summary}


# Serve the compiled React SPA in single-service cloud deployments (registered last).
if (FRONTEND_DIST_DIR / "index.html").is_file():

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_frontend(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found.")

        dist_root = FRONTEND_DIST_DIR.resolve()
        if full_path:
            candidate = (dist_root / full_path).resolve()
            if candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)

        return FileResponse(dist_root / "index.html")