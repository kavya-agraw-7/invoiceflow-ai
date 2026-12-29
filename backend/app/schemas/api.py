from datetime import date, datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict


class SelectSampleRequest(BaseModel):
    filename: str


class VendorSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    tax_id: Optional[str]
    email: Optional[str]
    status: str
    payment_terms_days: int
    is_synthetic: bool


class PurchaseOrderOut(BaseModel):
    id: int
    po_number: str
    vendor_id: int
    vendor_name: str
    description: str
    currency: str
    total_amount: float
    invoiced_amount: float
    remaining_balance: float
    status: str
    is_synthetic: bool
    updated_at: datetime


class LedgerEntryOut(BaseModel):
    id: int
    po_id: int
    invoice_id: int
    invoice_number: Optional[str]
    run_id: int
    amount: float
    entry_type: str
    created_at: datetime


class FindingOut(BaseModel):
    id: int
    run_id: int
    invoice_id: int
    rule_code: str
    rule_name: str
    severity: str
    passed: bool
    message: str
    evidence_json: Optional[Dict[str, Any]]
    suggested_action: Optional[str]
    created_at: datetime


class ProcessingEventOut(BaseModel):
    id: int
    run_id: int
    stage: str
    status: str
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    output_json: Optional[Dict[str, Any]]
    error_message: Optional[str]


class ProcessingRunOut(BaseModel):
    id: int
    invoice_id: int
    original_filename: str
    invoice_number: Optional[str]
    vendor_name: Optional[str]
    decision: str
    status: str
    current_stage: Optional[str]
    test_mode: bool
    started_at: datetime
    completed_at: Optional[datetime]
    error_message: Optional[str]


class InvoiceSummaryOut(BaseModel):
    id: int
    original_filename: str
    extracted_invoice_number: Optional[str]
    invoice_date: Optional[date]
    vendor_id: Optional[int]
    extracted_vendor_name: Optional[str]
    po_id: Optional[int]
    extracted_po_number: Optional[str]
    currency: Optional[str]
    total_amount: Optional[float]
    decision: str
    decision_reason: Optional[str]
    suggested_next_action: Optional[str]
    is_synthetic: bool
    latest_run_id: Optional[int]
    created_at: datetime
    updated_at: datetime