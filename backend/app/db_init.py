from decimal import Decimal
import sys

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import Base, SessionLocal, engine
from app.models import POStatus, PurchaseOrder, Vendor, VendorStatus
from app.utils.normalization import normalize_po_number, normalize_vendor_name


SYNTHETIC_VENDORS = [
    {
        "name": "Apex Cloud Infrastructure Inc.",
        "aliases": ["Apex Cloud", "ACI Cloud Services"],
        "tax_id": "US-94-3829104",
        "email": "billing@apexcloud-synthetic.example",
        "status": VendorStatus.ACTIVE,
        "payment_terms_days": 30,
    },
    {
        "name": "Northstar Office Supplies LLC",
        "aliases": ["North Star Office Supplies"],
        "tax_id": "US-71-8841209",
        "email": "ar@northstarsupplies-synthetic.example",
        "status": VendorStatus.ACTIVE,
        "payment_terms_days": 30,
    },
    {
        "name": "Meridian Data Analytics Corp",
        "aliases": ["Meridian Analytics"],
        "tax_id": "US-52-1904432",
        "email": "invoices@meridiandata-synthetic.example",
        "status": VendorStatus.ACTIVE,
        "payment_terms_days": 45,
    },
    {
        "name": "Summit Logistics Partners Ltd",
        "tax_id": "US-33-6012948",
        "email": "finance@summitlogistics-synthetic.example",
        "status": VendorStatus.ACTIVE,
        "payment_terms_days": 30,
    },
    {
        "name": "Legacy Hardware Systems Inc",
        "tax_id": "US-19-4402811",
        "email": "accounts@legacyhw-synthetic.example",
        "status": VendorStatus.SUSPENDED,
        "payment_terms_days": 30,
    },
]

SYNTHETIC_PURCHASE_ORDERS = [
    {
        "po_number": "PO-2026-1001",
        "tax_rate": None,  # mixed-rate cloud services: not fixed on the PO
        "vendor_name": "Apex Cloud Infrastructure Inc.",
        "description": "Annual Enterprise Cloud Hosting & Managed Kubernetes Cluster (Synthetic)",
        "currency": "USD",
        "total_amount": Decimal("100000.00"),
        "invoiced_amount": Decimal("0.00"),
        "status": POStatus.OPEN,
    },
    {
        "po_number": "PO-2026-1002",
        "tax_rate": Decimal("8.00"),
        "vendor_name": "Northstar Office Supplies LLC",
        "description": "Q1 Ergonomic Workstations & Office Equipment (Synthetic)",
        "currency": "USD",
        "total_amount": Decimal("25000.00"),
        "invoiced_amount": Decimal("0.00"),
        "status": POStatus.OPEN,
    },
    {
        "po_number": "PO-2026-1003",
        "tax_rate": Decimal("8.00"),
        "vendor_name": "Meridian Data Analytics Corp",
        "description": "Enterprise BI Data Pipeline Implementation & Advisory (Synthetic)",
        "currency": "USD",
        "total_amount": Decimal("60000.00"),
        "invoiced_amount": Decimal("0.00"),
        "status": POStatus.OPEN,
    },
    {
        "po_number": "PO-2026-1004",
        "tax_rate": Decimal("8.00"),
        "vendor_name": "Summit Logistics Partners Ltd",
        "description": "Regional Freight & Cold-Chain Distribution Services (Synthetic)",
        "currency": "USD",
        "total_amount": Decimal("15000.00"),
        "invoiced_amount": Decimal("15000.00"),
        "status": POStatus.CLOSED,
    },
    {
        "po_number": "PO-2026-1005",
        "tax_rate": Decimal("0.00"),
        "vendor_name": "Summit Logistics Partners Ltd",
        "description": "Warehouse Handling & Last-Mile Delivery (Synthetic)",
        "currency": "USD",
        "total_amount": Decimal("10000.00"),
        "invoiced_amount": Decimal("0.00"),
        "status": POStatus.OPEN,
    },
]


