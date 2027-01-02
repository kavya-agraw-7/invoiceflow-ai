import json
from pathlib import Path
import sys
from typing import Any, Callable, Dict
from unittest.mock import MagicMock, patch

import pytest
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import ValidationError
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.schemas.extraction import (
    ExtractedNumberField,
    ExtractedStringField,
    InvoiceExtractionResult,
)
from app.services.extraction import ExtractionError, GeminiInvoiceExtractor


def _write_pdf(
    path: Path,
    text: str = "Synthetic Test Invoice - INV-2026-0500 - USD 10,800.00",
    pages: int = 1,
) -> Path:
    c = canvas.Canvas(str(path))
    for i in range(pages):
        c.drawString(72, 720, f"{text} (page {i + 1})")
        c.showPage()
    c.save()
    return path


def _make_api_error(status_code: int, message: str) -> genai_errors.APIError:
    return genai_errors.APIError(
        code=status_code,
        response_json={
            "error": {
                "code": status_code,
                "message": message,
                "status": "ERROR",
            }
        },
    )


def _valid_payload() -> Dict[str, Any]:
    return {
        "invoice_number": {
            "value": "INV-2026-0500",
            "confidence": "HIGH",
            "evidence": "Invoice #: INV-2026-0500",
            "needs_review": False,
        },
        "invoice_date": {
            "value": "2026-12-01",
            "confidence": "HIGH",
            "evidence": "Date: 2026-12-01",
            "needs_review": False,
        },
        "vendor_name": {
            "value": "Apex Cloud Infrastructure Inc.",
            "confidence": "HIGH",
            "evidence": "From: Apex Cloud Infrastructure Inc.",
            "needs_review": False,
        },
        "vendor_tax_id": {
            "value": "US-94-3829104",
            "confidence": "HIGH",
            "evidence": "Tax ID: US-94-3829104",
            "needs_review": False,
        },
        "purchase_order_number": {
            "value": "PO-2026-1001",
            "confidence": "HIGH",
            "evidence": "PO: PO-2026-1001",
            "needs_review": False,
        },
        "currency": {
            "value": "USD",
            "confidence": "HIGH",
            "evidence": "Currency: USD",
            "needs_review": False,
        },
        "line_items": [
            {
                "description": "Cloud Compute Credits (Synthetic)",
                "quantity": 2.0,
                "unit_price": 5000.0,
                "line_total": 10000.0,
            }
        ],
        "subtotal": {
            "value": 10000.0,
            "confidence": "HIGH",
            "evidence": "Subtotal: $10,000.00",
            "needs_review": False,
        },
        "tax_amount": {
            "value": 800.0,
            "confidence": "HIGH",
            "evidence": "Tax (8%): $800.00",
            "needs_review": False,
        },
        "tax_rate": {
            "value": 8.0,
            "confidence": "HIGH",
            "evidence": "8%",
            "needs_review": False,
        },
        "total_amount": {
            "value": 10800.0,
            "confidence": "HIGH",
            "evidence": "Total: $10,800.00",
            "needs_review": False,
        },
        "extraction_notes": ["Mocked Gemini response for unit test."],
    }


@pytest.fixture(autouse=True)
def force_safe_offline_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "test_mode", True)
    monkeypatch.setattr(settings, "gemini_api_key", "")


@pytest.fixture
def make_pdf(tmp_path: Path) -> Callable[[str], Path]:
    def _create(filename: str) -> Path:
        return _write_pdf(tmp_path / filename)

    return _create


@pytest.fixture
def sample_pdf(make_pdf: Callable[[str], Path]) -> Path:
    return make_pdf("01_valid_invoice.pdf")


