from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import inspect
from pathlib import Path
import threading
import time
from typing import Callable, List, Optional

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.database import SessionLocal
from app.models import (
    DecisionType,
    ExtractionCache,
    FindingSeverity,
    Invoice,
    InvoiceLedger,
    LedgerEntryType,
    POStatus,
    ProcessingEvent,
    ProcessingRun,
    ProcessingStage,
    PurchaseOrder,
    RunStatus,
    StageStatus,
    ValidationFinding,
)
from app.schemas.extraction import InvoiceExtractionResult
from app.services.extraction import (
    EXTRACTION_SYSTEM_PROMPT,
    ExtractionError,
    GeminiInvoiceExtractor,
    inspect_pdf_bytes,
)
from app.services.notifications import generate_notification_draft
from app.services.rules_engine import InvoiceRulesEngine, RuleFinding


STAGE_ORDER: List[ProcessingStage] = [
    ProcessingStage.INGEST,
    ProcessingStage.EXTRACT,
    ProcessingStage.VALIDATE,
    ProcessingStage.MATCH,
    ProcessingStage.DECIDE,
    ProcessingStage.NOTIFY,
]


# Duplicate check -> decision -> ledger commit must not interleave between runs, otherwise two
# copies of one invoice processed together could both be approved. Single-process deployment.
_DECISION_LOCK = threading.Lock()
_PROMPT_HASH = hashlib.sha256(EXTRACTION_SYSTEM_PROMPT.encode()).hexdigest()[:16]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def create_processing_run(
    db: Session,
    invoice_id: int,
    test_mode: Optional[bool] = None,
) -> ProcessingRun:
    use_test_mode = settings.test_mode if test_mode is None else test_mode
    run = ProcessingRun(
        invoice_id=invoice_id,
        status=RunStatus.PENDING,
        current_stage=ProcessingStage.INGEST,
        decision=DecisionType.PENDING,
        test_mode=use_test_mode,
        started_at=utc_now(),
    )
    try:
        db.add(run)
        db.flush()

        for stage in STAGE_ORDER:
            db.add(ProcessingEvent(run_id=run.id, stage=stage, status=StageStatus.PENDING))

        db.commit()
        db.refresh(run)
        return run
    except IntegrityError:
        db.rollback()
        raise


def _set_stage_state(
    db: Session,
    run: ProcessingRun,
    stage: ProcessingStage,
    status: StageStatus,
    output_json: Optional[dict] = None,
    error_message: Optional[str] = None,
) -> None:
    event = db.execute(
        select(ProcessingEvent).where(
            ProcessingEvent.run_id == run.id,
            ProcessingEvent.stage == stage,
        )
    ).scalar_one()

    now = utc_now()
    if status == StageStatus.RUNNING:
        event.started_at = now
        run.current_stage = stage
    elif status in (StageStatus.COMPLETED, StageStatus.FAILED):
        if event.started_at is None:
            event.started_at = now
        event.completed_at = now

    event.status = status
    if output_json is not None:
        event.output_json = output_json
    if error_message is not None:
        event.error_message = error_message
    db.commit()


def _persist_findings(
    db: Session, run_id: int, invoice_id: int, findings: List[RuleFinding]
) -> None:
    for f in findings:
        db.add(
            ValidationFinding(
                run_id=run_id,
                invoice_id=invoice_id,
                rule_code=f.rule_code,
                rule_name=f.rule_name,
                severity=f.severity,
                passed=f.passed,
                message=f.message,
                evidence_json=f.evidence_json,
                suggested_action=f.suggested_action,
            )
        )
    db.commit()


