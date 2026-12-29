from typing import List, Literal, Optional

from pydantic import BaseModel, Field

ConfidenceLevel = Literal["HIGH", "MEDIUM", "LOW", "MISSING"]


class ExtractedStringField(BaseModel):
    value: Optional[str] = Field(
        default=None,
        description="Exact extracted text value, or null if absent or illegible.",
    )
    confidence: ConfidenceLevel = Field(
        description=(
            "HIGH if clearly legible, MEDIUM if partially ambiguous, "
            "LOW if uncertain, MISSING if absent from the invoice."
        )
    )
    evidence: Optional[str] = Field(
        default=None,
        description="Short verbatim snippet from the invoice supporting this value, or null if missing.",
    )
    needs_review: bool = Field(
        default=False,
        description="True when extraction is uncertain, low-confidence, or missing.",
    )


class ExtractedNumberField(BaseModel):
    value: Optional[float] = Field(
        default=None,
        description="Numeric value without currency symbols or commas, or null if absent.",
    )
    confidence: ConfidenceLevel = Field(
        description=(
            "HIGH if clearly legible, MEDIUM if partially ambiguous, "
            "LOW if uncertain, MISSING if absent from the invoice."
        )
    )
    evidence: Optional[str] = Field(
        default=None,
        description="Short verbatim snippet from the invoice supporting this number, or null if missing.",
    )
    needs_review: bool = Field(
        default=False,
        description="True when extraction is uncertain, low-confidence, or missing.",
    )


class LineItem(BaseModel):
    description: Optional[str] = Field(default=None, description="Line item description.")
    quantity: Optional[float] = Field(default=None, description="Quantity billed.")
    unit_price: Optional[float] = Field(default=None, description="Price per unit.")
    line_total: Optional[float] = Field(default=None, description="Total amount for this line.")


class InvoiceExtractionResult(BaseModel):
    """Structured invoice payload enforced via Gemini JSON Schema output."""

    invoice_number: ExtractedStringField
    invoice_date: ExtractedStringField = Field(
        description="Invoice issue date formatted as YYYY-MM-DD when unambiguous, else null."
    )
    vendor_name: ExtractedStringField
    vendor_tax_id: ExtractedStringField
    purchase_order_number: ExtractedStringField
    currency: ExtractedStringField = Field(
        description="3-letter ISO currency code (e.g., USD, EUR, INR), or null if not stated."
    )
    line_items: List[LineItem] = Field(default_factory=list)
    subtotal: ExtractedNumberField
    tax_amount: ExtractedNumberField
    tax_rate: ExtractedNumberField = Field(
        description="Tax rate as a percentage number (e.g., 8.0 for 8%), or null if not shown."
    )
    total_amount: ExtractedNumberField
    extraction_notes: List[str] = Field(
        default_factory=list,
        description="Notes about scan quality, missing fields, or extraction ambiguities.",
    )