@patch("app.services.extraction.genai.Client")
def test_offline_valid_invoice_returns_schema_without_api_call(
    mock_client_cls: MagicMock, sample_pdf: Path
) -> None:
    extractor = GeminiInvoiceExtractor(api_key="", model="gemini-3.6-flash", test_mode=True)
    result = extractor.extract_from_pdf(sample_pdf)

    mock_client_cls.assert_not_called()
    assert extractor.last_model_used == "deterministic_fixture"
    assert isinstance(result, InvoiceExtractionResult)
    assert result.invoice_number.value == "INV-2026-0042"
    assert result.vendor_name.value == "Meridian Data Analytics Corp"
    assert result.purchase_order_number.value == "PO-2026-1003"
    assert result.currency.value == "USD"
    assert result.subtotal.value == 10000.00
    assert result.tax_amount.value == 800.00
    assert result.total_amount.value == 10800.00
    assert len(result.line_items) == 1


@patch("app.services.extraction.genai.Client")
def test_offline_missing_invoice_number_returns_null_and_flags_review(
    mock_client_cls: MagicMock, make_pdf: Callable[[str], Path]
) -> None:
    extractor = GeminiInvoiceExtractor(test_mode=True)
    result = extractor.extract_from_pdf(make_pdf("missing_inv_sample.pdf"))

    mock_client_cls.assert_not_called()
    assert result.invoice_number.value is None
    assert result.invoice_number.confidence == "MISSING"
    assert result.invoice_number.evidence is None
    assert result.invoice_number.needs_review is True


@patch("app.services.extraction.genai.Client")
def test_offline_scanned_invoice_flags_low_confidence_fields(
    mock_client_cls: MagicMock, make_pdf: Callable[[str], Path]
) -> None:
    extractor = GeminiInvoiceExtractor(test_mode=True)
    result = extractor.extract_from_pdf(make_pdf("scanned_blurry.pdf"))

    mock_client_cls.assert_not_called()
    assert result.invoice_number.value is None
    assert result.invoice_number.confidence == "MISSING"
    assert result.purchase_order_number.value is None
    assert result.invoice_number.needs_review is True
    assert result.vendor_tax_id.value is None
    assert result.vendor_tax_id.needs_review is True


@patch("app.services.extraction.genai.Client")
def test_offline_near_duplicate_fixtures_preserve_raw_format(
    mock_client_cls: MagicMock, make_pdf: Callable[[str], Path]
) -> None:
    extractor = GeminiInvoiceExtractor(test_mode=True)
    legacy = extractor.extract_from_pdf(make_pdf("near_dup_invoice.pdf"))
    sample_03 = extractor.extract_from_pdf(make_pdf("03_near_duplicate_invoice.pdf"))

    mock_client_cls.assert_not_called()
    assert legacy.invoice_number.value == "INV 42"
    assert sample_03.invoice_number.value == "INV 2026 42"


@patch("app.services.extraction.genai.Client")
def test_offline_unknown_vendor_and_invalid_tax_fixtures(
    mock_client_cls: MagicMock, make_pdf: Callable[[str], Path]
) -> None:
    extractor = GeminiInvoiceExtractor(test_mode=True)
    unknown = extractor.extract_from_pdf(make_pdf("unknown_vendor.pdf"))
    invalid_tax = extractor.extract_from_pdf(make_pdf("invalid_tax.pdf"))

    mock_client_cls.assert_not_called()
    assert unknown.vendor_name.value == "Shadow Consulting Group LLC"
    assert unknown.purchase_order_number.value is None
    assert invalid_tax.subtotal.value == 5000.00
    assert invalid_tax.tax_rate.value == 8.0
    assert invalid_tax.tax_amount.value == 950.00


def test_schema_allows_null_fields_and_empty_line_items() -> None:
    missing_str = ExtractedStringField(value=None, confidence="MISSING", evidence=None, needs_review=True)
    missing_num = ExtractedNumberField(value=None, confidence="MISSING", evidence=None, needs_review=True)
    result = InvoiceExtractionResult(
        invoice_number=missing_str,
        invoice_date=missing_str,
        vendor_name=missing_str,
        vendor_tax_id=missing_str,
        purchase_order_number=missing_str,
        currency=missing_str,
        subtotal=missing_num,
        tax_amount=missing_num,
        tax_rate=missing_num,
        total_amount=missing_num,
    )
    assert result.line_items == []
    assert result.extraction_notes == []