def _apply_sqlite_migrations() -> None:
    if not settings.database_url.startswith("sqlite"):
        return

    with engine.begin() as conn:
        cols = {
            row[1]
            for row in conn.execute(text("PRAGMA table_info(processing_runs)")).fetchall()
        }
        for table, column, ddl in (
            ("vendors", "aliases", "JSON"),
            ("purchase_orders", "tax_rate", "NUMERIC(6, 4)"),
        ):
            existing_cols = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            if column not in existing_cols:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))

        added_snapshot = False
        if "decision" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE processing_runs "
                    "ADD COLUMN decision VARCHAR(20) NOT NULL DEFAULT 'PENDING'"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_processing_runs_decision "
                    "ON processing_runs (decision)"
                )
            )
            added_snapshot = True
        if "decision_reason" not in cols:
            conn.execute(
                text("ALTER TABLE processing_runs ADD COLUMN decision_reason TEXT")
            )
        if "suggested_next_action" not in cols:
            conn.execute(
                text("ALTER TABLE processing_runs ADD COLUMN suggested_next_action TEXT")
            )

        if added_snapshot:
            conn.execute(
                text(
                    """
                    UPDATE processing_runs
                    SET decision = (SELECT decision FROM invoices WHERE invoices.id = processing_runs.invoice_id),
                        decision_reason = (SELECT decision_reason FROM invoices WHERE invoices.id = processing_runs.invoice_id),
                        suggested_next_action = (SELECT suggested_next_action FROM invoices WHERE invoices.id = processing_runs.invoice_id)
                    WHERE decision = 'PENDING'
                      AND status IN ('COMPLETED', 'FAILED')
                    """
                )
            )

    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_active_run_per_invoice "
                    "ON processing_runs (invoice_id) "
                    "WHERE status IN ('PENDING', 'RUNNING')"
                )
            )
    except (IntegrityError, OperationalError) as exc:
        print(
            f"[db_init] Warning: could not create uq_active_run_per_invoice index: {exc}",
            file=sys.stderr,
        )


def create_tables() -> None:
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=engine)
    _apply_sqlite_migrations()


def seed_synthetic_data(db: Session) -> dict:
    vendors_created = 0
    pos_created = 0
    vendor_map: dict[str, Vendor] = {}

    for v_data in SYNTHETIC_VENDORS:
        existing = db.execute(
            select(Vendor).where(Vendor.name == v_data["name"])
        ).scalar_one_or_none()
        if existing:
            if existing.aliases is None:
                existing.aliases = v_data.get("aliases")
            vendor_map[existing.name] = existing
            continue

        vendor = Vendor(
            name=v_data["name"],
            normalized_name=normalize_vendor_name(v_data["name"]) or v_data["name"].lower(),
            tax_id=v_data["tax_id"],
            aliases=v_data.get("aliases"),
            email=v_data["email"],
            status=v_data["status"],
            payment_terms_days=v_data["payment_terms_days"],
            is_synthetic=True,
        )
        db.add(vendor)
        db.flush()
        vendor_map[vendor.name] = vendor
        vendors_created += 1

    for po_data in SYNTHETIC_PURCHASE_ORDERS:
        norm_po = normalize_po_number(po_data["po_number"])
        existing_po = db.execute(
            select(PurchaseOrder).where(PurchaseOrder.po_number == norm_po)
        ).scalar_one_or_none()
        if existing_po:
            if existing_po.tax_rate is None:
                existing_po.tax_rate = po_data.get("tax_rate")
            continue

        vendor = vendor_map[po_data["vendor_name"]]
        po = PurchaseOrder(
            po_number=norm_po,
            vendor_id=vendor.id,
            description=po_data["description"],
            currency=po_data["currency"],
            total_amount=po_data["total_amount"],
            tax_rate=po_data.get("tax_rate"),
            invoiced_amount=po_data["invoiced_amount"],
            status=po_data["status"],
            version=1,
            is_synthetic=True,
        )
        db.add(po)
        pos_created += 1

    db.commit()
    return {"vendors_created": vendors_created, "purchase_orders_created": pos_created}


def init_db() -> dict:
    create_tables()
    with SessionLocal() as db:
        return seed_synthetic_data(db)


if __name__ == "__main__":
    summary = init_db()
    print(f"Database initialized successfully: {summary}")
