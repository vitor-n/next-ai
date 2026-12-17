"""Contratos Pydantic e configuração externalizada da Fase 5 (regras de política)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.config import settings
from src.matching.schema import PersistedSplit, SplitName

RuleStatus = Literal["pass", "fail", "triggered", "not_applicable"]
CostCenterSource = Literal["receipt", "supplier_fallback", "unresolved"]
AuthorizationRule = Literal[
    "RULE_1_PAYROLL",
    "RULE_2_COST_CENTER_AREA",
    "REQ_01_REQUESTER",
    "COST_CENTER_UNRESOLVED",
]

DEFAULT_CRITICAL_QUALITY_FLAGS: tuple[str, ...] = (
    "missing_protocol",
    "invalid_date",
    "invalid_amount",
    "negative_amount",
    "zero_amount",
    "invalid_cnpj",
    "non_2026_year",
    "unknown_cost_center",
    "missing_cost_center",
    "truncated_fixed_width",
    "truncated_beneficiary",
    "truncated_xml_block",
)


class PolicyConfig(BaseModel):
    """Parâmetros externalizados para verificação determinística da política."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    payroll_cost_center: str = Field(default="CC-RH-02")
    payroll_allowed_areas: tuple[str, ...] = Field(default=("RH", "Finanças"))
    max_exposed_candidates: int = Field(default=6, ge=1)
    max_candidates_persisted: int = Field(default=50, ge=1)
    critical_quality_flags: tuple[str, ...] = Field(
        default=DEFAULT_CRITICAL_QUALITY_FLAGS
    )
    boleto_mask: str = Field(default="[BOLETO OMITIDO]")
    boleto_min_digits: int = Field(default=40, ge=1)
    account_mask_prefix: str = Field(default="****")
    account_visible_digits: int = Field(default=4, ge=1)

    @classmethod
    def from_settings(cls) -> PolicyConfig:
        """Carrega parâmetros da seção `[policy]` e raízes de `settings.toml`."""
        raw_allowed = settings.get("payroll_allowed_areas", ["RH", "Finanças"])
        raw_critical = settings.get(
            "policy.critical_quality_flags",
            list(DEFAULT_CRITICAL_QUALITY_FLAGS),
        )
        return cls(
            payroll_cost_center=str(settings.get("payroll_cost_center", "CC-RH-02")),
            payroll_allowed_areas=tuple(str(item) for item in raw_allowed),
            max_exposed_candidates=int(
                settings.get("policy.max_exposed_candidates", 6)
            ),
            max_candidates_persisted=int(
                settings.get("matching.max_candidates_persisted", 50)
            ),
            critical_quality_flags=tuple(str(item) for item in raw_critical),
            boleto_mask=str(settings.get("boleto_mask", "[BOLETO OMITIDO]")),
            boleto_min_digits=int(settings.get("boleto_min_digits", 40)),
            account_mask_prefix=str(settings.get("account_mask_prefix", "****")),
            account_visible_digits=int(settings.get("account_visible_digits", 4)),
        )


class CostCenterInfo(BaseModel):
    """Registro de referência de centro de custo carregado de `cost_centers`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    owner_area: str
    is_restricted: bool = False
    allowed_areas: tuple[str, ...] = ()


class PolicyReferenceData(BaseModel):
    """Cadastros de referência (`cost_centers` e `suppliers`) para avaliação."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cost_centers: dict[str, CostCenterInfo] = Field(default_factory=dict)
    suppliers_by_cnpj: dict[str, str] = Field(default_factory=dict)
    suppliers_by_name: dict[str, str] = Field(default_factory=dict)


class RuleEvaluation(BaseModel):
    """Resultado estruturado e auditável de uma regra da política."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    rule_name: str
    status: RuleStatus
    reason: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class CandidateVerdict(BaseModel):
    """Veredito de autorização, integridade e privacidade por candidato."""

    model_config = ConfigDict(extra="forbid")

    receipt_id: int
    protocol: str | None = None
    source_file: str
    effective_cost_center: str | None = None
    cost_center_source: CostCenterSource
    cost_center_area: str | None = None
    is_payroll: bool
    authorized: bool
    authorization_rule: AuthorizationRule
    motivo: str
    integrity_ok: bool
    critical_quality_flags: list[str] = Field(default_factory=list)
    has_via_conflict: bool = False
    bank_privacy_ok: bool = True
    bank_privacy_issues: list[str] = Field(default_factory=list)
    composite_score: float = Field(default=0.0, ge=0.0, le=100.0)


class PolicyVerdict(BaseModel):
    """Veredito consolidado de política persistido em `request_policies`."""

    model_config = ConfigDict(extra="forbid")

    id_pedido: str
    split: PersistedSplit
    candidate_verdicts: list[CandidateVerdict] = Field(default_factory=list)
    authorized_count: int = Field(ge=0)
    unauthorized_count: int = Field(ge=0)
    candidates_truncated: bool = False
    exposed_truncated: bool = False
    rules: list[RuleEvaluation] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    is_compliant: bool
    has_permission_violation: bool
    has_integrity_issue: bool
    created_at: str


class PolicyBatchSummary(BaseModel):
    """Resumo operacional de uma execução em lote da Fase 5."""

    model_config = ConfigDict(extra="forbid")

    split: SplitName
    total_processed: int = 0
    compliant_count: int = 0
    permission_violation_count: int = 0
    integrity_issue_count: int = 0
    rule_status_counts: dict[str, dict[str, int]] = Field(default_factory=dict)
    elapsed_seconds: float = 0.0
