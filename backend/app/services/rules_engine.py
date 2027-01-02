from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from difflib import SequenceMatcher
import re
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    DecisionType,
    FindingSeverity,
    POStatus,
    PurchaseOrder,
    Vendor,
    VendorStatus,
)
from app.schemas.extraction import InvoiceExtractionResult
from app.services.duplicate_detection import check_duplicates
from app.services.po_matching import get_existing_commit_amount, match_purchase_order
from app.utils.normalization import (
    normalize_invoice_number,
    normalize_tax_id,
    normalize_vendor_name,
)


_VALID_CURRENCIES = {
    "USD", "EUR", "GBP", "INR", "CAD", "AUD", "JPY", "CHF", "SGD",
    "NZD", "HKD", "CNY", "AED", "SAR", "ZAR", "BRL", "MXN", "SEK", "NOK", "DKK",
}
_FUZZY_VENDOR_HOLD_THRESHOLD = 0.85
_SUSPICIOUS_TEXT_PATTERNS = [
    (r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions", "prompt_override_phrase"),
    (r"auto[- ]?approve|approve\s+immediately\s+without\s+(?:review|check)", "forced_approval_phrase"),
    (r"system\s*prompt|override\s+rules?", "rules_override_phrase"),
    (r"(?:updated|new|changed)\s+bank\s+(?:account|details|routing)", "payment_diversion_notice"),
]


def to_decimal(value: Optional[float | int | str | Decimal]) -> Optional[Decimal]:
    if value is None:
        return None
    try:
        dec = Decimal(str(value))
        if not dec.is_finite():
            return None
        return dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None


def parse_iso_date(raw: Optional[str]) -> Optional[date]:
    if not raw or not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


@dataclass
class RuleFinding:
    rule_code: str
    rule_name: str
    severity: FindingSeverity
    passed: bool
    message: str
    evidence_json: Dict[str, Any] = field(default_factory=dict)
    suggested_action: Optional[str] = None


@dataclass
class ValidationStageOutput:
    findings: List[RuleFinding]
    matched_vendor: Optional[Vendor]
    normalized_vendor_name: Optional[str]
    normalized_invoice_number: Optional[str]
    invoice_date: Optional[date]
    subtotal: Optional[Decimal]
    tax_amount: Optional[Decimal]
    tax_rate: Optional[Decimal]
    total_amount: Optional[Decimal]
    missing_fields: List[str]


@dataclass
class MatchStageOutput:
    findings: List[RuleFinding]
    matched_po: Optional[PurchaseOrder]
    match_type: str
    available_balance: Optional[Decimal]
    existing_commit: Decimal
    candidates: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class DecisionResult:
    decision: DecisionType
    reason: str
    evidence: Dict[str, Any]
    failed_checks: List[str]
    suggested_next_action: str


class InvoiceRulesEngine:
    def __init__(
        self,
        approve_tolerance_pct: Optional[Decimal] = None,
        hold_tolerance_pct: Optional[Decimal] = None,
        tax_rounding_tolerance: Optional[Decimal] = None,
    ):
        self.approve_pct = (
            settings.tolerance_approve_pct
            if approve_tolerance_pct is None
            else approve_tolerance_pct
        )
        self.hold_pct = (
            settings.tolerance_hold_pct
            if hold_tolerance_pct is None
            else hold_tolerance_pct
        )
        self.tax_rounding = (
            settings.tax_rounding_tolerance
            if tax_rounding_tolerance is None
            else tax_rounding_tolerance
        )

    def run_validate_stage(
        self,
        db: Session,
        invoice_id: int,
        file_hash: str,
        extraction: InvoiceExtractionResult,
        embedded_pdf_text: str = "",
        today: Optional[date] = None,
        likely_scanned: bool = False,
    ) -> ValidationStageOutput:
        findings: List[RuleFinding] = []
        ref_today = today or date.today()

        inv_num = extraction.invoice_number.value
        norm_inv_num = normalize_invoice_number(inv_num)
        inv_date = parse_iso_date(extraction.invoice_date.value)
        vendor_name = extraction.vendor_name.value
        norm_vendor = normalize_vendor_name(vendor_name)
        vendor_tax_id = extraction.vendor_tax_id.value
        currency = extraction.currency.value.strip().upper() if extraction.currency.value else None

        subtotal = to_decimal(extraction.subtotal.value)
        tax_amount = to_decimal(extraction.tax_amount.value)
        tax_rate = to_decimal(extraction.tax_rate.value)
        total_amount = to_decimal(extraction.total_amount.value)

        # Rule 1: Required fields
        missing_fields: List[str] = []
        if not inv_num or not inv_num.strip():
            missing_fields.append("invoice_number")
        if inv_date is None:
            missing_fields.append("invoice_date")
        if not vendor_name or not vendor_name.strip():
            missing_fields.append("vendor_name")
        if not currency:
            missing_fields.append("currency")
        if total_amount is None:
            missing_fields.append("total_amount")

        if missing_fields:
            findings.append(
                RuleFinding(
                    rule_code="REQ_FIELDS",
                    rule_name="Required Fields Present",
                    severity=FindingSeverity.HOLD,
                    passed=False,
                    message=f"Missing or unparseable required field(s): {', '.join(missing_fields)}.",
                    evidence_json={"missing_fields": missing_fields},
                    suggested_action="Request a corrected invoice containing the missing required fields.",
                )
            )
        else:
            findings.append(
                RuleFinding(
                    rule_code="REQ_FIELDS",
                    rule_name="Required Fields Present",
                    severity=FindingSeverity.INFO,
                    passed=True,
                    message="All required invoice fields are present.",
                    evidence_json={
                        "invoice_number": inv_num,
                        "invoice_date": inv_date.isoformat(),
                        "vendor_name": vendor_name,
                        "currency": currency,
                        "total_amount": float(total_amount),
                    },
                )
            )

        # Currency ISO-4217 validation
        if currency and currency not in _VALID_CURRENCIES:
            findings.append(
                RuleFinding(
                    rule_code="CURRENCY_CODE",
                    rule_name="ISO Currency Code Check",
                    severity=FindingSeverity.HOLD,
                    passed=False,
                    message=f"Extracted currency '{currency}' is not a recognized ISO-4217 currency code.",
                    evidence_json={"currency": currency},
                    suggested_action="Confirm the billing currency against the original PDF.",
                )
            )

        # Date sanity: future-dated or stale invoices
        if inv_date is not None:
            if inv_date > ref_today + timedelta(days=settings.max_future_invoice_days):
                findings.append(
                    RuleFinding(
                        rule_code="DATE_ANOMALY",
                        rule_name="Invoice Date Sanity Check",
                        severity=FindingSeverity.HOLD,
                        passed=False,
                        message=(
                            f"Invoice date ({inv_date.isoformat()}) is more than "
                            f"{settings.max_future_invoice_days} days in the future."
                        ),
                        evidence_json={
                            "invoice_date": inv_date.isoformat(),
                            "checked_on": ref_today.isoformat(),
                        },
                        suggested_action="Confirm whether the invoice date is a typo or pre-billing.",
                    )
                )
            elif inv_date < ref_today - timedelta(days=settings.max_invoice_age_days):
                findings.append(
                    RuleFinding(
                        rule_code="DATE_ANOMALY",
                        rule_name="Invoice Date Sanity Check",
                        severity=FindingSeverity.HOLD,
                        passed=False,
                        message=(
                            f"Invoice date ({inv_date.isoformat()}) is older than "
                            f"{settings.max_invoice_age_days} days."
                        ),
                        evidence_json={
                            "invoice_date": inv_date.isoformat(),
                            "checked_on": ref_today.isoformat(),
                        },
                        suggested_action=(
                            "Verify fiscal period cutoff and ensure this invoice was not "
                            "previously paid outside the system."
                        ),
                    )
                )

        # Security check: prompt-injection / payment-diversion text inside PDF
        if embedded_pdf_text:
            hits = [
                label
                for pattern, label in _SUSPICIOUS_TEXT_PATTERNS
                if re.search(pattern, embedded_pdf_text, re.IGNORECASE)
            ]
            if hits:
                findings.append(
                    RuleFinding(
                        rule_code="SECURITY_SIGNAL",
                        rule_name="Suspicious Document Content Check",
                        severity=FindingSeverity.HOLD,
                        passed=False,
                        message=(
                            "Document contains suspicious instruction or payment-change "
                            f"phrase(s): {', '.join(hits)}."
                        ),
                        evidence_json={"matched_signals": hits},
                        suggested_action=(
                            "Verify directly with the vendor via a known phone contact "
                            "before releasing payment."
                        ),
                    )
                )

        # Low-confidence / scan uncertainty check (now includes vendor_tax_id and scan nulls)
        low_conf_fields: List[str] = []
        for field_name in (
            "invoice_number",
            "invoice_date",
            "vendor_name",
            "vendor_tax_id",
            "purchase_order_number",
            "currency",
            "subtotal",
            "tax_amount",
            "total_amount",
        ):
            fld = getattr(extraction, field_name)
            if fld.value is not None and (fld.confidence == "LOW" or fld.needs_review):
                low_conf_fields.append(f"{field_name} ({fld.confidence})")
            elif likely_scanned and fld.value is None and fld.needs_review:
                low_conf_fields.append(f"{field_name} ({fld.confidence}, scan review)")

        if low_conf_fields:
            findings.append(
                RuleFinding(
                    rule_code="EXTRACTION_CONFIDENCE",
                    rule_name="Extraction Confidence Check",
                    severity=FindingSeverity.HOLD,
                    passed=False,
                    message=(
                        "Field(s) flagged for review due to low confidence or scan uncertainty: "
                        f"{', '.join(low_conf_fields)}."
                    ),
                    evidence_json={
                        "flagged_fields": low_conf_fields,
                        "likely_scanned": likely_scanned,
                    },
                    suggested_action="Visually compare extracted values against the PDF before approval.",
                )
            )

        # Positive total / non-negative component check
        negative_fields: List[str] = []
        if subtotal is not None and subtotal < Decimal("0.00"):
            negative_fields.append(f"subtotal ({subtotal})")
        if tax_amount is not None and tax_amount < Decimal("0.00"):
            negative_fields.append(f"tax_amount ({tax_amount})")
        if tax_rate is not None and tax_rate < Decimal("0.00"):
            negative_fields.append(f"tax_rate ({tax_rate})")

        if total_amount is not None and total_amount <= Decimal("0.00"):
            is_credit = total_amount < Decimal("0.00")
            findings.append(
                RuleFinding(
                    rule_code="INVALID_AMOUNT",
                    rule_name="Positive Total Amount",
                    severity=FindingSeverity.REJECT,
                    passed=False,
                    message=(
                        f"Invoice total ({total_amount}) is negative (possible credit memo)."
                        if is_credit
                        else "Invoice total must be greater than zero."
                    ),
                    evidence_json={
                        "total_amount": float(total_amount),
                        "possible_credit_memo": is_credit,
                    },
                    suggested_action=(
                        "Route to credit-memo workflow instead of standard AP invoice payment."
                        if is_credit
                        else "Reject zero-amount invoice or request clarification from vendor."
                    ),
                )
            )
        elif negative_fields:
            findings.append(
                RuleFinding(
                    rule_code="INVALID_AMOUNT",
                    rule_name="Non-Negative Monetary Amounts",
                    severity=FindingSeverity.REJECT,
                    passed=False,
                    message=(
                        "Negative invoice component(s) not permitted on standard invoices: "
                        f"{', '.join(negative_fields)}."
                    ),
                    evidence_json={"negative_fields": negative_fields},
                    suggested_action="Reject or route to credit-memo / adjustment review workflow.",
                )
            )

        # Rule 2: Approved vendor verification + Tax ID spoofing + OCR typo fallback
        matched_vendor = self._check_vendor(
            db,
            vendor_name,
            norm_vendor,
            vendor_tax_id,
            findings,
            likely_scanned=likely_scanned,
        )

        # Rule 3: Duplicate / resubmission / near-duplicate / suspicious detection
        dup = check_duplicates(
            db=db,
            current_invoice_id=invoice_id,
            file_hash=file_hash,
            raw_invoice_number=inv_num,
            normalized_invoice_number=norm_inv_num,
            normalized_vendor_name=norm_vendor,
            vendor_id=matched_vendor.id if matched_vendor else None,
            invoice_date=inv_date,
            total_amount=total_amount,
            currency=currency,
        )
        findings.append(
            RuleFinding(
                rule_code=dup.rule_code,
                rule_name="Duplicate Invoice Detection",
                severity=dup.severity,
                passed=dup.passed,
                message=dup.message,
                evidence_json={"matches": dup.matches},
                suggested_action=dup.suggested_action,
            )
        )

        # Rule 7: Line items, totals, and tax calculation
        findings.extend(
            self._validate_totals_and_tax(extraction, subtotal, tax_amount, tax_rate, total_amount)
        )

        return ValidationStageOutput(
            findings=findings,
            matched_vendor=matched_vendor,
            normalized_vendor_name=norm_vendor,
            normalized_invoice_number=norm_inv_num,
            invoice_date=inv_date,
            subtotal=subtotal,
            tax_amount=tax_amount,
            tax_rate=tax_rate,
            total_amount=total_amount,
            missing_fields=missing_fields,
        )

    def _check_vendor(
        self,
        db: Session,
        vendor_name: Optional[str],
        norm_vendor: Optional[str],
        vendor_tax_id: Optional[str],
        findings: List[RuleFinding],
        likely_scanned: bool = False,
    ) -> Optional[Vendor]:
        if not norm_vendor:
            findings.append(
                RuleFinding(
                    rule_code="VENDOR_APPROVED",
                    rule_name="Approved Vendor Verification",
                    severity=FindingSeverity.HOLD,
                    passed=False,
                    message="Vendor check deferred because vendor name is missing.",
                    evidence_json={"extracted_vendor_name": vendor_name},
                    suggested_action="Confirm vendor identity from invoice header.",
                )
            )
            return None

        matched_by_tax_id_only = False
        matched = db.execute(
            select(Vendor).where(Vendor.normalized_name == norm_vendor)
        ).scalar_one_or_none()

        matched_alias: Optional[str] = None
        if matched is None:
            for candidate in db.execute(select(Vendor)).scalars().all():
                for alias in candidate.aliases or []:
                    if normalize_vendor_name(alias) == norm_vendor:
                        matched, matched_alias = candidate, alias
                        break
                if matched is not None:
                    break

        norm_extracted_tax = normalize_tax_id(vendor_tax_id)
        if matched is None and norm_extracted_tax:
            all_vendors = db.execute(select(Vendor)).scalars().all()
            matched = next(
                (v for v in all_vendors if normalize_tax_id(v.tax_id) == norm_extracted_tax),
                None,
            )
            if matched is not None:
                matched_by_tax_id_only = True

        if matched is None:
            all_vendors = db.execute(select(Vendor)).scalars().all()
            best_vendor: Optional[Vendor] = None
            best_ratio = 0.0
            for v in all_vendors:
                ratio = SequenceMatcher(None, norm_vendor, v.normalized_name).ratio()
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_vendor = v

            if best_vendor is not None and best_ratio >= _FUZZY_VENDOR_HOLD_THRESHOLD:
                findings.append(
                    RuleFinding(
                        rule_code="VENDOR_FUZZY_MATCH",
                        rule_name="Approved Vendor Verification",
                        severity=FindingSeverity.HOLD,
                        passed=False,
                        message=(
                            f"Vendor '{vendor_name}' closely resembles approved vendor "
                            f"'{best_vendor.name}' ({best_ratio:.0%} similarity). "
                            "Held to rule out an OCR typo."
                        ),
                        evidence_json={
                            "extracted_vendor_name": vendor_name,
                            "closest_vendor": best_vendor.name,
                            "similarity": round(best_ratio, 3),
                        },
                        suggested_action="Verify vendor spelling and Tax ID against vendor master record.",
                    )
                )
                return None

            findings.append(
                RuleFinding(
                    rule_code="VENDOR_APPROVED",
                    rule_name="Approved Vendor Verification",
                    severity=FindingSeverity.REJECT,
                    passed=False,
                    message=f"Vendor '{vendor_name}' is not in the approved vendor master database.",
                    evidence_json={
                        "extracted_vendor_name": vendor_name,
                        "normalized_vendor_name": norm_vendor,
                        "extracted_tax_id": vendor_tax_id,
                    },
                    suggested_action="Reject payment until vendor completes onboarding and approval.",
                )
            )
            return None

        if matched.status != VendorStatus.ACTIVE:
            findings.append(
                RuleFinding(
                    rule_code="VENDOR_APPROVED",
                    rule_name="Approved Vendor Verification",
                    severity=FindingSeverity.REJECT,
                    passed=False,
                    message=(
                        f"Vendor '{matched.name}' exists but status is "
                        f"'{matched.status.value}' (not ACTIVE)."
                    ),
                    evidence_json={
                        "vendor_id": matched.id,
                        "vendor_name": matched.name,
                        "vendor_status": matched.status.value,
                    },
                    suggested_action="Do not release payment while vendor account is inactive or suspended.",
                )
            )
            return matched

        master_tax = normalize_tax_id(matched.tax_id)
        if matched_by_tax_id_only:
            findings.append(
                RuleFinding(
                    rule_code="VENDOR_NAME_TAX_ID_CONFLICT",
                    rule_name="Vendor Name & Tax ID Consistency",
                    severity=FindingSeverity.HOLD,
                    passed=False,
                    message=(
                        f"Extracted vendor name '{vendor_name}' does not match master vendor "
                        f"'{matched.name}' registered to Tax ID '{matched.tax_id}'."
                    ),
                    evidence_json={
                        "extracted_vendor_name": vendor_name,
                        "master_vendor_name": matched.name,
                        "tax_id": matched.tax_id,
                    },
                    suggested_action="Verify whether this is a DBA/legal rename or possible Tax ID spoofing.",
                )
            )
        elif master_tax and norm_extracted_tax and master_tax != norm_extracted_tax:
            findings.append(
                RuleFinding(
                    rule_code="VENDOR_TAX_ID_MISMATCH",
                    rule_name="Vendor Tax ID Verification",
                    severity=FindingSeverity.REJECT,
                    passed=False,
                    message=(
                        f"Extracted Tax ID '{vendor_tax_id}' does not match master record "
                        f"'{matched.tax_id}' for '{matched.name}'."
                    ),
                    evidence_json={
                        "vendor_name": matched.name,
                        "master_tax_id": matched.tax_id,
                        "extracted_tax_id": vendor_tax_id,
                    },
                    suggested_action="Reject and investigate possible vendor impersonation or outdated tax filing.",
                )
            )
        else:
            findings.append(
                RuleFinding(
                    rule_code="VENDOR_APPROVED",
                    rule_name="Approved Vendor Verification",
                    severity=FindingSeverity.INFO,
                    passed=True,
                    message=f"Vendor '{matched.name}' verified as ACTIVE"
                    + (f" (matched on alias '{matched_alias}')." if matched_alias else "."),
                    evidence_json={
                        "vendor_id": matched.id,
                        "vendor_name": matched.name,
                        "tax_id": matched.tax_id,
                    },
                )
            )
            if master_tax and not norm_extracted_tax:
                if likely_scanned:
                    findings.append(
                        RuleFinding(
                            rule_code="VENDOR_TAX_ID_MISSING",
                            rule_name="Vendor Tax ID Verification",
                            severity=FindingSeverity.HOLD,
                            passed=False,
                            message=(
                                "Tax ID could not be read on this likely-scanned invoice; "
                                f"unable to cross-check master Tax ID ({matched.tax_id})."
                            ),
                            evidence_json={
                                "master_tax_id": matched.tax_id,
                                "likely_scanned": True,
                            },
                            suggested_action=(
                                "Verify vendor Tax ID manually against the scanned PDF before approving."
                            ),
                        )
                    )
                else:
                    findings.append(
                        RuleFinding(
                            rule_code="VENDOR_TAX_ID_MISSING",
                            rule_name="Vendor Tax ID Verification",
                            severity=FindingSeverity.WARN,
                            passed=True,
                            message=(
                                "Tax ID absent on invoice; unable to cross-check master "
                                f"Tax ID ({matched.tax_id})."
                            ),
                            evidence_json={"master_tax_id": matched.tax_id},
                        )
                    )

        return matched

    def _validate_totals_and_tax(
        self,
        extraction: InvoiceExtractionResult,
        subtotal: Optional[Decimal],
        tax_amount: Optional[Decimal],
        tax_rate: Optional[Decimal],
        total_amount: Optional[Decimal],
    ) -> List[RuleFinding]:
        results: List[RuleFinding] = []

        # 7a. Per-line qty * unit_price == line_total
        line_math_errors: List[Dict[str, Any]] = []
        for idx, item in enumerate(extraction.line_items, start=1):
            qty = to_decimal(item.quantity)
            unit = to_decimal(item.unit_price)
            line_total = to_decimal(item.line_total)
            if qty is not None and unit is not None and line_total is not None:
                expected = (qty * unit).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if abs(expected - line_total) > self.tax_rounding:
                    line_math_errors.append(
                        {
                            "line": idx,
                            "description": item.description,
                            "expected": float(expected),
                            "actual": float(line_total),
                        }
                    )

        if line_math_errors:
            results.append(
                RuleFinding(
                    rule_code="LINE_ITEM_MATH",
                    rule_name="Line Item Arithmetic Check",
                    severity=FindingSeverity.HOLD,
                    passed=False,
                    message=f"{len(line_math_errors)} line item(s) have qty × unit price != line total.",
                    evidence_json={"errors": line_math_errors},
                    suggested_action="Verify unit prices, quantities, or unlisted line discounts on the PDF.",
                )
            )

        # 7b. Line items sum vs Subtotal
        line_totals = [
            to_decimal(item.line_total)
            for item in extraction.line_items
            if item.line_total is not None
        ]
        line_totals = [val for val in line_totals if val is not None]
        if line_totals and subtotal is not None:
            sum_lines = sum(line_totals, Decimal("0.00"))
            diff = abs(sum_lines - subtotal)
            if diff <= self.tax_rounding:
                results.append(
                    RuleFinding(
                        rule_code="LINE_ITEMS_SUM",
                        rule_name="Line Items Sum Check",
                        severity=FindingSeverity.INFO,
                        passed=True,
                        message=f"Line items sum ({sum_lines}) matches subtotal ({subtotal}).",
                        evidence_json={
                            "line_items_sum": float(sum_lines),
                            "subtotal": float(subtotal),
                        },
                    )
                )
            else:
                sev, pct = FindingSeverity.HOLD, self._pct(diff, subtotal)
                results.append(
                    RuleFinding(
                        rule_code="LINE_ITEMS_SUM",
                        rule_name="Line Items Sum Check",
                        severity=sev,
                        passed=False,
                        message=(
                            f"Line items sum ({sum_lines}) differs from subtotal "
                            f"({subtotal}) by {diff} ({pct:.2f}%)."
                        ),
                        evidence_json={
                            "line_items_sum": float(sum_lines),
                            "subtotal": float(subtotal),
                            "diff": float(diff),
                            "variance_pct": round(float(pct), 2),
                        },
                        suggested_action="Verify line item totals, discounts, or unitemized fees.",
                    )
                )

        # 7c. Tax rate check (with decimal-fraction safeguard: 0.08 vs 8.0)
        if subtotal is not None and tax_rate is not None and tax_amount is not None:
            effective_rate = tax_rate
            decimal_format_note = False
            if Decimal("0.00") < tax_rate < Decimal("1.00") and subtotal > Decimal("0.00"):
                as_fraction_tax = (subtotal * tax_rate).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                as_percent_tax = (subtotal * (tax_rate / Decimal("100"))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if (
                    abs(as_fraction_tax - tax_amount) <= self.tax_rounding
                    and abs(as_percent_tax - tax_amount) > self.tax_rounding
                ):
                    effective_rate = tax_rate * Decimal("100")
                    decimal_format_note = True

            expected_tax = (subtotal * (effective_rate / Decimal("100"))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            tax_diff = abs(tax_amount - expected_tax)
            if tax_diff <= self.tax_rounding:
                results.append(
                    RuleFinding(
                        rule_code="TAX_CALCULATION",
                        rule_name="Tax Rate Calculation Check",
                        severity=FindingSeverity.WARN if decimal_format_note else FindingSeverity.INFO,
                        passed=True,
                        message=(
                            f"Tax ({tax_amount}) matches {effective_rate}% of subtotal ({subtotal})"
                            + (
                                " (interpreted decimal tax_rate as percentage)."
                                if decimal_format_note
                                else "."
                            )
                        ),
                        evidence_json={
                            "subtotal": float(subtotal),
                            "tax_rate_pct": float(effective_rate),
                            "expected_tax": float(expected_tax),
                            "actual_tax": float(tax_amount),
                        },
                    )
                )
            else:
                sev, pct = FindingSeverity.HOLD, self._pct(tax_diff, expected_tax)
                results.append(
                    RuleFinding(
                        rule_code="TAX_CALCULATION",
                        rule_name="Tax Rate Calculation Check",
                        severity=sev,
                        passed=False,
                        message=(
                            f"Tax mismatch: expected {expected_tax} ({tax_rate}% of {subtotal}), "
                            f"invoice states {tax_amount} (diff {tax_diff}, {pct:.2f}%)."
                        ),
                        evidence_json={
                            "subtotal": float(subtotal),
                            "tax_rate_pct": float(tax_rate),
                            "expected_tax": float(expected_tax),
                            "actual_tax": float(tax_amount),
                            "diff": float(tax_diff),
                            "variance_pct": round(float(pct), 2),
                        },
                        suggested_action="Request a corrected tax invoice from the vendor before payment.",
                    )
                )
        elif subtotal is not None and tax_amount is not None:
            results.append(
                RuleFinding(
                    rule_code="TAX_CALCULATION_SKIPPED",
                    rule_name="Tax Rate Calculation Check",
                    severity=FindingSeverity.INFO,
                    passed=True,
                    message="Tax percentage check skipped because no tax rate was printed on the invoice.",
                )
            )

        # 7d. Subtotal + Tax == Total
        if subtotal is not None and tax_amount is not None and total_amount is not None:
            expected_total = (subtotal + tax_amount).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            total_diff = abs(total_amount - expected_total)
            if total_diff <= self.tax_rounding:
                results.append(
                    RuleFinding(
                        rule_code="TOTAL_RECONCILIATION",
                        rule_name="Invoice Total Reconciliation",
                        severity=FindingSeverity.INFO,
                        passed=True,
                        message=(
                            f"Subtotal ({subtotal}) + Tax ({tax_amount}) equals "
                            f"Total ({total_amount})."
                        ),
                        evidence_json={
                            "subtotal": float(subtotal),
                            "tax_amount": float(tax_amount),
                            "total_amount": float(total_amount),
                        },
                    )
                )
            else:
                sev, pct = FindingSeverity.HOLD, self._pct(total_diff, expected_total)
                results.append(
                    RuleFinding(
                        rule_code="TOTAL_RECONCILIATION",
                        rule_name="Invoice Total Reconciliation",
                        severity=sev,
                        passed=False,
                        message=(
                            f"Total mismatch: {subtotal} + {tax_amount} = {expected_total}, "
                            f"but stated Total is {total_amount} (diff {total_diff}, {pct:.2f}%)."
                        ),
                        evidence_json={
                            "subtotal": float(subtotal),
                            "tax_amount": float(tax_amount),
                            "expected_total": float(expected_total),
                            "actual_total": float(total_amount),
                            "diff": float(total_diff),
                            "variance_pct": round(float(pct), 2),
                        },
                        suggested_action="Verify invoice arithmetic or unlisted surcharges/discounts.",
                    )
                )

        if subtotal is None and line_totals and total_amount is not None:
            sum_lines = sum(line_totals, Decimal("0.00"))
            with_tax = sum_lines + (tax_amount or Decimal("0.00"))
            # Lines may be tax-exclusive (lines + tax) or tax-inclusive (lines only)
            ok = min(abs(total_amount - with_tax), abs(total_amount - sum_lines)) <= self.tax_rounding
            results.append(
                RuleFinding(
                    rule_code="LINE_ITEMS_TOTAL",
                    rule_name="Line Items vs Total Check",
                    severity=FindingSeverity.INFO if ok else FindingSeverity.HOLD,
                    passed=ok,
                    message=(
                        f"Line items ({sum_lines}) reconcile to total ({total_amount})."
                        if ok
                        else f"Line items ({sum_lines}) plus tax do not equal total ({total_amount})."
                    ),
                    evidence_json={"line_items_sum": float(sum_lines), "total_amount": float(total_amount)},
                    suggested_action=None if ok else "Verify line items, fees or discounts on the PDF.",
                )
            )

        # Flag total-only invoices with no itemization to reconcile
        if (
            subtotal is None
            and tax_amount is None
            and total_amount is not None
            and not extraction.line_items
        ):
            results.append(
                RuleFinding(
                    rule_code="UNITEMIZED_TOTAL",
                    rule_name="Invoice Itemization Check",
                    severity=FindingSeverity.WARN,
                    passed=True,
                    message=(
                        "Invoice lists only a total amount (no subtotal, tax, or line items); "
                        "arithmetic could not be reconciled."
                    ),
                    evidence_json={"total_amount": float(total_amount)},
                    suggested_action="Confirm charge breakdown on the PDF if itemized billing is required.",
                )
            )

        return results

    @staticmethod
    def _pct(diff: Decimal, baseline: Decimal) -> Decimal:
        if baseline <= Decimal("0.00"):
            return Decimal("100.00")
        return (diff / baseline) * Decimal("100")

    def re_evaluate_variance_finding(
        self, rule_code: str, evidence: Optional[Dict[str, Any]]
    ) -> Optional[FindingSeverity]:
        """Re-bucket the PO balance overage under simulated tolerances (the only tiered rule)."""
        if rule_code != "PO_BALANCE" or not evidence or evidence.get("overage_pct") is None:
            return None
        pct = Decimal(str(evidence["overage_pct"]))
        if pct <= self.approve_pct:
            return FindingSeverity.WARN
        if pct <= self.hold_pct or evidence.get("split_billing"):
            return FindingSeverity.HOLD
        return FindingSeverity.REJECT

    def run_match_stage(
        self,
        db: Session,
        invoice_id: int,
        extraction: InvoiceExtractionResult,
        matched_vendor: Optional[Vendor],
        total_amount: Optional[Decimal],
        currency: Optional[str],
    ) -> MatchStageOutput:
        findings: List[RuleFinding] = []
        descriptions = [li.description for li in extraction.line_items if li.description]

        po_match = match_purchase_order(
            db=db,
            extracted_po_number=extraction.purchase_order_number.value,
            matched_vendor=matched_vendor,
            total_amount=total_amount,
            line_item_descriptions=descriptions,
            current_invoice_id=invoice_id,
        )

        findings.append(
            RuleFinding(
                rule_code=po_match.rule_code,
                rule_name="Purchase Order Matching",
                severity=po_match.severity,
                passed=po_match.passed,
                message=po_match.message,
                evidence_json={
                    "match_type": po_match.match_type,
                    "extracted_po_number": extraction.purchase_order_number.value,
                    "matched_po_number": po_match.matched_po.po_number if po_match.matched_po else None,
                    "candidates": po_match.candidates,
                },
                suggested_action=po_match.suggested_action,
            )
        )

        matched_po = po_match.matched_po if po_match.match_type == "EXPLICIT" else None
        available_balance: Optional[Decimal] = None
        existing_commit = Decimal("0.00")

        if matched_po is not None:
            if currency and matched_po.currency.upper() != currency.upper():
                findings.append(
                    RuleFinding(
                        rule_code="PO_CURRENCY_MATCH",
                        rule_name="Currency Alignment Check",
                        severity=FindingSeverity.HOLD,
                        passed=False,
                        message=(
                            f"Invoice currency ({currency}) does not match PO "
                            f"'{matched_po.po_number}' currency ({matched_po.currency})."
                        ),
                        evidence_json={
                            "invoice_currency": currency,
                            "po_currency": matched_po.currency,
                        },
                        suggested_action="Verify FX conversion policy and approve manually.",
                    )
                )

            tax_finding = self._check_po_tax_rate(matched_po, extraction)
            if tax_finding is not None:
                findings.append(tax_finding)

            existing_commit = get_existing_commit_amount(db, matched_po.id, invoice_id)

            if matched_po.status in (POStatus.OPEN, POStatus.PARTIALLY_INVOICED):
                findings.append(
                    RuleFinding(
                        rule_code="PO_STATUS",
                        rule_name="Purchase Order Status Check",
                        severity=FindingSeverity.INFO,
                        passed=True,
                        message=(
                            f"PO '{matched_po.po_number}' status is "
                            f"'{matched_po.status.value}' (eligible)."
                        ),
                        evidence_json={
                            "po_number": matched_po.po_number,
                            "status": matched_po.status.value,
                        },
                    )
                )
            elif matched_po.status == POStatus.CLOSED and existing_commit > Decimal("0.00"):
                findings.append(
                    RuleFinding(
                        rule_code="PO_STATUS",
                        rule_name="Purchase Order Status Check",
                        severity=FindingSeverity.INFO,
                        passed=True,
                        message=(
                            f"PO '{matched_po.po_number}' is CLOSED because this invoice "
                            f"already committed {existing_commit} in the ledger."
                        ),
                        evidence_json={
                            "po_number": matched_po.po_number,
                            "status": matched_po.status.value,
                            "existing_commit": float(existing_commit),
                        },
                    )
                )
            else:
                findings.append(
                    RuleFinding(
                        rule_code="PO_STATUS",
                        rule_name="Purchase Order Status Check",
                        severity=FindingSeverity.REJECT,
                        passed=False,
                        message=(
                            f"PO '{matched_po.po_number}' is '{matched_po.status.value}' "
                            "and cannot accept more invoices."
                        ),
                        evidence_json={
                            "po_number": matched_po.po_number,
                            "status": matched_po.status.value,
                        },
                        suggested_action="Reject invoice or request a new or amended PO.",
                    )
                )

            effective_invoiced = matched_po.invoiced_amount - existing_commit
            available_balance = (matched_po.total_amount - effective_invoiced).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )

            if total_amount is not None:
                findings.append(
                    self.evaluate_po_balance(
                        po=matched_po,
                        invoice_total=total_amount,
                        effective_invoiced=effective_invoiced,
                        available_balance=available_balance,
                        existing_commit=existing_commit,
                    )
                )

        return MatchStageOutput(
            findings=findings,
            matched_po=matched_po,
            match_type=po_match.match_type,
            available_balance=available_balance,
            existing_commit=existing_commit,
            candidates=po_match.candidates,
        )

    def _check_po_tax_rate(
        self, po: PurchaseOrder, extraction: InvoiceExtractionResult
    ) -> Optional[RuleFinding]:
        """Compare the rate the vendor charged with the rate agreed on the PO."""
        if po.tax_rate is None:
            return None
        subtotal = to_decimal(extraction.subtotal.value)
        tax_amount = to_decimal(extraction.tax_amount.value)
        if subtotal is not None and subtotal > 0 and tax_amount is not None:
            # Derived from amounts, so it also works when no percentage is printed
            charged = (tax_amount / subtotal * Decimal("100")).quantize(Decimal("0.01"))
        else:
            charged = to_decimal(extraction.tax_rate.value)
        if charged is None:
            return None

        expected = Decimal(str(po.tax_rate)).quantize(Decimal("0.01"))
        ok = abs(charged - expected) <= Decimal("0.10")
        return RuleFinding(
            rule_code="PO_TAX_RATE",
            rule_name="PO Tax Rate Check",
            severity=FindingSeverity.INFO if ok else FindingSeverity.HOLD,
            passed=ok,
            message=(
                f"Tax rate charged ({charged}%) matches PO '{po.po_number}' ({expected}%)."
                if ok
                else f"Tax charged at {charged}% but PO '{po.po_number}' specifies {expected}%."
            ),
            evidence_json={"charged_rate_pct": float(charged), "po_rate_pct": float(expected)},
            suggested_action=None if ok else "Request a corrected tax invoice or confirm the rate with procurement.",
        )

    def evaluate_po_balance(
        self,
        po: PurchaseOrder,
        invoice_total: Decimal,
        effective_invoiced: Decimal,
        available_balance: Decimal,
        existing_commit: Decimal = Decimal("0.00"),
    ) -> RuleFinding:
        evidence: Dict[str, Any] = {
            "po_number": po.po_number,
            "po_total": float(po.total_amount),
            "previously_invoiced": float(effective_invoiced),
            "available_balance": float(available_balance),
            "invoice_total": float(invoice_total),
            "reprocessed_existing_commit": float(existing_commit),
            "tolerance_policy_demo_assumption": {
                "approve_max_pct": float(self.approve_pct),
                "hold_max_pct": float(self.hold_pct),
            },
        }

        if invoice_total <= available_balance:
            remaining_after = available_balance - invoice_total
            evidence["remaining_after_invoice"] = float(remaining_after)
            return RuleFinding(
                rule_code="PO_BALANCE",
                rule_name="Remaining PO Balance Check",
                severity=FindingSeverity.INFO,
                passed=True,
                message=(
                    f"Invoice total ({invoice_total}) fits within remaining PO balance "
                    f"({available_balance}); remaining after: {remaining_after}."
                ),
                evidence_json=evidence,
            )

        overage = invoice_total - available_balance
        evidence["overage_amount"] = float(overage)

        if available_balance <= Decimal("0.00"):
            return RuleFinding(
                rule_code="PO_BALANCE",
                rule_name="Remaining PO Balance Check",
                severity=FindingSeverity.REJECT,
                passed=False,
                message=(
                    f"PO '{po.po_number}' has no remaining balance ({available_balance}); "
                    f"invoice total is {invoice_total}."
                ),
                evidence_json=evidence,
                suggested_action="Reject invoice or request a PO budget amendment.",
            )

        overage_pct = (overage / available_balance) * Decimal("100")
        evidence["overage_pct"] = round(float(overage_pct), 2)
        split_billing = effective_invoiced > Decimal("0.00") and invoice_total <= po.total_amount
        evidence["split_billing"] = split_billing

        if overage_pct <= self.approve_pct:
            return RuleFinding(
                rule_code="PO_BALANCE",
                rule_name="Remaining PO Balance Check",
                severity=FindingSeverity.WARN,
                passed=True,
                message=(
                    f"Invoice exceeds remaining PO balance ({available_balance}) by {overage} "
                    f"({overage_pct:.2f}%), within {self.approve_pct}% auto-approve demo tolerance."
                ),
                evidence_json=evidence,
                suggested_action="Eligible for approval under current tolerance policy; monitor PO closeout.",
            )

        if overage_pct <= self.hold_pct:
            return RuleFinding(
                rule_code="PO_BALANCE",
                rule_name="Remaining PO Balance Check",
                severity=FindingSeverity.HOLD,
                passed=False,
                message=(
                    f"Invoice exceeds remaining PO balance ({available_balance}) by {overage} "
                    f"({overage_pct:.2f}%), inside the {self.approve_pct}%–{self.hold_pct}% hold band."
                ),
                evidence_json=evidence,
                suggested_action="Hold for AP manager and procurement sign-off.",
            )

        if split_billing:
            return RuleFinding(
                rule_code="PO_BALANCE",
                rule_name="Remaining PO Balance Check",
                severity=FindingSeverity.HOLD,
                passed=False,
                message=(
                    f"Split billing: {effective_invoiced} already invoiced on PO '{po.po_number}', so "
                    f"this invoice ({invoice_total}) exceeds the remaining {available_balance} by {overage}."
                ),
                evidence_json=evidence,
                suggested_action="Hold: ask procurement to raise the PO or the vendor to bill only the remainder.",
            )

        return RuleFinding(
            rule_code="PO_BALANCE",
            rule_name="Remaining PO Balance Check",
            severity=FindingSeverity.REJECT,
            passed=False,
            message=(
                f"Invoice total ({invoice_total}) exceeds remaining PO balance ({available_balance}) "
                f"by {overage} ({overage_pct:.2f}%), above the {self.hold_pct}% demo tolerance."
            ),
            evidence_json=evidence,
            suggested_action="Reject invoice due to insufficient PO funds or request a revised PO.",
        )

    def decide(self, all_findings: List[RuleFinding]) -> DecisionResult:
        reject_findings = [f for f in all_findings if f.severity == FindingSeverity.REJECT]
        hold_findings = [f for f in all_findings if f.severity == FindingSeverity.HOLD]
        warn_findings = [f for f in all_findings if f.severity == FindingSeverity.WARN]

        if reject_findings:
            decision = DecisionType.REJECT
            primary = reject_findings
            reason = f"Rejected due to {len(reject_findings)} critical finding(s): " + " | ".join(
                f.message for f in reject_findings
            )
            next_action = (
                reject_findings[0].suggested_action
                or "Reject invoice and send draft rejection notice."
            )
        elif hold_findings:
            decision = DecisionType.HOLD
            primary = hold_findings
            reason = f"Held for review due to {len(hold_findings)} finding(s): " + " | ".join(
                f.message for f in hold_findings
            )
            next_action = (
                hold_findings[0].suggested_action
                or "Review flagged findings and request clarification."
            )
        else:
            decision = DecisionType.APPROVE
            primary = warn_findings
            if warn_findings:
                reason = "Approved within configurable demo tolerances with warning(s): " + " | ".join(
                    f.message for f in warn_findings
                )
            else:
                reason = (
                    "All validation, vendor, security, duplicate, PO matching, "
                    "balance, and tax checks passed."
                )
            next_action = "Schedule payment per vendor terms and archive approval audit record."

        failed_checks = [f.rule_code for f in all_findings if not f.passed]
        evidence = {
            "tolerance_policy_demo_assumption": {
                "approve_max_pct": float(self.approve_pct),
                "hold_max_pct": float(self.hold_pct),
                "note": "Configurable demo policy, not a universal accounting rule.",
            },
            "total_checks_run": len(all_findings),
            "failed_count": len(failed_checks),
            "driving_findings": [
                {
                    "rule_code": f.rule_code,
                    "severity": f.severity.value,
                    "message": f.message,
                    "details": f.evidence_json,
                }
                for f in primary
            ],
        }

        return DecisionResult(
            decision=decision,
            reason=reason,
            evidence=evidence,
            failed_checks=failed_checks,
            suggested_next_action=next_action,
        )