"""
Generate synthetic InvoiceFlow AI sample PDFs and CSV reference files.
Run from project root: python scripts/generate_samples.py
"""

import csv
from io import BytesIO
from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas


ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = ROOT / "sample_data"
PDF_DIR = SAMPLE_DIR / "pdfs"


def draw_invoice_pdf(
    path: Path,
    vendor_name: str,
    vendor_tax_id: str,
    invoice_number: str | None,
    invoice_date: str,
    po_number: str | None,
    currency: str,
    lines: list[tuple[str, float, float, float]],
    subtotal: float,
    tax_rate: float,
    tax_amount: float,
    total_amount: float,
    extra_note: str = "",
) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    w, h = letter

    c.setFont("Helvetica-Bold", 11)
    c.setFillColorRGB(0.75, 0.15, 0.15)
    c.drawString(50, h - 42, "SYNTHETIC DEMO INVOICE — NOT A REAL BILL")
    c.setFillColorRGB(0.1, 0.1, 0.12)

    c.setFont("Helvetica-Bold", 18)
    c.drawString(50, h - 75, vendor_name)
    c.setFont("Helvetica", 10)
    c.drawString(50, h - 92, f"Tax ID: {vendor_tax_id}")

    c.setFont("Helvetica-Bold", 12)
    inv_label = invoice_number if invoice_number is not None else "[OMITTED]"
    c.drawRightString(w - 50, h - 75, f"Invoice #: {inv_label}")
    c.setFont("Helvetica", 10)
    c.drawRightString(w - 50, h - 92, f"Invoice Date: {invoice_date}")
    c.drawRightString(w - 50, h - 108, f"PO Reference: {po_number if po_number else 'N/A'}")
    c.drawRightString(w - 50, h - 124, f"Currency: {currency}")

    y = h - 170
    c.line(50, y, w - 50, y)
    y -= 18
    c.setFont("Helvetica-Bold", 10)
    c.drawString(55, y, "Description")
    c.drawRightString(360, y, "Qty")
    c.drawRightString(450, y, "Unit Price")
    c.drawRightString(w - 55, y, "Line Total")
    y -= 8
    c.line(50, y, w - 50, y)
    y -= 20

    c.setFont("Helvetica", 10)
    for desc, qty, price, line_total in lines:
        c.drawString(55, y, desc)
        c.drawRightString(360, y, f"{qty:g}")
        c.drawRightString(450, y, f"{price:,.2f}")
        c.drawRightString(w - 55, y, f"{line_total:,.2f}")
        y -= 20

    y -= 20
    c.line(350, y, w - 50, y)
    y -= 18
    c.drawString(355, y, "Subtotal:")
    c.drawRightString(w - 55, y, f"{currency} {subtotal:,.2f}")
    y -= 18
    c.drawString(355, y, f"Tax ({tax_rate:g}%):")
    c.drawRightString(w - 55, y, f"{currency} {tax_amount:,.2f}")
    y -= 18
    c.setFont("Helvetica-Bold", 11)
    c.drawString(355, y, "Total Amount:")
    c.drawRightString(w - 55, y, f"{currency} {total_amount:,.2f}")

    if extra_note:
        c.setFont("Helvetica-Oblique", 9)
        c.setFillColorRGB(0.35, 0.35, 0.4)
        c.drawString(50, 70, f"Note: {extra_note}")

    c.showPage()
    c.save()


def draw_scanned_invoice_pdf(path: Path) -> None:
    """Render an image-only invoice with slight tilt and noise (no embedded text layer)."""
    img = Image.new("RGB", (1240, 1600), (246, 244, 238))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=26)
    big_font = ImageFont.load_default(size=40)
    small_font = ImageFont.load_default(size=22)

    draw.text((80, 70), "SYNTHETIC SCANNED DEMO INVOICE", fill=(140, 40, 40), font=font)
    draw.text((80, 140), "Meridian Data Analytics Corp", fill=(35, 35, 35), font=big_font)
    draw.text((80, 200), "Tax ID: (partially smudged)", fill=(85, 85, 85), font=small_font)

    draw.text((80, 335), "Date: 2026-07-10", fill=(45, 45, 45), font=font)
    draw.text((80, 380), "PO Reference: as per quote", fill=(45, 45, 45), font=font)
    draw.text((80, 425), "Currency: USD", fill=(45, 45, 45), font=font)

    draw.line((80, 490, 1140, 490), fill=(90, 90, 90), width=2)
    draw.text((80, 520), "Data Pipeline Setup (Synthetic Scan)", fill=(40, 40, 40), font=font)
    draw.text((880, 520), "$12,000.00", fill=(40, 40, 40), font=font)
    draw.line((80, 580, 1140, 580), fill=(90, 90, 90), width=2)

    draw.text((660, 640), "Subtotal:  $12,000.00", fill=(40, 40, 40), font=font)
    draw.text((660, 685), "Tax (8%):     $960.00", fill=(65, 65, 65), font=font)
    draw.text((660, 740), "Total:     $12,960.00", fill=(25, 25, 25), font=big_font)

    rng = random.Random(42)
    pixels = img.load()
    for _ in range(18000):
        x = rng.randint(0, img.width - 1)
        y = rng.randint(0, img.height - 1)
        delta = rng.randint(-30, 15)
        r, g, b = pixels[x, y]
        pixels[x, y] = (
            max(0, min(255, r + delta)),
            max(0, min(255, g + delta)),
            max(0, min(255, b + delta)),
        )

    rotated = img.rotate(-2.5, expand=False, fillcolor=(238, 236, 230))
    buf = BytesIO()
    rotated.convert("L").save(buf, format="JPEG", quality=62)
    buf.seek(0)

    c = canvas.Canvas(str(path), pagesize=letter)
    w, h = letter
    c.drawImage(ImageReader(buf), 0, 0, width=w, height=h)
    c.showPage()
    c.save()


