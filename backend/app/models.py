from datetime import date, datetime, timezone
from decimal import Decimal
import enum
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class VendorStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    SUSPENDED = "SUSPENDED"


class POStatus(str, enum.Enum):
    OPEN = "OPEN"
    PARTIALLY_INVOICED = "PARTIALLY_INVOICED"
    CLOSED = "CLOSED"
    CANCELLED = "CANCELLED"


class DecisionType(str, enum.Enum):
    PENDING = "PENDING"
    APPROVE = "APPROVE"
    HOLD = "HOLD"
    REJECT = "REJECT"
    ERROR = "ERROR"


class RunStatus(str, enum.Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ProcessingStage(str, enum.Enum):
    INGEST = "INGEST"
    EXTRACT = "EXTRACT"
    VALIDATE = "VALIDATE"
    MATCH = "MATCH"
    DECIDE = "DECIDE"
    NOTIFY = "NOTIFY"


class StageStatus(str, enum.Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class FindingSeverity(str, enum.Enum):
    INFO = "INFO"
    WARN = "WARN"
    HOLD = "HOLD"
    REJECT = "REJECT"


class LedgerEntryType(str, enum.Enum):
    COMMIT = "COMMIT"
    REVERSAL = "REVERSAL"


class Vendor(Base):
    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    tax_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    aliases: Mapped[Optional[List[str]]] = mapped_column(JSON, nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[VendorStatus] = mapped_column(
        SAEnum(VendorStatus), nullable=False, default=VendorStatus.ACTIVE
    )
    payment_terms_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    purchase_orders: Mapped[List["PurchaseOrder"]] = relationship(back_populates="vendor")
    invoices: Mapped[List["Invoice"]] = relationship(back_populates="vendor")


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    po_number: Mapped[str] = mapped_column(String(100), nullable=False, unique=True, index=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), nullable=False, default="USD")
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    # Tax percentage agreed on the PO (None = not specified, check skipped)
    tax_rate: Mapped[Optional[Decimal]] = mapped_column(Numeric(6, 4), nullable=True)
    invoiced_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    status: Mapped[POStatus] = mapped_column(
        SAEnum(POStatus), nullable=False, default=POStatus.OPEN
    )
    # Optimistic concurrency version counter for safe balance updates
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    vendor: Mapped["Vendor"] = relationship(back_populates="purchase_orders")
    invoices: Mapped[List["Invoice"]] = relationship(back_populates="purchase_order")
    ledger_entries: Mapped[List["InvoiceLedger"]] = relationship(back_populates="purchase_order")

    @property
    def remaining_balance(self) -> Decimal:
        return (self.total_amount or Decimal("0.00")) - (self.invoiced_amount or Decimal("0.00"))


class Invoice(Base):
    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_filepath: Mapped[str] = mapped_column(String(500), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)

    # Extracted & normalized core fields
    extracted_invoice_number: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    normalized_invoice_number: Mapped[Optional[str]] = mapped_column(
        String(120), nullable=True, index=True
    )
    invoice_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    vendor_id: Mapped[Optional[int]] = mapped_column(ForeignKey("vendors.id"), nullable=True, index=True)
    extracted_vendor_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    normalized_vendor_name: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, index=True
    )
    extracted_vendor_tax_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    po_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("purchase_orders.id"), nullable=True, index=True
    )
    extracted_po_number: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    currency: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    subtotal: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 2), nullable=True)
    tax_amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 2), nullable=True)
    tax_rate: Mapped[Optional[Decimal]] = mapped_column(Numeric(6, 4), nullable=True)
    total_amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 2), nullable=True)

    # Full structured extraction payload (with confidence + evidence per field)
    extracted_json: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)

    # Final deterministic decision
    decision: Mapped[DecisionType] = mapped_column(
        SAEnum(DecisionType), nullable=False, default=DecisionType.PENDING, index=True
    )
    decision_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    decision_evidence: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    suggested_next_action: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Draft notification (never auto-sent)
    notification_draft: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)

    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    vendor: Mapped[Optional["Vendor"]] = relationship(back_populates="invoices")
    purchase_order: Mapped[Optional["PurchaseOrder"]] = relationship(back_populates="invoices")
    processing_runs: Mapped[List["ProcessingRun"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan"
    )
    findings: Mapped[List["ValidationFinding"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan"
    )
    ledger_entries: Mapped[List["InvoiceLedger"]] = relationship(back_populates="invoice")

    __table_args__ = (
        Index("ix_invoices_norm_vendor_inv_num", "normalized_vendor_name", "normalized_invoice_number"),
    )


class ProcessingRun(Base):
    __tablename__ = "processing_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), nullable=False, index=True)
    status: Mapped[RunStatus] = mapped_column(
        SAEnum(RunStatus), nullable=False, default=RunStatus.PENDING, index=True
    )
    current_stage: Mapped[Optional[ProcessingStage]] = mapped_column(
        SAEnum(ProcessingStage), nullable=True
    )
    # Snapshot captured when this specific run finishes (immutable audit trail)
    decision: Mapped[DecisionType] = mapped_column(
        SAEnum(DecisionType), nullable=False, default=DecisionType.PENDING, index=True
    )
    decision_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    suggested_next_action: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    test_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    invoice: Mapped["Invoice"] = relationship(back_populates="processing_runs")
    events: Mapped[List["ProcessingEvent"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="ProcessingEvent.id"
    )
    findings: Mapped[List["ValidationFinding"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index(
            "uq_active_run_per_invoice",
            "invoice_id",
            unique=True,
            sqlite_where=text("status IN ('PENDING', 'RUNNING')"),
        ),
    )

class ProcessingEvent(Base):
    __tablename__ = "processing_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("processing_runs.id"), nullable=False, index=True)
    stage: Mapped[ProcessingStage] = mapped_column(SAEnum(ProcessingStage), nullable=False)
    status: Mapped[StageStatus] = mapped_column(
        SAEnum(StageStatus), nullable=False, default=StageStatus.PENDING
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    output_json: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    run: Mapped["ProcessingRun"] = relationship(back_populates="events")

    __table_args__ = (
        UniqueConstraint("run_id", "stage", name="uq_processing_event_run_stage"),
    )


class ValidationFinding(Base):
    __tablename__ = "validation_findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("processing_runs.id"), nullable=False, index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), nullable=False, index=True)
    rule_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    rule_name: Mapped[str] = mapped_column(String(150), nullable=False)
    severity: Mapped[FindingSeverity] = mapped_column(SAEnum(FindingSeverity), nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_json: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    suggested_action: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    run: Mapped["ProcessingRun"] = relationship(back_populates="findings")
    invoice: Mapped["Invoice"] = relationship(back_populates="findings")


class InvoiceLedger(Base):
    """
    Transactional ledger tracking cumulative invoiced amounts per Purchase Order.
    The unique constraint on (po_id, invoice_id, entry_type) guarantees that
    re-processing an invoice cannot double-count against a PO balance.
    """

    __tablename__ = "invoice_ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), nullable=False, index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), nullable=False, index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("processing_runs.id"), nullable=False, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    entry_type: Mapped[LedgerEntryType] = mapped_column(
        SAEnum(LedgerEntryType), nullable=False, default=LedgerEntryType.COMMIT
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    purchase_order: Mapped["PurchaseOrder"] = relationship(back_populates="ledger_entries")
    invoice: Mapped["Invoice"] = relationship(back_populates="ledger_entries")

    __table_args__ = (
        UniqueConstraint("po_id", "invoice_id", "entry_type", name="uq_ledger_po_invoice_entry"),
    )

class ExtractionCache(Base):
    """Live extraction results keyed by file + prompt hash, so repeat runs skip the LLM call."""

    __tablename__ = "extraction_cache"

    cache_key: Mapped[str] = mapped_column(String(140), primary_key=True)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    payload: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ReviewAction(Base):
    """Immutable log of human-in-the-loop review decisions on HELD invoices."""

    __tablename__ = "review_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), nullable=False, index=True)
    reviewer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    action: Mapped[DecisionType] = mapped_column(SAEnum(DecisionType), nullable=False)
    previous_decision: Mapped[DecisionType] = mapped_column(SAEnum(DecisionType), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    ledger_status: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)    