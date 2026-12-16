"""Interface comum, estruturas de resultado e helpers base para parsers."""

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from src.config import settings
from src.etl.adapters import CostCenterCatalog, adapt_raw_receipt
from src.etl.normalizer import (
    normalize_beneficiary_name,
    normalize_masked_account,
    normalize_payment_date,
)
from src.models import PaymentReceipt

DiscardReason = Literal["total_row", "empty", "no_protocol", "malformed_row"]
FormatName = Literal["txt", "xml", "excel"]

_LOG_XML_BARCODE_RE = re.compile(
    r"<(codigoBarras|CodBarras)>[^<]*</\1>",
    re.IGNORECASE,
)
_LOG_XML_CONTA_RE = re.compile(
    r'(<(?:contaDestino|Conta)\b[^>]*?\b(?:conta|c)=")([^"]+)(")',
)
_LOG_XML_AGENCIA_RE = re.compile(
    r'(\b(?:agencia|a)=")([^"]+)(")',
)
_LOG_BOL_RE = re.compile(r"(?i)\bBOL:[0-9A-Za-z.-]+|\b\d{40,}\b")
_LOG_BANK_ACC_RE = re.compile(r"\b\d{3}/\d{3,5}/([0-9A-Za-z-]+)\b")


def sanitize_log_snippet(text: str, *, max_len: int = 160) -> str:
    """Mascara contas bancárias e códigos de barras em trechos destinados ao log."""
    cleaned = " ".join(text.split())
    cleaned = _LOG_XML_BARCODE_RE.sub(r"<\1>[BOLETO OMITIDO]</\1>", cleaned)
    cleaned = _LOG_BOL_RE.sub("[BOLETO OMITIDO]", cleaned)
    cleaned = _LOG_XML_AGENCIA_RE.sub(r"\1****\3", cleaned)

    def _mask_xml_conta(match: re.Match[str]) -> str:
        masked = normalize_masked_account(match.group(2)) or "****"
        return f"{match.group(1)}{masked}{match.group(3)}"

    cleaned = _LOG_XML_CONTA_RE.sub(_mask_xml_conta, cleaned)
    cleaned = _LOG_BANK_ACC_RE.sub(
        lambda m: normalize_masked_account(m.group(1)) or "****",
        cleaned,
    )
    return cleaned[:max_len]


def _default_discards() -> dict[DiscardReason, int]:
    """Inicializa o dicionário padrão de contagem de descartes por motivo."""
    return {
        "total_row": 0,
        "empty": 0,
        "no_protocol": 0,
        "malformed_row": 0,
    }


def _default_samples() -> dict[DiscardReason, list[dict[str, str]]]:
    """Inicializa o dicionário de amostras rastreáveis por motivo de descarte."""
    return {
        "total_row": [],
        "empty": [],
        "no_protocol": [],
        "malformed_row": [],
    }


@dataclass(slots=True)
class ParseResult:
    """Resultado consolidado do parsing de um arquivo de comprovantes."""

    format_name: FormatName
    receipts: list[PaymentReceipt] = field(default_factory=list)
    read_count: int = 0
    discarded_by_reason: dict[DiscardReason, int] = field(
        default_factory=_default_discards
    )
    discard_samples: dict[DiscardReason, list[dict[str, str]]] = field(
        default_factory=_default_samples
    )
    file_errors: list[dict[str, str]] = field(default_factory=list)

    def add_receipt(self, receipt: PaymentReceipt) -> None:
        """Registra um comprovante válido incrementando o total lido."""
        self.read_count += 1
        self.receipts.append(receipt)

    def add_discard(
        self,
        reason: DiscardReason,
        *,
        source_file: str = "",
        location: str = "",
        detail: str = "",
    ) -> None:
        """Registra uma linha descartada e armazena amostra rastreável sanitizada."""
        self.read_count += 1
        self.discarded_by_reason[reason] += 1
        bucket = self.discard_samples[reason]
        sample_cap = int(settings.log_sample_limit)
        if source_file and len(bucket) < sample_cap:
            bucket.append(
                {
                    "format": self.format_name,
                    "source_file": source_file,
                    "location": location,
                    "detail": sanitize_log_snippet(detail) if detail else reason,
                }
            )

    def emit_raw(
        self,
        raw: dict[str, Any],
        *,
        catalog: CostCenterCatalog | None,
        location: str = "",
    ) -> None:
        """Adapta um dicionário bruto em PaymentReceipt ou descarta por no_protocol."""
        receipt = adapt_raw_receipt(raw, catalog=catalog)
        if receipt is not None:
            self.add_receipt(receipt)
            return
        iso_date, _ = normalize_payment_date(raw.get("payment_date"))
        beneficiary = normalize_beneficiary_name(raw.get("beneficiary_name"))
        masked_acc = normalize_masked_account(
            raw.get("account"),
            is_boleto=bool(raw.get("is_boleto", False)),
        )
        summary = (
            f"date={iso_date}, beneficiary={beneficiary!r}, "
            f"masked_account={masked_acc!r}"
        )
        self.add_discard(
            "no_protocol",
            source_file=str(raw.get("source_file", "")),
            location=location,
            detail=summary,
        )


class ParserStrategy(ABC):
    """Interface base das estratégias de leitura de comprovantes por formato."""

    format_name: FormatName

    @abstractmethod
    def parse(
        self,
        path: Path,
        *,
        catalog: CostCenterCatalog | None = None,
    ) -> ParseResult:
        """Lê um arquivo bruto e retorna comprovantes adaptados e métricas."""


def decode_text_bytes(raw_bytes: bytes) -> tuple[str, tuple[str, ...]]:
    """Decodifica bytes UTF-8 com fallback para cp1252/latin-1 sinalizando flag."""
    try:
        return raw_bytes.decode("utf-8-sig"), ()
    except UnicodeDecodeError:
        try:
            return raw_bytes.decode("cp1252"), ("encoding_latin1",)
        except UnicodeDecodeError:
            return raw_bytes.decode("latin-1"), ("encoding_latin1",)
