from decimal import Decimal
import os
from pathlib import Path
from typing import List, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "InvoiceFlow AI"
    app_version: str = "1.1.0"

    # Google Gemini AI Extraction (backend-only)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.6-flash"
    gemini_fallback_models: str = "gemini-3.5-flash-lite"
    max_pdf_pages: int = 15
    test_mode: bool = False
    extraction_cache_enabled: bool = True

    # Optional persistent volume directory (e.g., /data on Railway)
    data_dir: Optional[Path] = None

    # Persistence anchored to project root locally, or data_dir when deployed
    database_url: str = f"sqlite:///{(PROJECT_ROOT / 'invoiceflow.db').as_posix()}"
    upload_dir: Path = PROJECT_ROOT / "uploads"

    # Configurable Rules Engine Tolerances (demo assumptions)
    tolerance_approve_pct: Decimal = Decimal("2.0")
    tolerance_hold_pct: Decimal = Decimal("10.0")
    tax_rounding_tolerance: Decimal = Decimal("0.05")
    max_future_invoice_days: int = 7
    max_invoice_age_days: int = 730

    # Demo utility toggle (set false in shared environments)
    enable_demo_reset: bool = True

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    def model_post_init(self, __context: object) -> None:
        resolved_data_dir = self.data_dir
        if resolved_data_dir is None:
            env_vol = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
            if env_vol:
                resolved_data_dir = Path(env_vol)

        if resolved_data_dir is not None:
            base = Path(resolved_data_dir)
            if "database_url" not in self.model_fields_set:
                self.database_url = f"sqlite:///{(base / 'invoiceflow.db').as_posix()}"
            if "upload_dir" not in self.model_fields_set:
                self.upload_dir = base / "uploads"

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def fallback_model_list(self) -> List[str]:
        return [m.strip() for m in self.gemini_fallback_models.split(",") if m.strip()]


settings = Settings()