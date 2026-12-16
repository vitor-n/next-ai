"""Catálogo de centros de custo, fornecedores e solicitantes."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import polars as pl
from pydantic import BaseModel, ConfigDict

from src.config import PROJECT_ROOT, settings
from src.etl.normalizer import normalize_cnpj, normalize_cost_center
from src.requests.models import RequesterIdentity

_WHITESPACE_RE = re.compile(r"\s+")
_PARENS_RE = re.compile(r"\(([^)]+)\)")
_AREA_SPLIT_RE = re.compile(r"\s*(?:,|;|\be\b)\s*", re.IGNORECASE)


def _normalize_lookup_key(text: str | None) -> str:
    """Normaliza texto para busca case-insensitive e sem acentos."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text.strip())
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _WHITESPACE_RE.sub(" ", without_accents).casefold()


def _normalize_cc_key(raw_code: str | None) -> str | None:
    """Normaliza código de centro de custo com fallback seguro."""
    if raw_code is None:
        return None
    normalized, _ = normalize_cost_center(raw_code)
    if normalized is not None:
        return normalized
    cleaned = raw_code.strip().upper()
    return cleaned or None


def _parse_restricted_flag(raw_value: str | None) -> bool:
    """Interpreta coluna textual de restrição (ex.: 'não', 'sim (RH e Finanças)')."""
    if not raw_value:
        return False
    normalized = _normalize_lookup_key(raw_value)
    return normalized.startswith("sim") or normalized in {"true", "1"}


def _parse_allowed_areas(raw_value: str | None) -> tuple[str, ...]:
    """Extrai áreas permitidas da string de restrição (ex.: 'sim (RH e Finanças)')."""
    if not raw_value or not _parse_restricted_flag(raw_value):
        return ()
    match = _PARENS_RE.search(raw_value)
    if not match:
        return ()
    parts = [p.strip() for p in _AREA_SPLIT_RE.split(match.group(1)) if p.strip()]
    return tuple(parts)


class CostCenterRecord(BaseModel):
    """Registro oficial de centro de custo carregado do Excel."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    description: str
    owner_area: str
    restricted_raw: str
    is_restricted: bool
    allowed_areas: tuple[str, ...] = ()


class SupplierRecord(BaseModel):
    """Registro oficial de fornecedor e seu centro de custo padrão."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    legal_name: str
    cnpj: str
    default_cost_center: str


