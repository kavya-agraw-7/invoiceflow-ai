from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    FindingSeverity,
    InvoiceLedger,
    LedgerEntryType,
    POStatus,
    PurchaseOrder,
    Vendor,
)
from app.utils.normalization import normalize_po_number


_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "your",
    "synthetic", "invoice", "services", "service", "quarterly", "annual",
}


def _tokenize(text: str) -> Set[str]:
    words = re.findall(r"[a-z0-9]{3,}", text.lower())
    return {w for w in words if w not in _STOPWORDS}


def get_existing_commit_amount(db: Session, po_id: int, invoice_id: int) -> Decimal:
    """Net prior ledger commitment for this (PO, invoice) pair so re-runs don't double-count."""
    commits = db.execute(
        select(func.coalesce(func.sum(InvoiceLedger.amount), 0)).where(
            InvoiceLedger.po_id == po_id,
            InvoiceLedger.invoice_id == invoice_id,
            InvoiceLedger.entry_type == LedgerEntryType.COMMIT,
        )
    ).scalar_one()
    reversals = db.execute(
        select(func.coalesce(func.sum(InvoiceLedger.amount), 0)).where(
            InvoiceLedger.po_id == po_id,
            InvoiceLedger.invoice_id == invoice_id,
            InvoiceLedger.entry_type == LedgerEntryType.REVERSAL,
        )
    ).scalar_one()
    return (Decimal(str(commits)) - Decimal(str(reversals))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


@dataclass
class POMatchResult:
    matched_po: Optional[PurchaseOrder]
    match_type: str  # EXPLICIT | CANDIDATE | NOT_FOUND | VENDOR_MISMATCH | MISSING
    passed: bool
    severity: FindingSeverity
    rule_code: str
    message: str
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    suggested_action: Optional[str] = None


def match_purchase_order(
    db: Session,
    extracted_po_number: Optional[str],
    matched_vendor: Optional[Vendor],
    total_amount: Optional[Decimal],
    line_item_descriptions: List[str],
    current_invoice_id: Optional[int] = None,
) -> POMatchResult:
    norm_po = normalize_po_number(extracted_po_number)

    if norm_po:
        # Ignore punctuation so "PO 2026 1003" still finds "PO-2026-1003"
        key = re.sub(r"[^A-Z0-9]", "", norm_po)
        po = next(
            (
                p
                for p in db.execute(select(PurchaseOrder)).scalars().all()
                if re.sub(r"[^A-Z0-9]", "", p.po_number.upper()) == key
            ),
            None,
        )

        if po is None:
            return POMatchResult(
                matched_po=None,
                match_type="NOT_FOUND",
                passed=False,
                severity=FindingSeverity.HOLD,
                rule_code="PO_NOT_FOUND",
                message=f"Referenced purchase order '{norm_po}' does not exist in the PO database.",
                suggested_action="Verify the PO number with procurement or request a corrected invoice.",
            )

        if matched_vendor is not None and po.vendor_id != matched_vendor.id:
            return POMatchResult(
                matched_po=po,
                match_type="VENDOR_MISMATCH",
                passed=False,
                severity=FindingSeverity.REJECT,
                rule_code="PO_VENDOR_MISMATCH",
                message=(
                    f"Purchase order '{po.po_number}' belongs to vendor ID {po.vendor_id}, "
                    f"not '{matched_vendor.name}' (ID {matched_vendor.id})."
                ),
                suggested_action="Reject invoice or verify with vendor/procurement for incorrect PO reference.",
            )

        return POMatchResult(
            matched_po=po,
            match_type="EXPLICIT",
            passed=True,
            severity=FindingSeverity.INFO,
            rule_code="PO_MATCH",
            message=f"Invoice explicitly matched to purchase order '{po.po_number}'.",
        )

    # Missing PO number: score candidate POs, but never auto-approve ambiguous matches.
    query = select(PurchaseOrder)
    if matched_vendor is not None:
        query = query.where(PurchaseOrder.vendor_id == matched_vendor.id)
    else:
        query = query.where(PurchaseOrder.status.in_([POStatus.OPEN, POStatus.PARTIALLY_INVOICED]))

    pool = db.execute(query).scalars().all()
    invoice_tokens = _tokenize(" ".join(line_item_descriptions))
    ranked: List[Dict[str, Any]] = []

    for po in pool:
        score = 0
        reasons: List[str] = []

        if matched_vendor is not None and po.vendor_id == matched_vendor.id:
            score += 50
            reasons.append("vendor_match")

        if po.status in (POStatus.OPEN, POStatus.PARTIALLY_INVOICED):
            score += 20
            reasons.append("po_open")

        prior_commit = (
            get_existing_commit_amount(db, po.id, current_invoice_id)
            if current_invoice_id is not None
            else Decimal("0.00")
        )
        available = po.total_amount - (po.invoiced_amount - prior_commit)

        if total_amount is not None:
            if available > Decimal("0.00") and total_amount <= available * Decimal("1.02"):
                score += 20
                reasons.append("fits_remaining_balance")
            elif total_amount <= po.total_amount:
                score += 10
                reasons.append("within_po_total")

        po_tokens = _tokenize(po.description)
        overlap = invoice_tokens & po_tokens
        if overlap:
            ratio = len(overlap) / max(len(po_tokens), 1)
            bonus = min(30, int(round(ratio * 60)))
            if bonus > 0:
                score += bonus
                reasons.append(f"description_overlap:{','.join(sorted(overlap)[:4])}")

        if score >= 30:
            ranked.append(
                {
                    "po_id": po.id,
                    "po_number": po.po_number,
                    "vendor_id": po.vendor_id,
                    "description": po.description,
                    "total_amount": float(po.total_amount),
                    "remaining_balance": float(available),
                    "status": po.status.value,
                    "score": score,
                    "reasons": reasons,
                }
            )

    ranked.sort(key=lambda item: item["score"], reverse=True)
    top_candidates = ranked[:3]

    if top_candidates:
        po_list = ", ".join(f"{c['po_number']} (score {c['score']})" for c in top_candidates)
        return POMatchResult(
            matched_po=None,
            match_type="CANDIDATE",
            passed=False,
            severity=FindingSeverity.HOLD,
            rule_code="PO_AMBIGUOUS_CANDIDATE",
            message=(
                f"PO number missing from invoice. Candidate PO(s) identified: {po_list}. "
                "Ambiguous matches are held and never auto-approved."
            ),
            candidates=top_candidates,
            suggested_action="Review candidate PO(s) and confirm the correct PO assignment before approval.",
        )

    return POMatchResult(
        matched_po=None,
        match_type="MISSING",
        passed=False,
        severity=FindingSeverity.HOLD,
        rule_code="PO_MISSING",
        message="PO number is missing from the invoice and no suitable candidate PO was found.",
        suggested_action="Request the valid PO number from the vendor or requester.",
    )