def commit_po_balance_transactionally(
    session_factory: sessionmaker,
    rules_engine: InvoiceRulesEngine,
    po_id: int,
    invoice_id: int,
    run_id: int,
    commit_amount: Decimal,
    allow_over_balance: bool = False,
    max_retries: int = 8,
) -> tuple[bool, dict, Optional[RuleFinding]]:
    """
    Optimistic-locked PO balance update guarded by UniqueConstraint(po_id, invoice_id, entry_type).
    Refuses non-positive commits, CANCELLED POs, and silent amount/PO drift on re-runs.
    """
    commit_amount = commit_amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if commit_amount <= Decimal("0.00"):
        return (
            False,
            {"ledger_status": "ABORTED_NON_POSITIVE_AMOUNT"},
            RuleFinding(
                rule_code="INVALID_AMOUNT",
                rule_name="Positive Total Amount",
                severity=FindingSeverity.REJECT,
                passed=False,
                message=f"Cannot commit non-positive amount ({commit_amount}) to PO ledger.",
                evidence_json={"commit_amount": float(commit_amount)},
                suggested_action="Reject or route to credit-memo workflow.",
            ),
        )

    for attempt in range(max_retries):
        with session_factory() as tx:
            try:
                other_commit = tx.execute(
                    select(InvoiceLedger).where(
                        InvoiceLedger.invoice_id == invoice_id,
                        InvoiceLedger.po_id != po_id,
                        InvoiceLedger.entry_type == LedgerEntryType.COMMIT,
                    )
                ).scalar_one_or_none()
                if other_commit is not None:
                    prev_po = tx.execute(
                        select(PurchaseOrder).where(PurchaseOrder.id == other_commit.po_id)
                    ).scalar_one_or_none()
                    prev_po_label = prev_po.po_number if prev_po else f"PO #{other_commit.po_id}"
                    return (
                        False,
                        {
                            "ledger_status": "ABORTED_PO_DRIFT",
                            "previous_po_number": prev_po_label,
                            "previous_committed_amount": float(other_commit.amount),
                        },
                        RuleFinding(
                            rule_code="LEDGER_AMOUNT_DRIFT",
                            rule_name="Ledger Consistency Check",
                            severity=FindingSeverity.HOLD,
                            passed=False,
                            message=(
                                f"Invoice was previously committed ({other_commit.amount}) to "
                                f"{prev_po_label}, but this run matched PO #{po_id}."
                            ),
                            evidence_json={
                                "previous_po_id": other_commit.po_id,
                                "previous_po_number": prev_po_label,
                                "previous_amount": float(other_commit.amount),
                                "new_po_id": po_id,
                                "new_amount": float(commit_amount),
                            },
                            suggested_action=(
                                "Hold for AP review; reverse the prior commitment before reallocating PO."
                            ),
                        ),
                    )

                existing = tx.execute(
                    select(InvoiceLedger).where(
                        InvoiceLedger.po_id == po_id,
                        InvoiceLedger.invoice_id == invoice_id,
                        InvoiceLedger.entry_type == LedgerEntryType.COMMIT,
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    po = tx.execute(
                        select(PurchaseOrder).where(PurchaseOrder.id == po_id)
                    ).scalar_one()
                    amount_changed = existing.amount != commit_amount
                    ledger_payload = {
                        "ledger_status": (
                            "ABORTED_AMOUNT_DRIFT"
                            if amount_changed and not allow_over_balance
                            else "ALREADY_COMMITTED_IDEMPOTENT"
                        ),
                        "amount_drift_detected": amount_changed,
                        "po_number": po.po_number,
                        "committed_amount": float(existing.amount),
                        "new_amount": float(commit_amount),
                        "po_invoiced_amount": float(po.invoiced_amount),
                        "po_remaining_balance": float(po.total_amount - po.invoiced_amount),
                    }
                    if amount_changed and not allow_over_balance:
                        return (
                            False,
                            ledger_payload,
                            RuleFinding(
                                rule_code="LEDGER_AMOUNT_DRIFT",
                                rule_name="Ledger Consistency Check",
                                severity=FindingSeverity.HOLD,
                                passed=False,
                                message=(
                                    f"Previously committed ledger amount ({existing.amount}) on "
                                    f"{po.po_number} differs from re-extracted total ({commit_amount})."
                                ),
                                evidence_json=ledger_payload,
                                suggested_action=(
                                    "Hold for manual reconciliation; do not silently overwrite ledger commitments."
                                ),
                            ),
                        )
                    return True, ledger_payload, None

                po = tx.execute(
                    select(PurchaseOrder).where(PurchaseOrder.id == po_id)
                ).scalar_one()

                if po.status == POStatus.CANCELLED:
                    return (
                        False,
                        {"ledger_status": "ABORTED_PO_CANCELLED", "po_number": po.po_number},
                        RuleFinding(
                            rule_code="PO_STATUS",
                            rule_name="Purchase Order Status Check",
                            severity=FindingSeverity.REJECT,
                            passed=False,
                            message=(
                                f"PO '{po.po_number}' is CANCELLED and cannot accept commitments."
                            ),
                            evidence_json={"po_number": po.po_number, "status": po.status.value},
                            suggested_action="Reject invoice or assign an active PO.",
                        ),
                    )

                available = (po.total_amount - po.invoiced_amount).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

                if not allow_over_balance:
                    fresh_finding = rules_engine.evaluate_po_balance(
                        po=po,
                        invoice_total=commit_amount,
                        effective_invoiced=po.invoiced_amount,
                        available_balance=available,
                    )
                    if not fresh_finding.passed or po.status not in (
                        POStatus.OPEN,
                        POStatus.PARTIALLY_INVOICED,
                    ):
                        return (
                            False,
                            {"ledger_status": "ABORTED_INSUFFICIENT_BALANCE"},
                            fresh_finding,
                        )

                new_invoiced = (po.invoiced_amount + commit_amount).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                new_status = (
                    POStatus.CLOSED if new_invoiced >= po.total_amount else POStatus.PARTIALLY_INVOICED
                )

                allowed_statuses = (
                    (POStatus.OPEN, POStatus.PARTIALLY_INVOICED, POStatus.CLOSED)
                    if allow_over_balance
                    else (POStatus.OPEN, POStatus.PARTIALLY_INVOICED)
                )
                result = tx.execute(
                    update(PurchaseOrder)
                    .where(
                        PurchaseOrder.id == po.id,
                        PurchaseOrder.version == po.version,
                        PurchaseOrder.status.in_(allowed_statuses),
                    )
                    .values(
                        invoiced_amount=new_invoiced,
                        status=new_status,
                        version=po.version + 1,
                        updated_at=utc_now(),
                    )
                )
                if result.rowcount == 0:
                    tx.rollback()
                    time.sleep(0.02 * (attempt + 1))
                    continue

                tx.add(
                    InvoiceLedger(
                        po_id=po.id,
                        invoice_id=invoice_id,
                        run_id=run_id,
                        amount=commit_amount,
                        entry_type=LedgerEntryType.COMMIT,
                    )
                )
                tx.commit()

                return (
                    True,
                    {
                        "ledger_status": "COMMITTED",
                        "po_number": po.po_number,
                        "committed_amount": float(commit_amount),
                        "po_invoiced_amount": float(new_invoiced),
                        "po_remaining_balance": float(po.total_amount - new_invoiced),
                        "po_status": new_status.value,
                    },
                    None,
                )

            except IntegrityError:
                tx.rollback()
                with session_factory() as check_db:
                    po = check_db.execute(
                        select(PurchaseOrder).where(PurchaseOrder.id == po_id)
                    ).scalar_one()
                    return (
                        True,
                        {
                            "ledger_status": "ALREADY_COMMITTED_CONCURRENT",
                            "po_number": po.po_number,
                            "po_invoiced_amount": float(po.invoiced_amount),
                            "po_remaining_balance": float(po.total_amount - po.invoiced_amount),
                        },
                        None,
                    )
            except OperationalError as exc:
                tx.rollback()
                if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                    time.sleep(0.05 * (attempt + 1))
                    continue
                raise

    raise RuntimeError(
        f"Failed to acquire optimistic lock on PO #{po_id} after {max_retries} attempts."
    )


def execute_processing_run(
    run_id: int,
    session_factory: sessionmaker = SessionLocal,
    extractor_factory: Optional[Callable[[bool], GeminiInvoiceExtractor]] = None,
    rules_engine: Optional[InvoiceRulesEngine] = None,
) -> None:
    engine_rules = rules_engine or InvoiceRulesEngine()

    with session_factory() as db:
        run = db.execute(select(ProcessingRun).where(ProcessingRun.id == run_id)).scalar_one()
        invoice = db.execute(select(Invoice).where(Invoice.id == run.invoice_id)).scalar_one()
        has_prior_commit = (
            db.execute(
                select(InvoiceLedger.id).where(
                    InvoiceLedger.invoice_id == invoice.id,
                    InvoiceLedger.entry_type == LedgerEntryType.COMMIT,
                )
            ).scalar_one_or_none()
            is not None
        )

        run.status = RunStatus.RUNNING
        db.commit()
        current_stage = ProcessingStage.INGEST
        lock_held = False

        try:
            # --- Stage 1: INGEST ---
            _set_stage_state(db, run, ProcessingStage.INGEST, StageStatus.RUNNING)
            pdf_path = Path(invoice.stored_filepath)
            if not pdf_path.exists() or not pdf_path.is_file():
                raise ExtractionError("FILE_NOT_FOUND", f"PDF file missing at {pdf_path}")

            pdf_bytes = pdf_path.read_bytes()
            pdf_info = inspect_pdf_bytes(pdf_bytes, strict_structure=True)
            embedded_text = str(pdf_info.get("embedded_text") or "")
            likely_scanned = bool(pdf_info.get("likely_scanned"))

            computed_hash = hashlib.sha256(pdf_bytes).hexdigest()
            invoice.file_hash = computed_hash
            invoice.file_size_bytes = len(pdf_bytes)
            db.commit()

            _set_stage_state(
                db,
                run,
                ProcessingStage.INGEST,
                StageStatus.COMPLETED,
                output_json={
                    "filename": invoice.original_filename,
                    "file_size_bytes": len(pdf_bytes),
                    "sha256": computed_hash,
                    "page_count": pdf_info.get("page_count"),
                    "likely_scanned": likely_scanned,
                    "test_mode": run.test_mode,
                },
            )

            # --- Stage 2: EXTRACT ---
            current_stage = ProcessingStage.EXTRACT
            _set_stage_state(db, run, ProcessingStage.EXTRACT, StageStatus.RUNNING)

            cache_key = f"{computed_hash}:{_PROMPT_HASH}"
            use_cache = (
                settings.extraction_cache_enabled
                and not run.test_mode
                and extractor_factory is None
            )
            cached = db.get(ExtractionCache, cache_key) if use_cache else None

            if cached is not None:
                extraction = InvoiceExtractionResult.model_validate(cached.payload)
                model_used = cached.model
            else:
                extractor = (
                    extractor_factory(run.test_mode)
                    if extractor_factory
                    else GeminiInvoiceExtractor(test_mode=run.test_mode)
                )
                extract_params = inspect.signature(extractor.extract_from_pdf).parameters
                if "pdf_info" in extract_params:
                    extraction = extractor.extract_from_pdf(pdf_path, pdf_info=pdf_info)
                else:
                    extraction = extractor.extract_from_pdf(pdf_path)
                model_used = getattr(extractor, "last_model_used", None) or settings.gemini_model
                if use_cache:
                    db.merge(
                        ExtractionCache(
                            cache_key=cache_key, model=model_used, payload=extraction.model_dump()
                        )
                    )

            invoice.extracted_json = extraction.model_dump()
            invoice.extracted_invoice_number = extraction.invoice_number.value
            invoice.extracted_vendor_name = extraction.vendor_name.value
            invoice.extracted_vendor_tax_id = extraction.vendor_tax_id.value
            invoice.extracted_po_number = extraction.purchase_order_number.value
            invoice.currency = (
                extraction.currency.value.strip().upper()
                if extraction.currency.value
                else None
            )
            db.commit()

            _set_stage_state(
                db,
                run,
                ProcessingStage.EXTRACT,
                StageStatus.COMPLETED,
                output_json={
                    "provider": "offline_fixture" if run.test_mode else "google-gemini",
                    "model": model_used,
                    "cache_hit": cached is not None,
                    "extracted": extraction.model_dump(),
                },
            )

            # --- Stage 3: VALIDATE ---
            current_stage = ProcessingStage.VALIDATE
            _set_stage_state(db, run, ProcessingStage.VALIDATE, StageStatus.RUNNING)
            _DECISION_LOCK.acquire()
            lock_held = True

            val_out = engine_rules.run_validate_stage(
                db=db,
                invoice_id=invoice.id,
                file_hash=computed_hash,
                extraction=extraction,
                embedded_pdf_text=embedded_text,
                likely_scanned=likely_scanned,
            )

            invoice.normalized_invoice_number = val_out.normalized_invoice_number
            invoice.normalized_vendor_name = val_out.normalized_vendor_name
            invoice.invoice_date = val_out.invoice_date
            invoice.vendor_id = val_out.matched_vendor.id if val_out.matched_vendor else None
            invoice.subtotal = val_out.subtotal
            invoice.tax_amount = val_out.tax_amount
            invoice.tax_rate = (
                val_out.tax_rate
                if val_out.tax_rate is not None and abs(val_out.tax_rate) < Decimal("100")
                else None
            )
            invoice.total_amount = val_out.total_amount
            db.commit()

            _persist_findings(db, run.id, invoice.id, val_out.findings)
            _set_stage_state(
                db,
                run,
                ProcessingStage.VALIDATE,
                StageStatus.COMPLETED,
                output_json={
                    "vendor_matched": val_out.matched_vendor.name if val_out.matched_vendor else None,
                    "normalized_vendor": val_out.normalized_vendor_name,
                    "normalized_invoice_number": val_out.normalized_invoice_number,
                    "likely_scanned": likely_scanned,
                    "missing_fields": val_out.missing_fields,
                    "findings_count": len(val_out.findings),
                    "failed_count": sum(1 for f in val_out.findings if not f.passed),
                },
            )

            # --- Stage 4: MATCH ---
            current_stage = ProcessingStage.MATCH
            _set_stage_state(db, run, ProcessingStage.MATCH, StageStatus.RUNNING)

            match_out = engine_rules.run_match_stage(
                db=db,
                invoice_id=invoice.id,
                extraction=extraction,
                matched_vendor=val_out.matched_vendor,
                total_amount=val_out.total_amount,
                currency=invoice.currency,
            )

            invoice.po_id = match_out.matched_po.id if match_out.matched_po else None
            db.commit()

            _persist_findings(db, run.id, invoice.id, match_out.findings)
            _set_stage_state(
                db,
                run,
                ProcessingStage.MATCH,
                StageStatus.COMPLETED,
                output_json={
                    "match_type": match_out.match_type,
                    "matched_po_number": match_out.matched_po.po_number if match_out.matched_po else None,
                    "available_balance": (
                        float(match_out.available_balance)
                        if match_out.available_balance is not None
                        else None
                    ),
                    "existing_commit": float(match_out.existing_commit),
                    "candidates": match_out.candidates,
                    "findings_count": len(match_out.findings),
                },
            )

            # --- Stage 5: DECIDE ---
            current_stage = ProcessingStage.DECIDE
            _set_stage_state(db, run, ProcessingStage.DECIDE, StageStatus.RUNNING)

            all_findings = list(val_out.findings) + list(match_out.findings)
            decision_result = engine_rules.decide(all_findings)
            ledger_info: dict = {"ledger_status": "NOT_APPLICABLE"}

            if (
                decision_result.decision == DecisionType.APPROVE
                and match_out.matched_po is not None
                and val_out.total_amount is not None
            ):
                committed, ledger_info, ledger_finding = commit_po_balance_transactionally(
                    session_factory=session_factory,
                    rules_engine=engine_rules,
                    po_id=match_out.matched_po.id,
                    invoice_id=invoice.id,
                    run_id=run.id,
                    commit_amount=val_out.total_amount,
                )
                if not committed and ledger_finding is not None:
                    all_findings.append(ledger_finding)
                    _persist_findings(db, run.id, invoice.id, [ledger_finding])
                    decision_result = engine_rules.decide(all_findings)

            # Persist live state on invoice and frozen snapshot on this run.
            invoice.decision = decision_result.decision
            invoice.decision_reason = decision_result.reason
            invoice.decision_evidence = {**decision_result.evidence, "ledger": ledger_info}
            invoice.suggested_next_action = decision_result.suggested_next_action

            run.decision = decision_result.decision
            run.decision_reason = decision_result.reason
            run.suggested_next_action = decision_result.suggested_next_action
            db.commit()

            _set_stage_state(
                db,
                run,
                ProcessingStage.DECIDE,
                StageStatus.COMPLETED,
                output_json={
                    "decision": decision_result.decision.value,
                    "reason": decision_result.reason,
                    "failed_checks": decision_result.failed_checks,
                    "suggested_next_action": decision_result.suggested_next_action,
                    "ledger": ledger_info,
                },
            )

            _DECISION_LOCK.release()
            lock_held = False

            # --- Stage 6: NOTIFY ---
            current_stage = ProcessingStage.NOTIFY
            _set_stage_state(db, run, ProcessingStage.NOTIFY, StageStatus.RUNNING)

            draft = generate_notification_draft(
                invoice=invoice,
                vendor=val_out.matched_vendor,
                failed_checks=decision_result.failed_checks,
                missing_fields=val_out.missing_fields,
            )
            invoice.notification_draft = draft
            run.status = RunStatus.COMPLETED
            run.completed_at = utc_now()
            db.commit()

            _set_stage_state(
                db, run, ProcessingStage.NOTIFY, StageStatus.COMPLETED, output_json=draft
            )

        except ExtractionError as exc:
            db.rollback()
            msg = f"[{exc.code}] {exc.message}"
            next_action = (
                "Retry processing once the service recovers or enable TEST_MODE=true."
                if exc.retryable
                else "Check API configuration or upload a valid unlocked PDF document."
            )
            _set_stage_state(db, run, current_stage, StageStatus.FAILED, error_message=msg)
            run.status = RunStatus.FAILED
            run.decision = DecisionType.ERROR
            run.decision_reason = msg
            run.suggested_next_action = next_action
            run.error_message = msg
            run.completed_at = utc_now()
            if not has_prior_commit:
                invoice.decision = DecisionType.ERROR
                invoice.decision_reason = msg
                invoice.suggested_next_action = next_action
            db.commit()
        except Exception as exc:
            db.rollback()
            msg = f"[PIPELINE_ERROR] {type(exc).__name__}: {exc}"
            next_action = "Inspect backend logs and re-run after resolving the error."
            _set_stage_state(db, run, current_stage, StageStatus.FAILED, error_message=msg)
            run.status = RunStatus.FAILED
            run.decision = DecisionType.ERROR
            run.decision_reason = msg
            run.suggested_next_action = next_action
            run.error_message = msg
            run.completed_at = utc_now()
            if not has_prior_commit:
                invoice.decision = DecisionType.ERROR
                invoice.decision_reason = msg
                invoice.suggested_next_action = next_action
            db.commit()
        finally:
            if lock_held:
                _DECISION_LOCK.release()
