"""Interface comum, estruturas de resultado e helpers base para parsers."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from src.etl.adapters import CostCenterCatalog, adapt_raw_receipt
from src.models import PaymentReceipt

DiscardReason = Literal["total_row", "empty", "no_protocol", "malformed_row"]
FormatName = Literal["txt", "xml", "excel"]


def _default_discards() -> dict[DiscardReason, int]:
    """Inicializa o dicionário padrão de contagem de descartes por motivo."""
    return {
        "total_row": 0,
        "empty": 0,
        "no_protocol": 0,
        "malformed_row": 0,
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
    file_errors: list[dict[str, str]] = field(default_factory=list)

    def add_receipt(self, receipt: PaymentReceipt) -> None:
        """Registra um comprovante válido incrementando o total lido."""
        self.read_count += 1
        self.receipts.append(receipt)

    def add_discard(self, reason: DiscardReason) -> None:
        """Registra uma linha descartada incrementando o total lido."""
        self.read_count += 1
        self.discarded_by_reason[reason] += 1

    def emit_raw(
        self,
        raw: dict[str, Any],
        *,
        catalog: CostCenterCatalog | None,
    ) -> None:
        """Adapta um dicionário bruto em PaymentReceipt ou descarta por no_protocol."""
        receipt = adapt_raw_receipt(raw, catalog=catalog)
        if receipt is None:
            self.add_discard("no_protocol")
        else:
            self.add_receipt(receipt)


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
