"""Subpacote de estratégias de parsing de comprovantes e Factory por extensão."""

from pathlib import Path

from src.etl.parsers.base import (
    DiscardReason,
    FormatName,
    ParseResult,
    ParserStrategy,
    decode_text_bytes,
    sanitize_log_snippet,
)
from src.etl.parsers.excel import ExcelParserStrategy
from src.etl.parsers.txt import TxtParserStrategy
from src.etl.parsers.xml import XmlParserStrategy

TxtParser = TxtParserStrategy
XmlParser = XmlParserStrategy
ExcelParser = ExcelParserStrategy


def get_parser(path: Path | str) -> ParserStrategy:
    """Factory que retorna a estratégia de parsing apropriada pela extensão."""
    suffix = Path(path).suffix.lower()
    if suffix == ".txt":
        return TxtParserStrategy()
    if suffix == ".xml":
        return XmlParserStrategy()
    if suffix in {".xlsx", ".xls"}:
        return ExcelParserStrategy()
    raise ValueError(f"Unsupported receipt file extension: {suffix!r}")


__all__ = [
    "DiscardReason",
    "ExcelParser",
    "ExcelParserStrategy",
    "FormatName",
    "ParseResult",
    "ParserStrategy",
    "TxtParser",
    "TxtParserStrategy",
    "XmlParser",
    "XmlParserStrategy",
    "decode_text_bytes",
    "get_parser",
    "sanitize_log_snippet",
]
