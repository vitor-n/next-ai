"""Adapter de borda (LGPD) e carregamento do catálogo de centros de custo."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl

from src.config import PROJECT_ROOT, settings
from src.etl.normalizer import (
    normalize_amount,
    normalize_beneficiary_name,
    normalize_cnpj,
    normalize_cost_center,
    normalize_masked_account,
    normalize_payment_date,
    normalize_protocol,
    normalize_version,
)
from src.models import PaymentReceipt


@dataclass(frozen=True, slots=True)
class CostCenterCatalog:
    """Catálogo de centros de custo válidos e lookup padrão por CNPJ de fornecedor."""

    valid_cost_centers: frozenset[str] = field(default_factory=frozenset)
    supplier_cc_lookup: Mapping[str, str] = field(default_factory=dict)


def _resolve_catalog_path(path: Path | str | None) -> Path:
    """Resolve o caminho do arquivo de centros de custo a partir da configuração."""
    if path is not None:
        return Path(path)
    configured = Path(str(settings.cost_centers_path))
    if configured.is_absolute():
        return configured
    return PROJECT_ROOT / configured


def load_cost_center_catalog(path: Path | str | None = None) -> CostCenterCatalog:
    """Carrega centros de custo válidos e vínculo fornecedor->CC via Polars."""
    excel_path = _resolve_catalog_path(path)
    sheets = pl.read_excel(
        excel_path,
        sheet_id=0,
        engine="calamine",
        infer_schema_length=0,
    )

    valid_codes: set[str] = set()
    cc_df = sheets.get("centros_de_custo")
    if cc_df is not None and "codigo" in cc_df.columns:
        for raw_code in cc_df.get_column("codigo").to_list():
            code, _ = normalize_cost_center(raw_code)
            if code is not None:
                valid_codes.add(code)

    lookup: dict[str, str] = {}
    sup_df = sheets.get("fornecedores")
    if sup_df is not None and {"cnpj", "centro_custo_padrao"}.issubset(sup_df.columns):
        rows = sup_df.select("cnpj", "centro_custo_padrao").iter_rows()
        for raw_cnpj, raw_cc in rows:
            cnpj, cnpj_flags = normalize_cnpj(raw_cnpj)
            cc, _ = normalize_cost_center(raw_cc)
            if cnpj is not None and not cnpj_flags and cc is not None:
                lookup[cnpj] = cc

    return CostCenterCatalog(
        valid_cost_centers=frozenset(valid_codes),
        supplier_cc_lookup=lookup,
    )


def _dedupe_flags(*flag_groups: Sequence[str]) -> list[str]:
    """Combina listas de flags mantendo a ordem de inserção sem duplicatas."""
    seen: set[str] = set()
    ordered: list[str] = []
    for group in flag_groups:
        for flag in group:
            if flag not in seen:
                seen.add(flag)
                ordered.append(flag)
    return ordered


def adapt_raw_receipt(
    raw: Mapping[str, Any],
    *,
    catalog: CostCenterCatalog | None = None,
) -> PaymentReceipt | None:
    """Converte dicionário bruto em PaymentReceipt mascarando conta na borda.

    Preserva registros sem protocolo quando há campos identificáveis, sinalizando
    `missing_protocol`. Retorna None apenas se não houver nenhum dado útil.
    """
    protocol = normalize_protocol(raw.get("protocol"))
    protocol_flags: list[str] = ["missing_protocol"] if protocol is None else []

    masked_account = normalize_masked_account(
        raw.get("account"),
        is_boleto=bool(raw.get("is_boleto", False)),
    )
    iso_date, date_flags = normalize_payment_date(raw.get("payment_date"))
    parsed_date = date.fromisoformat(iso_date) if iso_date is not None else None

    raw_amount: str | int | Decimal | None = raw.get("amount")
    amount, amount_flags = normalize_amount(
        raw_amount,
        in_cents=bool(raw.get("amount_in_cents", False)),
    )
    cnpj, cnpj_flags = normalize_cnpj(raw.get("cnpj"))
    beneficiary_name = normalize_beneficiary_name(raw.get("beneficiary_name"))

    if (
        protocol is None
        and parsed_date is None
        and amount is None
        and cnpj is None
        and beneficiary_name is None
    ):
        return None

    cost_center, cc_flags = normalize_cost_center(
        raw.get("cost_center"),
        cnpj=cnpj,
        supplier_cc_lookup=catalog.supplier_cc_lookup if catalog else None,
        valid_cost_centers=catalog.valid_cost_centers if catalog else None,
    )
    extra_flags: Sequence[str] = raw.get("extra_flags") or ()
    quality_flags = _dedupe_flags(
        extra_flags, protocol_flags, date_flags, amount_flags, cnpj_flags, cc_flags
    )

    return PaymentReceipt(
        protocol=protocol,
        payment_date=parsed_date,
        amount=amount,
        cnpj=cnpj,
        beneficiary_name=beneficiary_name,
        cost_center=cost_center,
        version=normalize_version(raw.get("version")),
        masked_account=masked_account,
        source_file=str(raw["source_file"]),
        quality_flags=quality_flags,
    )
