from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher
import re
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DecisionType, FindingSeverity, Invoice


_FUZZY_VENDOR_THRESHOLD = 0.85
_AMOUNT_SIMILARITY_PCT = Decimal("1.0")
_DATE_PROXIMITY_DAYS = 7
_DECISION_ORDER = {"APPROVE": 0, "HOLD": 1, "REJECT": 2}


def _canonical_raw_invoice_number(raw: Optional[str]) -> Optional[str]:
    if not raw or not raw.strip():
        return None
    return re.sub(r"\s+", " ", raw.strip().upper())


def _norm_currency(raw: Optional[str]) -> Optional[str]:
    if not raw or not raw.strip():
        return None
    return raw.strip().upper()


def _sort_matches(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(
        items,
        key=lambda m: (_DECISION_ORDER.get(m.get("decision", ""), 9), m.get("invoice_id", 0)),
    )


@dataclass
class DuplicateCheckResult:
    passed: bool
    severity: FindingSeverity
    rule_code: str
    message: str
    matches: List[Dict[str, Any]] = field(default_factory=list)
    suggested_action: Optional[str] = None


def check_duplicates(
    db: Session,
    current_invoice_id: int,
    file_hash: str,
    raw_invoice_number: Optional[str],
    normalized_invoice_number: Optional[str],
    normalized_vendor_name: Optional[str],
    vendor_id: Optional[int],
    invoice_date: Optional[date],
    total_amount: Optional[Decimal],
    currency: Optional[str] = None,
) -> DuplicateCheckResult:
    candidates = db.execute(
        select(Invoice).where(
            Invoice.id != current_invoice_id,
            Invoice.decision.in_(
                [DecisionType.APPROVE, DecisionType.HOLD, DecisionType.REJECT]
            ),
        )
    ).scalars().all()

    exact_approved_matches: List[Dict[str, Any]] = []
    resubmission_matches: List[Dict[str, Any]] = []
    near_matches: List[Dict[str, Any]] = []
    suspicious_matches: List[Dict[str, Any]] = []

    cur_raw_inv = _canonical_raw_invoice_number(raw_invoice_number)
    cur_currency = _norm_currency(currency)

    for other in candidates:
        same_vendor = (vendor_id is not None and other.vendor_id == vendor_id) or (
            bool(normalized_vendor_name)
            and bool(other.normalized_vendor_name)
            and normalized_vendor_name == other.normalized_vendor_name
        )

        # Tier 1a: Byte-identical PDF
        if file_hash and other.file_hash == file_hash:
            detail = {
                "invoice_id": other.id,
                "invoice_number": other.extracted_invoice_number,
                "vendor_name": other.extracted_vendor_name,
                "currency": other.currency,
                "total_amount": float(other.total_amount) if other.total_amount is not None else None,
                "decision": other.decision.value,
                "match_reason": "identical_file_hash",
            }
            if other.decision == DecisionType.APPROVE:
                exact_approved_matches.append(detail)
            else:
                resubmission_matches.append(detail)
            continue

        # Tier 1b & Tier 2: Same vendor + matching segment-normalized invoice #
        if (
            same_vendor
            and normalized_invoice_number
            and other.normalized_invoice_number == normalized_invoice_number
        ):
            other_raw_inv = _canonical_raw_invoice_number(other.extracted_invoice_number)
            detail = {
                "invoice_id": other.id,
                "invoice_number": other.extracted_invoice_number,
                "normalized_invoice_number": other.normalized_invoice_number,
                "vendor_name": other.extracted_vendor_name,
                "invoice_date": other.invoice_date.isoformat() if other.invoice_date else None,
                "currency": other.currency,
                "total_amount": float(other.total_amount) if other.total_amount is not None else None,
                "decision": other.decision.value,
            }
            if cur_raw_inv and other_raw_inv and cur_raw_inv == other_raw_inv:
                if other.decision == DecisionType.APPROVE:
                    detail["match_reason"] = "exact_vendor_and_invoice_number"
                    exact_approved_matches.append(detail)
                else:
                    detail["match_reason"] = "resubmission_of_unapproved_invoice"
                    resubmission_matches.append(detail)
            else:
                detail["match_reason"] = "normalized_invoice_number_variant"
                near_matches.append(detail)
            continue

        # Tier 3: Fuzzy vendor + same currency + close amount (<=1%) + close date (<=7 days)
        if not total_amount or other.total_amount is None or not invoice_date or not other.invoice_date:
            continue

        other_currency = _norm_currency(other.currency)
        if cur_currency and other_currency and cur_currency != other_currency:
            continue

        vendor_ratio = 1.0 if same_vendor else 0.0
        if not same_vendor and normalized_vendor_name and other.normalized_vendor_name:
            vendor_ratio = SequenceMatcher(
                None, normalized_vendor_name, other.normalized_vendor_name
            ).ratio()

        if vendor_ratio < _FUZZY_VENDOR_THRESHOLD:
            continue

        denom = max(abs(other.total_amount), Decimal("0.01"))
        amount_diff_pct = (abs(total_amount - other.total_amount) / denom) * Decimal("100")
        days_apart = abs((invoice_date - other.invoice_date).days)

        if amount_diff_pct <= _AMOUNT_SIMILARITY_PCT and days_apart <= _DATE_PROXIMITY_DAYS:
            suspicious_matches.append(
                {
                    "invoice_id": other.id,
                    "invoice_number": other.extracted_invoice_number,
                    "vendor_name": other.extracted_vendor_name,
                    "invoice_date": other.invoice_date.isoformat(),
                    "currency": other.currency,
                    "total_amount": float(other.total_amount),
                    "decision": other.decision.value,
                    "vendor_similarity": round(vendor_ratio, 3),
                    "amount_diff_pct": round(float(amount_diff_pct), 2),
                    "days_apart": days_apart,
                    "match_reason": "similar_vendor_amount_date",
                }
            )

    if exact_approved_matches:
        ordered = _sort_matches(exact_approved_matches)
        ids = ", ".join(
            f"#{m['invoice_id']} ({m['invoice_number'] or 'no #'})" for m in ordered
        )
        return DuplicateCheckResult(
            passed=False,
            severity=FindingSeverity.REJECT,
            rule_code="DUPLICATE_EXACT",
            message=f"Exact duplicate of already-approved invoice(s): {ids}.",
            matches=ordered,
            suggested_action="Reject to avoid duplicate payment and notify the vendor.",
        )

    if resubmission_matches:
        ordered = _sort_matches(resubmission_matches)
        ids = ", ".join(
            f"#{m['invoice_id']} ({m['invoice_number'] or 'no #'}, {m['decision']})"
            for m in ordered
        )
        return DuplicateCheckResult(
            passed=False,
            severity=FindingSeverity.HOLD,
            rule_code="DUPLICATE_RESUBMISSION",
            message=(
                f"Matches prior unapproved invoice(s): {ids}. "
                "Held so AP can verify whether this is a corrected resubmission."
            ),
            matches=ordered,
            suggested_action="Compare against the prior attempt; approve if corrected or reject as duplicate.",
        )

    if near_matches:
        ordered = _sort_matches(near_matches)
        ids = ", ".join(
            f"#{m['invoice_id']} ({m['invoice_number'] or 'no #'}, {m['decision']})"
            for m in ordered
        )
        return DuplicateCheckResult(
            passed=False,
            severity=FindingSeverity.HOLD,
            rule_code="DUPLICATE_NEAR",
            message=(
                f"Near-duplicate invoice number detected after normalization (matches {ids}). "
                "Held instead of auto-rejecting formatting variants."
            ),
            matches=ordered,
            suggested_action="Verify whether this is a duplicate bill or a revised invoice.",
        )

    if suspicious_matches:
        ordered = _sort_matches(suspicious_matches)
        ids = ", ".join(
            f"#{m['invoice_id']} ({m['invoice_number'] or 'no #'}, {m['decision']})"
            for m in ordered
        )
        return DuplicateCheckResult(
            passed=False,
            severity=FindingSeverity.HOLD,
            rule_code="DUPLICATE_SUSPICIOUS",
            message=(
                f"Possible duplicate based on similar vendor, currency, amount (within 1%), "
                f"and date (within 7 days): {ids}."
            ),
            matches=ordered,
            suggested_action="Confirm with the vendor that this represents a separate delivery or period.",
        )

    return DuplicateCheckResult(
        passed=True,
        severity=FindingSeverity.INFO,
        rule_code="DUPLICATE_CHECK",
        message="No exact, near-duplicate, resubmission, or suspicious duplicate invoices found.",
    )