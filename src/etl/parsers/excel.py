"""Estratégia de parsing para planilhas Excel multi-abas via Polars/fastexcel."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import polars as pl

from src.config import settings
from src.etl.adapters import CostCenterCatalog
from src.etl.normalizer import normalize_protocol
from src.etl.parsers.base import FormatName, ParseResult, ParserStrategy

_EXCEL_HEADER_SCAN_LIMIT = 15
_EXCEL_COLUMN_ALIASES: dict[str, str] = {
    "protocolo": "protocol",
    "id": "protocol",
    "data": "payment_date",
    "data_pgto": "payment_date",
    "dt. pagamento": "payment_date",
    "dt pagamento": "payment_date",
    "valor": "amount",
    "vlr": "amount",
    "valor (r$)": "amount",
    "favorecido": "beneficiary_name",
    "razao_social": "beneficiary_name",
    "razão social": "beneficiary_name",
    "fornecedor": "beneficiary_name",
    "cnpj": "cnpj",
    "cnpj/cpf": "cnpj",
    "centro de custo": "cost_center",
    "cc": "cost_center",
    "c. custo": "cost_center",
    "centro_custo": "cost_center",
    "conta destino": "account",
    "destino": "account",
    "dados bancários": "account",
    "dados bancarios": "account",
    "conta_destino": "account",
    "via": "version",
    "emissão": "version",
    "emissao": "version",
}


def _locate_excel_header(
    rows: Sequence[tuple[Any, ...]],
) -> tuple[int | None, dict[str, int]]:
    """Localiza dinamicamente o índice da linha de cabeçalho e o mapa de colunas."""
    for row_idx, row in enumerate(rows[:_EXCEL_HEADER_SCAN_LIMIT]):
        col_map: dict[str, int] = {}
        for col_idx, cell in enumerate(row):
            if cell is None:
                continue
            normalized = " ".join(str(cell).strip().lower().split())
            if target := _EXCEL_COLUMN_ALIASES.get(normalized):
                col_map[target] = col_idx
        if "protocol" in col_map and len(col_map) >= 5:
            return row_idx, col_map
    return None, {}


def _is_excel_total_row(row: tuple[Any, ...], raw_protocol: Any) -> bool:
    """Identifica rodapés de totalização em planilhas sem descartar protocolos reais."""
    non_empty = [str(c).strip() for c in row if c is not None and str(c).strip()]
    if not non_empty or not non_empty[0].upper().startswith("TOTAL"):
        return False
    return normalize_protocol(str(raw_protocol) if raw_protocol else None) is None


def _cell_at(
    row: tuple[Any, ...],
    col_map: Mapping[str, int],
    field_name: str,
) -> Any:
    """Extrai o valor de uma célula mapeada pelo nome canônico do campo."""
    idx = col_map.get(field_name)
    return row[idx] if idx is not None and idx < len(row) else None


class ExcelParserStrategy(ParserStrategy):
    """Parser para planilhas Excel multi-abas via Polars (fastexcel/calamine)."""

    format_name: FormatName = "excel"

    def parse(
        self,
        path: Path,
        *,
        catalog: CostCenterCatalog | None = None,
    ) -> ParseResult:
        """Lê todas as abas válidas (pulando 'aux') e extrai comprovantes."""
        result = ParseResult(format_name=self.format_name)
        skip_sheets = {str(s).strip().lower() for s in settings.excel_skip_sheets}
        try:
            # No Polars, a engine baseada no pacote fastexcel é denominada "calamine".
            sheets = pl.read_excel(
                path,
                sheet_id=0,
                engine="calamine",
                infer_schema_length=0,
                has_header=False,
                drop_empty_rows=False,
                raise_if_empty=False,
            )
        except Exception as exc:
            result.file_errors.append({"file": path.name, "error": str(exc)})
            return result

        for sheet_name, df in sheets.items():
            if sheet_name.strip().lower() in skip_sheets or df.height == 0:
                continue
            self._parse_sheet(df, path.name, sheet_name, catalog, result)
        return result

    @staticmethod
    def _parse_sheet(
        df: pl.DataFrame,
        source_file: str,
        sheet_name: str,
        catalog: CostCenterCatalog | None,
        result: ParseResult,
    ) -> None:
        """Localiza cabeçalho da aba, ignora rodapés e adapta linhas de dados."""
        rows = df.rows()
        header_idx, col_map = _locate_excel_header(rows)
        if header_idx is None:
            result.file_errors.append(
                {
                    "file": f"{source_file}:{sheet_name}",
                    "error": "Header row not found in Excel sheet",
                }
            )
            return

        for offset, row in enumerate(rows[header_idx + 1 :], header_idx + 2):
            loc = f"{sheet_name}:R{offset}"
            if not any(cell is not None and str(cell).strip() for cell in row):
                result.add_discard("empty", source_file=source_file, location=loc)
                continue
            raw_proto = _cell_at(row, col_map, "protocol")
            if _is_excel_total_row(row, raw_proto):
                result.add_discard(
                    "total_row", source_file=source_file, location=loc, detail="TOTAL"
                )
                continue
            raw = {
                "protocol": raw_proto,
                "payment_date": _cell_at(row, col_map, "payment_date"),
                "amount": _cell_at(row, col_map, "amount"),
                "beneficiary_name": _cell_at(row, col_map, "beneficiary_name"),
                "cnpj": _cell_at(row, col_map, "cnpj"),
                "cost_center": _cell_at(row, col_map, "cost_center"),
                "account": _cell_at(row, col_map, "account"),
                "version": _cell_at(row, col_map, "version"),
                "source_file": source_file,
            }
            result.emit_raw(raw, catalog=catalog, location=loc)
