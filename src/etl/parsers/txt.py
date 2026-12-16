"""Estratégia de parsing e recuperação de linhas para comprovantes em TXT."""

import re
from collections.abc import Sequence
from pathlib import Path

from src.etl.adapters import CostCenterCatalog
from src.etl.parsers.base import (
    FormatName,
    ParseResult,
    ParserStrategy,
    decode_text_bytes,
)

_FIXED_WIDTH_LEN = 103
_FIXED_WIDTH_MIN_RECOVERABLE_LEN = 35
_GLUED_PROTO_DATE_RE = re.compile(r"^(PAG-?\d{4}-?\d{6})(.+)$", re.IGNORECASE)
_GLUED_DATE_AMOUNT_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{2,4}|\d{1,2}-[a-zA-ZçÇ]{3}-\d{4}|\d{8})"
    r"((?:R\$\s*)?[+-]?\d[\d.,]*)$",
    re.IGNORECASE,
)
_GLUED_AMOUNT_NAME_RE = re.compile(
    r"^((?:R\$\s*)?[+-]?\d[\d.,]*[.,]\d{1,2})([A-Za-zÀ-ÿ].+)$",
    re.IGNORECASE,
)
_GLUED_NAME_CNPJ_RE = re.compile(
    r"^(.+?)(\d{2}\.[\dOo]{3}\.\d{3}/\s*\d{4}-\d{1,2}|\d{13,14})$"
)
_SPLITTERS = (
    (0, _GLUED_PROTO_DATE_RE),
    (1, _GLUED_DATE_AMOUNT_RE),
    (2, _GLUED_AMOUNT_NAME_RE),
    (3, _GLUED_NAME_CNPJ_RE),
)


def _is_total_line(stripped: str) -> bool:
    """Identifica linhas de rodapé de totalização nos layouts TXT."""
    return stripped.upper().startswith("TOTAL") or stripped.startswith("99999999")


def _is_semicolon_header(stripped: str) -> bool:
    """Identifica cabeçalho inicial ou repetido no layout delimitado por ';'."""
    return stripped.lower().startswith("protocolo;data;")


def _recover_semicolon_parts(parts: list[str]) -> list[str]:
    """Recupera colunas coladas por ausência de ';' entre campos adjacentes."""
    recovered = list(parts)
    changed = True
    while len(recovered) < 9 and changed:
        changed = False
        for idx, pattern in _SPLITTERS:
            if idx < len(recovered) and (match := pattern.fullmatch(recovered[idx])):
                recovered = [
                    *recovered[:idx],
                    match.group(1),
                    match.group(2),
                    *recovered[idx + 1 :],
                ]
                changed = True
                break
    return recovered


def _read_txt_lines(
    path: Path,
    result: ParseResult,
) -> tuple[list[str], tuple[str, ...]] | None:
    """Lê bytes do arquivo TXT, rejeita binários e decodifica o conteúdo."""
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        result.file_errors.append({"file": path.name, "error": str(exc)})
        return None
    if b"\x00" in raw_bytes:
        result.file_errors.append(
            {"file": path.name, "error": "Binary or null-byte content in TXT file"}
        )
        return None
    content, extra_flags = decode_text_bytes(raw_bytes)
    return content.splitlines(), extra_flags


