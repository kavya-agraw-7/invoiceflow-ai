import re
from typing import Optional


_CORPORATE_SUFFIXES = {
    "inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation",
    "co", "company", "plc", "gmbh", "pvt", "lp", "llp",
}


def normalize_vendor_name(name: Optional[str]) -> Optional[str]:
    if not name or not name.strip():
        return None
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", name.lower())
    tokens = [tok for tok in cleaned.split() if tok]
    while len(tokens) > 1 and tokens[-1] in _CORPORATE_SUFFIXES:
        tokens.pop()
    return " ".join(tokens) if tokens else None


def normalize_invoice_number(invoice_number: Optional[str]) -> Optional[str]:
    """
    Tokenize alternating letter/digit runs and strip leading zeros per numeric run.
    Examples: 'INV-2026-0042' and 'INV 2026 42' -> 'INV-2026-42'; 'INV0042' -> 'INV-42'.
    """
    if not invoice_number or not invoice_number.strip():
        return None
    parts = re.findall(r"[A-Z]+|\d+", invoice_number.upper())
    if not parts:
        return None
    return "-".join(str(int(p)) if p.isdigit() else p for p in parts)


def normalize_po_number(po_number: Optional[str]) -> Optional[str]:
    if not po_number or not po_number.strip():
        return None
    return re.sub(r"\s+", "", po_number.strip().upper())


def normalize_tax_id(tax_id: Optional[str]) -> Optional[str]:
    if not tax_id or not tax_id.strip():
        return None
    cleaned = re.sub(r"[^A-Z0-9]", "", tax_id.upper())
    return cleaned or None


def sanitize_filename(raw_name: Optional[str]) -> str:
    """Strip directory traversal (both / and \\), quotes, and control characters."""
    name = (raw_name or "invoice.pdf").replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\x00-\x1f\x7f"<>:|?*]', "_", name).strip()
    if not name or name in (".", ".."):
        return "invoice.pdf"
    return name[:180]