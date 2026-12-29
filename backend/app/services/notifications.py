from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.models import DecisionType, Invoice, Vendor


def generate_notification_draft(
    invoice: Invoice,
    vendor: Optional[Vendor],
    failed_checks: List[str],
    missing_fields: List[str],
) -> Dict[str, Any]:
    inv_label = invoice.extracted_invoice_number or f"Upload #{invoice.id}"
    vendor_email = vendor.email if vendor and vendor.email else "vendor-ap@example.invalid"
    vendor_name = vendor.name if vendor else (invoice.extracted_vendor_name or "Vendor")
    amount_str = (
        f"{invoice.currency or 'USD'} {invoice.total_amount:,.2f}"
        if invoice.total_amount is not None
        else "Amount unavailable"
    )
    now_iso = datetime.now(timezone.utc).isoformat()

    if invoice.decision == DecisionType.APPROVE:
        template_type = "APPROVAL_NOTICE"
        to = [vendor_email, "ap-approvals@invoiceflow-demo.invalid"]
        subject = f"[APPROVED] Invoice {inv_label} ({amount_str}) — Ready for Payment"
        body = (
            f"Hello {vendor_name} Team,\n\n"
            f"Invoice {inv_label} for {amount_str} (PO: {invoice.extracted_po_number or 'N/A'}) "
            f"has passed InvoiceFlow AI validation and is APPROVED for scheduled payment "
            f"under standard net terms.\n\n"
            f"Decision Summary:\n{invoice.decision_reason}\n\n"
            f"Next Action: {invoice.suggested_next_action}\n\n"
            f"— InvoiceFlow AI (Automated Draft — Not Sent)"
        )
    elif invoice.decision == DecisionType.REJECT:
        template_type = "REJECTION_NOTICE"
        to = [vendor_email, "ap-exceptions@invoiceflow-demo.invalid"]
        subject = f"[REJECTED] Invoice {inv_label} ({amount_str}) — Action Required"
        checks_text = ", ".join(failed_checks) if failed_checks else "Policy violation"
        body = (
            f"Hello {vendor_name} Team,\n\n"
            f"Invoice {inv_label} for {amount_str} could not be approved and has been REJECTED.\n\n"
            f"Failed Checks: {checks_text}\n"
            f"Reason:\n{invoice.decision_reason}\n\n"
            f"Suggested Next Action: {invoice.suggested_next_action}\n\n"
            f"Please submit a corrected invoice or contact Accounts Payable with supporting documentation.\n\n"
            f"— InvoiceFlow AI (Automated Draft — Not Sent)"
        )
    elif missing_fields or "REQ_FIELDS" in failed_checks or "PO_MISSING" in failed_checks:
        template_type = "MISSING_INFORMATION_REQUEST"
        to = [vendor_email, "ap-intake@invoiceflow-demo.invalid"]
        needed = missing_fields + (["purchase_order_number"] if "PO_MISSING" in failed_checks else [])
        subject = f"[INFO NEEDED] Invoice {inv_label} — Missing Required Information"
        body = (
            f"Hello {vendor_name} Team,\n\n"
            f"We received invoice {inv_label}, but it is currently ON HOLD pending missing information.\n\n"
            f"Missing / Unclear Fields: {', '.join(needed) or 'See details below'}\n"
            f"Notes:\n{invoice.decision_reason}\n\n"
            f"Please reply with a revised PDF containing the missing details so processing can resume.\n\n"
            f"— InvoiceFlow AI (Automated Draft — Not Sent)"
        )
    else:
        template_type = "HOLD_REVIEW_NOTICE"
        to = ["ap-review@invoiceflow-demo.invalid", vendor_email]
        subject = f"[ON HOLD] Invoice {inv_label} ({amount_str}) — Manual Review Required"
        checks_text = ", ".join(failed_checks) if failed_checks else "Manual verification"
        body = (
            f"Hello AP Review Team,\n\n"
            f"Invoice {inv_label} from {vendor_name} ({amount_str}) has been placed ON HOLD.\n\n"
            f"Flagged Checks: {checks_text}\n"
            f"Details:\n{invoice.decision_reason}\n\n"
            f"Recommended Next Action: {invoice.suggested_next_action}\n\n"
            f"— InvoiceFlow AI (Automated Draft — Not Sent)"
        )

    return {
        "template_type": template_type,
        "status": "DRAFT_ONLY",
        "auto_sent": False,
        "to": to,
        "subject": subject,
        "body": body,
        "generated_at": now_iso,
    }