class PolicyCatalog:
    """Catálogo em memória dos cadastros oficiais de `centros_de_custo.xlsx`."""

    def __init__(
        self,
        cost_centers: list[CostCenterRecord],
        suppliers: list[SupplierRecord],
        requesters: list[RequesterIdentity],
        *,
        payroll_cost_center: str | None = None,
        payroll_allowed_areas: list[str] | None = None,
    ) -> None:
        """Indexa cadastros para consultas O(1) determinísticas."""
        raw_payroll_cc = payroll_cost_center or str(settings.payroll_cost_center)
        self._payroll_cc: str = _normalize_cc_key(raw_payroll_cc) or raw_payroll_cc
        self._payroll_allowed_areas: tuple[str, ...] = tuple(
            payroll_allowed_areas
            if payroll_allowed_areas is not None
            else list(settings.payroll_allowed_areas)
        )

        self._cost_centers: dict[str, CostCenterRecord] = {}
        for cc in cost_centers:
            key = _normalize_cc_key(cc.code)
            if key:
                self._cost_centers[key] = cc

        self._suppliers_by_cnpj: dict[str, SupplierRecord] = {}
        self._suppliers_by_name: dict[str, SupplierRecord] = {}
        for supplier in suppliers:
            if supplier.cnpj:
                self._suppliers_by_cnpj[supplier.cnpj] = supplier
            name_key = _normalize_lookup_key(supplier.legal_name)
            if name_key:
                self._suppliers_by_name[name_key] = supplier

        self._requesters_by_email: dict[str, RequesterIdentity] = {}
        self._requesters_by_slack_id: dict[str, RequesterIdentity] = {}
        self._requesters_by_name: dict[str, RequesterIdentity] = {}
        for requester in requesters:
            resolved = requester.model_copy(update={"is_resolved": True})
            if resolved.email:
                self._requesters_by_email[resolved.email] = resolved
            if resolved.slack_id:
                self._requesters_by_slack_id[resolved.slack_id] = resolved
            name_key = _normalize_lookup_key(resolved.name)
            if name_key:
                self._requesters_by_name[name_key] = resolved

    @classmethod
    def from_excel(cls, path: Path | str | None = None) -> PolicyCatalog:
        """Carrega as 3 abas oficiais de `centros_de_custo.xlsx` via Polars."""
        excel_path = (
            Path(path)
            if path is not None
            else PROJECT_ROOT / str(settings.cost_centers_path)
        )

        cc_df = pl.read_excel(excel_path, sheet_name="centros_de_custo")
        cost_centers = [
            CostCenterRecord(
                code=(
                    _normalize_cc_key(str(row["codigo"])) or str(row["codigo"]).strip()
                ),
                description=str(row["descricao"]).strip(),
                owner_area=str(row["area_dona"]).strip(),
                restricted_raw=str(row["restrito"]).strip(),
                is_restricted=_parse_restricted_flag(str(row["restrito"])),
                allowed_areas=_parse_allowed_areas(str(row["restrito"])),
            )
            for row in cc_df.iter_rows(named=True)
        ]

        suppliers_df = pl.read_excel(excel_path, sheet_name="fornecedores")
        suppliers: list[SupplierRecord] = []
        for row in suppliers_df.iter_rows(named=True):
            normalized_cnpj, _ = normalize_cnpj(str(row["cnpj"]))
            normalized_cc = _normalize_cc_key(str(row["centro_custo_padrao"]))
            suppliers.append(
                SupplierRecord(
                    legal_name=str(row["razao_social"]).strip(),
                    cnpj=normalized_cnpj or str(row["cnpj"]).strip(),
                    default_cost_center=normalized_cc
                    or str(row["centro_custo_padrao"]).strip(),
                )
            )

        requesters_df = pl.read_excel(excel_path, sheet_name="solicitantes")
        requesters = [
            RequesterIdentity(
                name=str(row["nome"]).strip(),
                email=str(row["email"]).strip(),
                slack_id=str(row["id_slack"]).strip(),
                area=str(row["area"]).strip(),
                is_resolved=True,
            )
            for row in requesters_df.iter_rows(named=True)
        ]

        return cls(
            cost_centers=cost_centers,
            suppliers=suppliers,
            requesters=requesters,
        )

    @property
    def cost_centers(self) -> dict[str, CostCenterRecord]:
        """Retorna mapa imutável de centros de custo indexados por código."""
        return dict(self._cost_centers)

    @property
    def suppliers(self) -> list[SupplierRecord]:
        """Retorna lista de fornecedores cadastrados."""
        return list(self._suppliers_by_cnpj.values())

    @property
    def requesters(self) -> list[RequesterIdentity]:
        """Retorna lista de solicitantes cadastrados."""
        return list(self._requesters_by_email.values())

    @property
    def payroll_allowed_areas(self) -> tuple[str, ...]:
        """Retorna áreas autorizadas para comprovantes de folha de pagamento."""
        return self._payroll_allowed_areas

    def area_dona(self, cost_center: str | None) -> str | None:
        """Retorna a área dona de um centro de custo, ou None se não cadastrado."""
        key = _normalize_cc_key(cost_center)
        if not key:
            return None
        record = self._cost_centers.get(key)
        return record.owner_area if record is not None else None

    def is_folha(self, cost_center: str | None) -> bool:
        """Indica se o centro de custo corresponde à folha de pagamento restrita."""
        key = _normalize_cc_key(cost_center)
        if not key:
            return False
        if key == self._payroll_cc:
            return True
        record = self._cost_centers.get(key)
        if record is None:
            return False
        return record.is_restricted and "folha" in _normalize_lookup_key(
            record.description
        )

    def cc_padrao_por_fornecedor(
        self,
        supplier: str | None = None,
        *,
        cnpj: str | None = None,
        razao_social: str | None = None,
    ) -> str | None:
        """Consulta o centro de custo padrão por CNPJ ou razão social."""
        cnpj_candidate = cnpj if cnpj is not None else supplier
        if cnpj_candidate:
            normalized_cnpj, _ = normalize_cnpj(cnpj_candidate)
            if normalized_cnpj and normalized_cnpj in self._suppliers_by_cnpj:
                return self._suppliers_by_cnpj[normalized_cnpj].default_cost_center

        name_candidate = razao_social if razao_social is not None else supplier
        if name_candidate:
            name_key = _normalize_lookup_key(name_candidate)
            if name_key in self._suppliers_by_name:
                return self._suppliers_by_name[name_key].default_cost_center

        return None

    def resolver_solicitante(
        self,
        *,
        email: str | None = None,
        slack_id: str | None = None,
        name: str | None = None,
        declared_area: str | None = None,
    ) -> RequesterIdentity:
        """Resolve autoritativamente a identidade e área do solicitante."""
        matched: RequesterIdentity | None = None

        if email:
            email_key = email.strip().lower()
            matched = self._requesters_by_email.get(email_key)

        if matched is None and slack_id:
            slack_key = slack_id.strip().upper()
            matched = self._requesters_by_slack_id.get(slack_key)

        if matched is None and name:
            name_key = _normalize_lookup_key(name)
            matched = self._requesters_by_name.get(name_key)

        cleaned_declared = (
            declared_area.strip() if declared_area and declared_area.strip() else None
        )

        if matched is not None:
            return matched.model_copy(
                update={
                    "declared_area": cleaned_declared,
                    "is_resolved": True,
                }
            )

        return RequesterIdentity(
            name=name or "",
            email=email,
            slack_id=slack_id,
            area=None,
            declared_area=cleaned_declared,
            is_resolved=False,
        )