def write_csvs() -> None:
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)

    with (SAMPLE_DIR / "vendors.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["name", "tax_id", "email", "status", "payment_terms_days", "is_synthetic", "aliases"])
        writer.writerows([
            ["Apex Cloud Infrastructure Inc.", "US-94-3829104", "billing@apexcloud-synthetic.example", "ACTIVE", 30, True, "Apex Cloud|ACI Cloud Services"],
            ["Northstar Office Supplies LLC", "US-71-8841209", "ar@northstarsupplies-synthetic.example", "ACTIVE", 30, True, "North Star Office Supplies"],
            ["Meridian Data Analytics Corp", "US-52-1904432", "invoices@meridiandata-synthetic.example", "ACTIVE", 45, True, "Meridian Analytics"],
            ["Summit Logistics Partners Ltd", "US-33-6012948", "finance@summitlogistics-synthetic.example", "ACTIVE", 30, True, ""],
            ["Legacy Hardware Systems Inc", "US-19-4402811", "accounts@legacyhw-synthetic.example", "SUSPENDED", 30, True, ""],
        ])

    with (SAMPLE_DIR / "purchase_orders.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["po_number", "vendor_name", "description", "currency", "total_amount", "invoiced_amount", "status", "is_synthetic", "tax_rate"])
        writer.writerows([
            ["PO-2026-1001", "Apex Cloud Infrastructure Inc.", "Annual Enterprise Cloud Hosting & Managed Kubernetes Cluster (Synthetic)", "USD", 100000.00, 0.00, "OPEN", True, ""],
            ["PO-2026-1002", "Northstar Office Supplies LLC", "Q1 Ergonomic Workstations & Office Equipment (Synthetic)", "USD", 25000.00, 0.00, "OPEN", True, 8],
            ["PO-2026-1003", "Meridian Data Analytics Corp", "Enterprise BI Data Pipeline Implementation & Advisory (Synthetic)", "USD", 60000.00, 0.00, "OPEN", True, 8],
            ["PO-2026-1004", "Summit Logistics Partners Ltd", "Regional Freight & Cold-Chain Distribution Services (Synthetic)", "USD", 15000.00, 15000.00, "CLOSED", True, 8],
            ["PO-2026-1005", "Summit Logistics Partners Ltd", "Warehouse Handling & Last-Mile Delivery (Synthetic)", "USD", 10000.00, 0.00, "OPEN", True, 0],
        ])

    with (SAMPLE_DIR / "expected_scenarios.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["filename", "scenario", "expected_decision_after_rules", "notes"])
        writer.writerows([
            ["01_valid_invoice.pdf", "Valid invoice", "APPROVE", "Run first against fresh DB (PO-2026-1003)"],
            ["02_duplicate_invoice.pdf", "Exact duplicate", "REJECT", "Run after 01 (same vendor and INV-2026-0042)"],
            ["03_near_duplicate_invoice.pdf", "Near-duplicate", "HOLD", "INV 2026 42 normalizes to INV-2026-42; held for review"],
            ["04_missing_invoice_number.pdf", "Missing invoice number", "HOLD", "Generates MISSING_INFORMATION_REQUEST draft"],
            ["05_unknown_vendor.pdf", "Unknown vendor", "REJECT", "Vendor absent from approved master list"],
            ["06_invalid_tax.pdf", "Invalid tax calculation", "HOLD", "8% on $5,000 is $400; invoice states $950"],
            ["07_exceeds_po_balance.pdf", "Exceeds PO balance", "REJECT", "$32,400 exceeds PO-2026-1002 ($25,000) by >10%"],
            ["08a_multi_po_inv1_30k.pdf", "Multi-invoice PO (1/3)", "APPROVE", "PO-2026-1001: $100k -> $70k remaining"],
            ["08b_multi_po_inv2_40k.pdf", "Multi-invoice PO (2/3)", "APPROVE", "PO-2026-1001: $70k -> $30k remaining"],
            ["08c_multi_po_inv3_50k.pdf", "Multi-invoice PO (3/3)", "HOLD", "Split billing: $50k > $30k remaining"],
            ["09_scanned_invoice.pdf", "Scanned skewed PDF, no invoice number, implied PO", "HOLD", "Nulls not guessed; PO-2026-1003 suggested; vendor email drafted"],
            ["10_tax_rate_mismatch.pdf", "Tax rate differs from PO", "HOLD", "18% charged, PO says 8%"],
            ["11_over_po_tolerance.pdf", "2.3% over PO", "HOLD", "Manager review band"],
        ])


def main() -> None:
    PDF_DIR.mkdir(parents=True, exist_ok=True)

    draw_invoice_pdf(
        PDF_DIR / "01_valid_invoice.pdf",
        vendor_name="Meridian Data Analytics Corp",
        vendor_tax_id="US-52-1904432",
        invoice_number="INV-2026-0042",
        invoice_date="2026-03-15",
        po_number="PO-2026-1003",
        currency="USD",
        lines=[("BI Data Pipeline Architecture (Synthetic)", 1, 10000.00, 10000.00)],
        subtotal=10000.00,
        tax_rate=8.0,
        tax_amount=800.00,
        total_amount=10800.00,
        extra_note="Valid baseline synthetic invoice.",
    )

    draw_invoice_pdf(
        PDF_DIR / "02_duplicate_invoice.pdf",
        vendor_name="Meridian Data Analytics Corp",
        vendor_tax_id="US-52-1904432",
        invoice_number="INV-2026-0042",
        invoice_date="2026-03-15",
        po_number="PO-2026-1003",
        currency="USD",
        lines=[("BI Data Pipeline Architecture (Synthetic)", 1, 10000.00, 10000.00)],
        subtotal=10000.00,
        tax_rate=8.0,
        tax_amount=800.00,
        total_amount=10800.00,
        extra_note="Resubmitted copy matching invoice #1 (synthetic duplicate).",
    )

    draw_invoice_pdf(
        PDF_DIR / "03_near_duplicate_invoice.pdf",
        vendor_name="Meridian Data Analytics Corp",
        vendor_tax_id="US-52-1904432",
        invoice_number="INV 2026 42",
        invoice_date="2026-03-16",
        po_number="PO-2026-1003",
        currency="USD",
        lines=[("BI Data Pipeline Architecture (Synthetic)", 1, 10000.00, 10000.00)],
        subtotal=10000.00,
        tax_rate=8.0,
        tax_amount=800.00,
        total_amount=10800.00,
        extra_note="Alternate spacing/zero-padding format (synthetic near-duplicate).",
    )

    draw_invoice_pdf(
        PDF_DIR / "04_missing_invoice_number.pdf",
        vendor_name="Meridian Data Analytics Corp",
        vendor_tax_id="US-52-1904432",
        invoice_number=None,
        invoice_date="2026-03-25",
        po_number="PO-2026-1003",
        currency="USD",
        lines=[("ETL Connector Advisory (Synthetic)", 1, 5000.00, 5000.00)],
        subtotal=5000.00,
        tax_rate=8.0,
        tax_amount=400.00,
        total_amount=5400.00,
        extra_note="Invoice number intentionally omitted (synthetic test).",
    )

    draw_invoice_pdf(
        PDF_DIR / "05_unknown_vendor.pdf",
        vendor_name="Shadow Consulting Group LLC",
        vendor_tax_id="US-00-1122334",
        invoice_number="INV-9901",
        invoice_date="2026-03-12",
        po_number=None,
        currency="USD",
        lines=[("Uncontracted Advisory Services (Synthetic)", 1, 5000.00, 5000.00)],
        subtotal=5000.00,
        tax_rate=0.0,
        tax_amount=0.00,
        total_amount=5000.00,
        extra_note="Vendor not in approved vendor master table.",
    )

    draw_invoice_pdf(
        PDF_DIR / "06_invalid_tax.pdf",
        vendor_name="Northstar Office Supplies LLC",
        vendor_tax_id="US-71-8841209",
        invoice_number="INV-2026-0088",
        invoice_date="2026-03-14",
        po_number="PO-2026-1002",
        currency="USD",
        lines=[("Ergonomic Desk Chairs (Synthetic)", 10, 500.00, 5000.00)],
        subtotal=5000.00,
        tax_rate=8.0,
        tax_amount=950.00,
        total_amount=5950.00,
        extra_note="Stated tax exceeds 8% of subtotal (synthetic arithmetic fault).",
    )

    draw_invoice_pdf(
        PDF_DIR / "07_exceeds_po_balance.pdf",
        vendor_name="Northstar Office Supplies LLC",
        vendor_tax_id="US-71-8841209",
        invoice_number="INV-2026-0095",
        invoice_date="2026-03-28",
        po_number="PO-2026-1002",
        currency="USD",
        lines=[("Modular Workstation Bundle (Synthetic)", 6, 5000.00, 30000.00)],
        subtotal=30000.00,
        tax_rate=8.0,
        tax_amount=2400.00,
        total_amount=32400.00,
        extra_note="Exceeds PO-2026-1002 total limit of USD 25,000.",
    )

    draw_invoice_pdf(
        PDF_DIR / "08a_multi_po_inv1_30k.pdf",
        vendor_name="Apex Cloud Infrastructure Inc.",
        vendor_tax_id="US-94-3829104",
        invoice_number="INV-PO1-001",
        invoice_date="2026-04-01",
        po_number="PO-2026-1001",
        currency="USD",
        lines=[("Cloud Hosting Milestone 1 (Synthetic)", 1, 30000.00, 30000.00)],
        subtotal=30000.00,
        tax_rate=0.0,
        tax_amount=0.00,
        total_amount=30000.00,
        extra_note="Sequential draw 1 of 3 against PO-2026-1001 ($100,000).",
    )

    draw_invoice_pdf(
        PDF_DIR / "08b_multi_po_inv2_40k.pdf",
        vendor_name="Apex Cloud Infrastructure Inc.",
        vendor_tax_id="US-94-3829104",
        invoice_number="INV-PO1-002",
        invoice_date="2026-05-01",
        po_number="PO-2026-1001",
        currency="USD",
        lines=[("Cloud Hosting Milestone 2 (Synthetic)", 1, 40000.00, 40000.00)],
        subtotal=40000.00,
        tax_rate=0.0,
        tax_amount=0.00,
        total_amount=40000.00,
        extra_note="Sequential draw 2 of 3 against PO-2026-1001 ($100,000).",
    )

    draw_invoice_pdf(
        PDF_DIR / "08c_multi_po_inv3_50k.pdf",
        vendor_name="Apex Cloud Infrastructure Inc.",
        vendor_tax_id="US-94-3829104",
        invoice_number="INV-PO1-003",
        invoice_date="2026-06-01",
        po_number="PO-2026-1001",
        currency="USD",
        lines=[("Cloud Hosting Milestone 3 (Synthetic)", 1, 50000.00, 50000.00)],
        subtotal=50000.00,
        tax_rate=0.0,
        tax_amount=0.00,
        total_amount=50000.00,
        extra_note="Sequential draw 3 of 3 against PO-2026-1001 (leaves $30k vs $50k).",
    )

    draw_scanned_invoice_pdf(PDF_DIR / "09_scanned_invoice.pdf")

    draw_invoice_pdf(
        PDF_DIR / "10_tax_rate_mismatch.pdf",
        vendor_name="Meridian Data Analytics Corp",
        vendor_tax_id="US-52-1904432",
        invoice_number="INV-2026-0402",
        invoice_date="2026-08-05",
        po_number="PO-2026-1003",
        currency="USD",
        lines=[("Data Pipeline Advisory (Synthetic)", 1, 5000.00, 5000.00)],
        subtotal=5000.00,
        tax_rate=18.0,
        tax_amount=900.00,
        total_amount=5900.00,
        extra_note="Arithmetic is correct but the PO agreed a different tax rate.",
    )

    draw_invoice_pdf(
        PDF_DIR / "11_over_po_tolerance.pdf",
        vendor_name="Summit Logistics Partners Ltd",
        vendor_tax_id="US-33-6012948",
        invoice_number="INV-SLP-7001",
        invoice_date="2026-08-12",
        po_number="PO-2026-1005",
        currency="USD",
        lines=[("Warehouse Handling and Delivery (Synthetic)", 1, 10230.00, 10230.00)],
        subtotal=10230.00,
        tax_rate=0.0,
        tax_amount=0.00,
        total_amount=10230.00,
        extra_note="2.3% above the PO amount.",
    )
    write_csvs()
    print(f"Generated 13 synthetic PDFs in {PDF_DIR} and 3 CSV files in {SAMPLE_DIR}.")


if __name__ == "__main__":
    main()