class TxtParserStrategy(ParserStrategy):
    """Parser para arquivos TXT nos layouts ';', '|' e largura fixa (103 chars)."""

    format_name: FormatName = "txt"

    def parse(
        self,
        path: Path,
        *,
        catalog: CostCenterCatalog | None = None,
    ) -> ParseResult:
        """Detecta encoding e layout do TXT e converte linhas válidas."""
        result = ParseResult(format_name=self.format_name)
        loaded = _read_txt_lines(path, result)
        if loaded is None:
            return result

        lines, extra_flags = loaded
        first_non_empty = next((ln for ln in lines if ln.strip()), None)
        if first_non_empty is None:
            for idx in range(1, len(lines) + 1):
                result.add_discard(
                    "empty", source_file=path.name, location=f"L{idx}", detail="empty"
                )
            return result

        if ";" in first_non_empty:
            self._parse_semicolon(lines, path.name, extra_flags, catalog, result)
        elif "|" in first_non_empty:
            self._parse_pipe(lines, path.name, extra_flags, catalog, result)
        elif self._looks_like_fixed_width(first_non_empty):
            self._parse_fixed_width(lines, path.name, extra_flags, catalog, result)
        else:
            result.file_errors.append(
                {"file": path.name, "error": "Unrecognized TXT layout"}
            )
        return result

    @staticmethod
    def _looks_like_fixed_width(line: str) -> bool:
        """Verifica se a linha inicial corresponde ao layout posicional de 103 chars."""
        return len(line) == _FIXED_WIDTH_LEN or bool(re.match(r"^\d{8}", line))

    def _parse_semicolon(
        self,
        lines: Sequence[str],
        source_file: str,
        extra_flags: Sequence[str],
        catalog: CostCenterCatalog | None,
        result: ParseResult,
    ) -> None:
        """Processa linhas delimitadas por ';' recuperando separadores ausentes."""
        for idx, line in enumerate(lines, 1):
            loc = f"L{idx}"
            stripped = line.strip()
            if not stripped:
                result.add_discard("empty", source_file=source_file, location=loc)
                continue
            if _is_semicolon_header(stripped):
                continue
            if _is_total_line(stripped):
                result.add_discard(
                    "total_row", source_file=source_file, location=loc, detail=stripped
                )
                continue
            parts = line.split(";")
            if len(parts) != 9:
                parts = _recover_semicolon_parts(parts)
            if len(parts) != 9:
                result.add_discard(
                    "malformed_row",
                    source_file=source_file,
                    location=loc,
                    detail=f"cols={len(parts)}: {stripped}",
                )
                continue
            raw = {
                "protocol": parts[0],
                "payment_date": parts[1],
                "amount": parts[2],
                "beneficiary_name": parts[3],
                "cnpj": parts[4],
                "cost_center": parts[5],
                "account": parts[7],
                "version": parts[8],
                "source_file": source_file,
                "extra_flags": extra_flags,
            }
            result.emit_raw(raw, catalog=catalog, location=loc)

    def _parse_pipe(
        self,
        lines: Sequence[str],
        source_file: str,
        extra_flags: Sequence[str],
        catalog: CostCenterCatalog | None,
        result: ParseResult,
    ) -> None:
        """Processa linhas delimitadas por '|' tratando '||' pós-data."""
        for idx, line in enumerate(lines, 1):
            loc = f"L{idx}"
            stripped = line.strip()
            if not stripped:
                result.add_discard("empty", source_file=source_file, location=loc)
                continue
            if stripped.lower().startswith("data|favorecido|"):
                continue
            if _is_total_line(stripped):
                result.add_discard(
                    "total_row", source_file=source_file, location=loc, detail=stripped
                )
                continue
            parts = line.split("|")
            if len(parts) == 10 and not parts[1].strip():
                parts = [parts[0], *parts[2:]]
            if len(parts) != 9:
                result.add_discard(
                    "malformed_row",
                    source_file=source_file,
                    location=loc,
                    detail=f"cols={len(parts)}: {stripped}",
                )
                continue
            raw = {
                "payment_date": parts[0],
                "beneficiary_name": parts[1],
                "cnpj": parts[2],
                "amount": parts[3],
                "cost_center": parts[5],
                "protocol": parts[6],
                "version": parts[7],
                "account": parts[8],
                "source_file": source_file,
                "extra_flags": extra_flags,
            }
            result.emit_raw(raw, catalog=catalog, location=loc)

    def _parse_fixed_width(
        self,
        lines: Sequence[str],
        source_file: str,
        extra_flags: Sequence[str],
        catalog: CostCenterCatalog | None,
        result: ParseResult,
    ) -> None:
        """Processa linhas posicionais de 103 caracteres com valor em centavos."""
        for idx, line in enumerate(lines, 1):
            loc = f"L{idx}"
            stripped = line.strip()
            if not stripped:
                result.add_discard("empty", source_file=source_file, location=loc)
                continue
            if _is_total_line(stripped):
                result.add_discard(
                    "total_row", source_file=source_file, location=loc, detail=stripped
                )
                continue
            if (
                len(line) < _FIXED_WIDTH_MIN_RECOVERABLE_LEN
                or len(line) > _FIXED_WIDTH_LEN
            ):
                detail = (
                    f"truncated_fixed_width(len={len(line)}, "
                    f"date={line[:8]!r}, beneficiary={line[35:75].strip()!r})"
                )
                result.add_discard(
                    "malformed_row",
                    source_file=source_file,
                    location=loc,
                    detail=detail,
                )
                continue
            row_flags = list(extra_flags)
            if len(line) < _FIXED_WIDTH_LEN:
                row_flags.append("truncated_fixed_width")
                if len(line) < 75:
                    row_flags.append("truncated_beneficiary")
            raw = {
                "payment_date": line[0:8],
                "amount": line[8:21],
                "amount_in_cents": True,
                "cnpj": line[21:35],
                "beneficiary_name": line[35:75],
                "cost_center": line[75:85] if len(line) >= 85 else None,
                "protocol": line[85:99] if len(line) >= 99 else None,
                "version": line[102:103] if len(line) >= _FIXED_WIDTH_LEN else "1",
                "account": None,
                "source_file": source_file,
                "extra_flags": row_flags,
            }
            result.emit_raw(raw, catalog=catalog, location=loc)