def test_schema_rejects_invalid_confidence_level() -> None:
    with pytest.raises(ValidationError):
        ExtractedStringField(value="INV-1", confidence="SURE", evidence="INV-1")  # type: ignore[arg-type]


def test_file_not_found_raises_extraction_error(tmp_path: Path) -> None:
    extractor = GeminiInvoiceExtractor(test_mode=True)
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(tmp_path / "does_not_exist.pdf")
    assert exc_info.value.code == "FILE_NOT_FOUND"
    assert exc_info.value.retryable is False


@patch("app.services.extraction.genai.Client")
def test_invalid_pdf_rejected_before_api_call(
    mock_client_cls: MagicMock, tmp_path: Path
) -> None:
    bad_file = tmp_path / "not_a_pdf.pdf"
    bad_file.write_text("plain text, not a PDF", encoding="utf-8")

    extractor = GeminiInvoiceExtractor(
        api_key="test-key", model="gemini-3.6-flash", fallback_models=[], test_mode=False
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(bad_file)

    mock_client_cls.assert_not_called()
    assert exc_info.value.code == "INVALID_PDF"


@patch("app.services.extraction.genai.Client")
def test_corrupt_pdf_rejected_before_api_call(
    mock_client_cls: MagicMock, tmp_path: Path
) -> None:
    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.4\nnot valid pdf structure at all")

    extractor = GeminiInvoiceExtractor(
        api_key="test-key", model="gemini-3.6-flash", fallback_models=[], test_mode=False
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(corrupt)

    mock_client_cls.assert_not_called()
    assert exc_info.value.code == "CORRUPT_PDF"


@patch("app.services.extraction.genai.Client")
def test_encrypted_pdf_rejected_before_api_call(
    mock_client_cls: MagicMock, tmp_path: Path
) -> None:
    plain = _write_pdf(tmp_path / "plain.pdf")
    encrypted = tmp_path / "encrypted.pdf"
    writer = PdfWriter()
    for page in PdfReader(str(plain)).pages:
        writer.add_page(page)
    writer.encrypt("secret")
    with encrypted.open("wb") as f:
        writer.write(f)

    extractor = GeminiInvoiceExtractor(
        api_key="test-key", model="gemini-3.6-flash", fallback_models=[], test_mode=False
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(encrypted)

    mock_client_cls.assert_not_called()
    assert exc_info.value.code == "ENCRYPTED_PDF"


@patch("app.services.extraction.genai.Client")
def test_pdf_exceeding_page_limit_rejected(
    mock_client_cls: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "max_pdf_pages", 1)
    two_page = _write_pdf(tmp_path / "long.pdf", pages=2)

    extractor = GeminiInvoiceExtractor(
        api_key="test-key", model="gemini-3.6-flash", fallback_models=[], test_mode=False
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(two_page)

    mock_client_cls.assert_not_called()
    assert exc_info.value.code == "PDF_TOO_LONG"


@pytest.mark.parametrize("bad_key", ["", "   ", "your_gemini_api_key_here"])
@patch("app.services.extraction.genai.Client")
def test_missing_or_placeholder_api_key_raises_invalid_api_key(
    mock_client_cls: MagicMock, bad_key: str, sample_pdf: Path
) -> None:
    extractor = GeminiInvoiceExtractor(
        api_key=bad_key, model="gemini-3.6-flash", fallback_models=[], test_mode=False
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(sample_pdf)

    mock_client_cls.assert_not_called()
    assert exc_info.value.code == "INVALID_API_KEY"
    assert exc_info.value.retryable is False


@patch("app.services.extraction.genai.Client")
def test_live_gemini_success_parses_structured_json(
    mock_client_cls: MagicMock, sample_pdf: Path
) -> None:
    mock_response = MagicMock()
    mock_response.text = json.dumps(_valid_payload())
    mock_generate = mock_client_cls.return_value.models.generate_content
    mock_generate.return_value = mock_response

    extractor = GeminiInvoiceExtractor(
        api_key="test-key",
        model="gemini-3.6-flash",
        fallback_models=[],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    result = extractor.extract_from_pdf(sample_pdf)

    assert result.invoice_number.value == "INV-2026-0500"
    assert result.total_amount.value == 10800.0
    assert extractor.last_model_used == "gemini-3.6-flash"
    mock_client_cls.assert_called_once_with(
        api_key="test-key",
        http_options=types.HttpOptions(timeout=60000),
    )
    call_kwargs = mock_generate.call_args.kwargs
    assert call_kwargs["model"] == "gemini-3.6-flash"
    assert isinstance(call_kwargs["contents"][0], types.Part)
    assert call_kwargs["config"].response_mime_type == "application/json"
    assert call_kwargs["config"].response_schema is InvoiceExtractionResult


@patch("app.services.extraction.genai.Client")
def test_markdown_fenced_json_is_parsed(
    mock_client_cls: MagicMock, sample_pdf: Path
) -> None:
    mock_response = MagicMock()
    mock_response.text = f"```json\n{json.dumps(_valid_payload())}\n```"
    mock_client_cls.return_value.models.generate_content.return_value = mock_response

    extractor = GeminiInvoiceExtractor(
        api_key="test-key",
        model="gemini-3.6-flash",
        fallback_models=[],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    result = extractor.extract_from_pdf(sample_pdf)
    assert result.invoice_number.value == "INV-2026-0500"


@patch("app.services.extraction.genai.Client")
def test_fallback_model_succeeds_after_503(
    mock_client_cls: MagicMock, sample_pdf: Path
) -> None:
    mock_response = MagicMock()
    mock_response.text = json.dumps(_valid_payload())
    mock_generate = mock_client_cls.return_value.models.generate_content
    mock_generate.side_effect = [
        _make_api_error(503, "High demand"),
        mock_response,
    ]

    extractor = GeminiInvoiceExtractor(
        api_key="test-key",
        model="gemini-3.6-flash",
        fallback_models=["gemini-3.5-flash"],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    result = extractor.extract_from_pdf(sample_pdf)

    assert extractor.last_model_used == "gemini-3.5-flash"
    assert mock_generate.call_count == 2
    assert mock_generate.call_args_list[0].kwargs["model"] == "gemini-3.6-flash"
    assert mock_generate.call_args_list[1].kwargs["model"] == "gemini-3.5-flash"
    assert any("fallback" in note.lower() for note in result.extraction_notes)


@pytest.mark.parametrize("status_code", [401, 403])
@patch("app.services.extraction.genai.Client")
def test_api_auth_errors_map_to_invalid_api_key(
    mock_client_cls: MagicMock, status_code: int, sample_pdf: Path
) -> None:
    mock_client_cls.return_value.models.generate_content.side_effect = _make_api_error(
        status_code, "API key not valid"
    )
    extractor = GeminiInvoiceExtractor(
        api_key="bad-key",
        model="gemini-3.6-flash",
        fallback_models=["gemini-3.5-flash"],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(sample_pdf)

    assert exc_info.value.code == "INVALID_API_KEY"
    assert exc_info.value.retryable is False
    assert mock_client_cls.return_value.models.generate_content.call_count == 1


@patch("app.services.extraction.genai.Client")
def test_quota_exhaustion_maps_to_retryable_error(
    mock_client_cls: MagicMock, sample_pdf: Path
) -> None:
    mock_client_cls.return_value.models.generate_content.side_effect = _make_api_error(
        429, "Quota exceeded: RESOURCE_EXHAUSTED"
    )
    extractor = GeminiInvoiceExtractor(
        api_key="test-key",
        model="gemini-3.6-flash",
        fallback_models=[],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(sample_pdf)

    assert exc_info.value.code == "QUOTA_EXCEEDED"
    assert exc_info.value.retryable is True


@patch("app.services.extraction.genai.Client")
def test_api_server_error_maps_to_provider_unavailable(
    mock_client_cls: MagicMock, sample_pdf: Path
) -> None:
    mock_client_cls.return_value.models.generate_content.side_effect = _make_api_error(
        503, "Service temporarily unavailable"
    )
    extractor = GeminiInvoiceExtractor(
        api_key="test-key",
        model="gemini-3.6-flash",
        fallback_models=[],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(sample_pdf)

    assert exc_info.value.code == "PROVIDER_UNAVAILABLE"
    assert exc_info.value.retryable is True


@patch("app.services.extraction.genai.Client")
def test_api_client_error_maps_to_non_retryable_api_error(
    mock_client_cls: MagicMock, sample_pdf: Path
) -> None:
    mock_client_cls.return_value.models.generate_content.side_effect = _make_api_error(
        400, "Invalid argument in request"
    )
    extractor = GeminiInvoiceExtractor(
        api_key="test-key",
        model="gemini-3.6-flash",
        fallback_models=[],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(sample_pdf)

    assert exc_info.value.code == "API_ERROR"
    assert exc_info.value.retryable is False


@pytest.mark.parametrize("raw_text", ["   ", "{not valid json", '{"invoice_number": "INV-1"}'])
@patch("app.services.extraction.genai.Client")
def test_malformed_json_responses_raise_extraction_error(
    mock_client_cls: MagicMock, raw_text: str, sample_pdf: Path
) -> None:
    mock_response = MagicMock()
    mock_response.text = raw_text
    mock_client_cls.return_value.models.generate_content.return_value = mock_response

    extractor = GeminiInvoiceExtractor(
        api_key="test-key",
        model="gemini-3.6-flash",
        fallback_models=[],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(sample_pdf)

    assert exc_info.value.code == "MALFORMED_JSON"
    assert exc_info.value.retryable is True


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionError("DNS lookup failed"),
        TimeoutError("Request timed out"),
        OSError("Network unreachable"),
    ],
)
@patch("app.services.extraction.genai.Client")
def test_network_failure_raises_retryable_error(
    mock_client_cls: MagicMock, exc: Exception, sample_pdf: Path
) -> None:
    mock_client_cls.return_value.models.generate_content.side_effect = exc
    extractor = GeminiInvoiceExtractor(
        api_key="test-key",
        model="gemini-3.6-flash",
        fallback_models=[],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(sample_pdf)

    assert exc_info.value.code == "NETWORK_ERROR"
    assert exc_info.value.retryable is True


@patch("app.services.extraction.genai.Client")
def test_unexpected_runtime_error_maps_to_extraction_failed(
    mock_client_cls: MagicMock, sample_pdf: Path
) -> None:
    mock_client_cls.return_value.models.generate_content.side_effect = RuntimeError("Unexpected SDK state")
    extractor = GeminiInvoiceExtractor(
        api_key="test-key",
        model="gemini-3.6-flash",
        fallback_models=[],
        retry_delay_sec=0.0,
        test_mode=False,
    )
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(sample_pdf)

    assert exc_info.value.code == "EXTRACTION_FAILED"
    assert exc_info.value.retryable is False


def test_test_mode_never_invents_data_for_unknown_pdf(make_pdf: Callable[[str], Path]) -> None:
    extractor = GeminiInvoiceExtractor(test_mode=True)
    with pytest.raises(ExtractionError) as exc_info:
        extractor.extract_from_pdf(make_pdf("someone_elses_invoice.pdf"))
    assert exc_info.value.code == "NO_TEST_FIXTURE"
