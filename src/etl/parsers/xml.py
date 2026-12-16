"""Estratégia de parsing, sanitização e fallback por bloco para XML."""

import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from src.etl.adapters import CostCenterCatalog
from src.etl.parsers.base import (
    FormatName,
    ParseResult,
    ParserStrategy,
    decode_text_bytes,
)

_UNESCAPED_AMP_RE = re.compile(r"&(?!(?:amp|lt|gt|apos|quot|#\d+|#x[0-9a-fA-F]+);)")
_UNCLOSED_CC_RE = re.compile(r"(<CC>[^<]*)(<Conta\b)")
_XML_BLOCK_RE = re.compile(
    r"<(Registro|pagamento)\b[^>]*?>(?:(?!</?\1\b).)*?</\1>",
    re.DOTALL,
)
_XML_OPEN_RECORD_RE = re.compile(r"<(?:Registro|pagamento)\b")


def _sanitize_xml_text(text: str) -> str:
    """Escapa '&' soltos e fecha tags '<CC>' abertas imediatamente antes de '<Conta'."""
    escaped = _UNESCAPED_AMP_RE.sub("&amp;", text)
    return _UNCLOSED_CC_RE.sub(r"\1</CC>\2", escaped)


def _extract_account_or_boleto(
    conta_el: ET.Element | None,
    boleto_el: ET.Element | None,
    keys: tuple[str, str, str],
) -> tuple[str | None, bool]:
    """Extrai conta bancária ou código de barras a partir das subtags XML."""
    if conta_el is not None:
        k_bank, k_branch, k_acc = keys
        bank = conta_el.attrib.get(k_bank, "")
        branch = conta_el.attrib.get(k_branch, "")
        acc = conta_el.attrib.get(k_acc, "")
        return f"{bank}/{branch}/{acc}", False
    if boleto_el is not None and (boleto_el.text or "").strip():
        return boleto_el.text, True
    return None, False


def _extract_xml_v1(
    element: ET.Element,
    source_file: str,
    extra_flags: Sequence[str],
) -> dict[str, Any]:
    """Extrai dicionário bruto de um nó XML v1 (<pagamento>)."""
    fav = element.find("favorecido")
    account, is_boleto = _extract_account_or_boleto(
        element.find("contaDestino"),
        element.find("codigoBarras"),
        ("banco", "agencia", "conta"),
    )
    return {
        "protocol": element.findtext("protocolo"),
        "payment_date": element.findtext("dataPagamento"),
        "amount": element.findtext("valor"),
        "beneficiary_name": fav.findtext("nome") if fav is not None else None,
        "cnpj": fav.findtext("cnpj") if fav is not None else None,
        "cost_center": element.findtext("centroCusto"),
        "account": account,
        "is_boleto": is_boleto,
        "version": 2 if element.find("segundaVia") is not None else 1,
        "source_file": source_file,
        "extra_flags": extra_flags,
    }


def _extract_xml_v2(
    element: ET.Element,
    source_file: str,
    extra_flags: Sequence[str],
) -> dict[str, Any]:
    """Extrai dicionário bruto de um nó XML v2 (<Registro>)."""
    fav = element.find("Fav")
    account, is_boleto = _extract_account_or_boleto(
        element.find("Conta"),
        element.find("CodBarras"),
        ("b", "a", "c"),
    )
    return {
        "protocol": element.attrib.get("protocolo"),
        "payment_date": element.attrib.get("data"),
        "amount": element.attrib.get("vlr"),
        "beneficiary_name": fav.text if fav is not None else None,
        "cnpj": fav.attrib.get("cnpj") if fav is not None else None,
        "cost_center": element.findtext("CC"),
        "account": account,
        "is_boleto": is_boleto,
        "version": element.attrib.get("via", "1"),
        "source_file": source_file,
        "extra_flags": extra_flags,
    }


class XmlParserStrategy(ParserStrategy):
    """Parser para arquivos XML v1 (<pagamento>) e v2 (<Registro>) com recuperação."""

    format_name: FormatName = "xml"

    def parse(
        self,
        path: Path,
        *,
        catalog: CostCenterCatalog | None = None,
    ) -> ParseResult:
        """Sanitiza XML e faz fallback para extração bloco a bloco em caso de erro."""
        result = ParseResult(format_name=self.format_name)
        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            result.file_errors.append({"file": path.name, "error": str(exc)})
            return result

        content, extra_flags = decode_text_bytes(raw_bytes)
        sanitized = _sanitize_xml_text(content)

        try:
            root = ET.fromstring(sanitized)
        except ET.ParseError as exc:
            self._parse_blocks_fallback(
                sanitized, path.name, extra_flags, catalog, result, exc
            )
            return result

        for idx, child in enumerate(root, 1):
            self._emit_element(
                child, path.name, f"node_{idx}", extra_flags, catalog, result
            )
        return result

    @staticmethod
    def _emit_element(
        element: ET.Element,
        source_file: str,
        location: str,
        extra_flags: Sequence[str],
        catalog: CostCenterCatalog | None,
        result: ParseResult,
    ) -> None:
        """Converte elemento <pagamento> ou <Registro> em comprovante sanitizado."""
        if element.tag == "pagamento":
            result.emit_raw(
                _extract_xml_v1(element, source_file, extra_flags),
                catalog=catalog,
                location=location,
            )
        elif element.tag == "Registro":
            result.emit_raw(
                _extract_xml_v2(element, source_file, extra_flags),
                catalog=catalog,
                location=location,
            )

    def _parse_blocks_fallback(
        self,
        sanitized: str,
        source_file: str,
        extra_flags: Sequence[str],
        catalog: CostCenterCatalog | None,
        result: ParseResult,
        parse_error: ET.ParseError,
    ) -> None:
        """Extrai blocos completos individualmente e contabiliza blocos corrompidos."""
        matches = list(_XML_BLOCK_RE.finditer(sanitized))
        if not matches and not _XML_OPEN_RECORD_RE.search(sanitized):
            result.file_errors.append({"file": source_file, "error": str(parse_error)})
            return

        cursor = 0
        for idx, match in enumerate(matches, 1):
            gap = sanitized[cursor : match.start()]
            for frag in _XML_OPEN_RECORD_RE.finditer(gap):
                result.add_discard(
                    "malformed_row",
                    source_file=source_file,
                    location=f"gap_before_block_{idx}",
                    detail=gap[frag.start() :],
                )
            cursor = match.end()
            block_str = match.group(0)
            try:
                element = ET.fromstring(block_str)
            except ET.ParseError:
                result.add_discard(
                    "malformed_row",
                    source_file=source_file,
                    location=f"block_{idx}",
                    detail=block_str,
                )
                continue
            self._emit_element(
                element, source_file, f"block_{idx}", extra_flags, catalog, result
            )

        tail = sanitized[cursor:]
        for frag in _XML_OPEN_RECORD_RE.finditer(tail):
            result.add_discard(
                "malformed_row",
                source_file=source_file,
                location="eof_truncated",
                detail=tail[frag.start() :],
            )
