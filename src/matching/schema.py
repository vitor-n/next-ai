"""Contratos Pydantic e configuração externalizada da Fase 4 (busca e cruzamento)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.config import settings

SplitName = Literal["train", "eval", "all"]
PersistedSplit = Literal["train", "eval"]
ResolutionMethod = Literal["email", "name", "unresolved"]
AmountFilterMode = Literal["exact", "approximate", "none"]
DateFilterMode = Literal["exact", "relaxed", "range", "none"]


class MatchingConfig(BaseModel):
    """Parâmetros calibrados de busca lexical, tolerâncias e pontuação."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    supplier_fuzzy_threshold: float = Field(default=90.0, ge=0.0, le=100.0)
    token_subset_fallback_score: float = Field(default=88.0, ge=0.0, le=100.0)
    approx_amount_tolerance_pct: float = Field(default=0.12, ge=0.0, le=1.0)
    date_relaxation_days: int = Field(default=3, ge=0, le=31)
    date_relaxation_min_beneficiary_score: float = Field(default=90.0, ge=0.0, le=100.0)
    payroll_cost_center: str = Field(default="CC-RH-02")
    payroll_keywords: tuple[str, ...] = Field(
        default=("folha", "holerite", "salario", "salarios")
    )
    score_weight_beneficiary: float = Field(default=0.45, ge=0.0)
    score_weight_amount: float = Field(default=0.35, ge=0.0)
    score_weight_date: float = Field(default=0.20, ge=0.0)
    max_candidates_persisted: int = Field(default=50, ge=1)

    @classmethod
    def from_settings(cls) -> MatchingConfig:
        """Carrega parâmetros da seção `[matching]` de `settings.toml`."""
        raw_keywords = settings.get(
            "matching.payroll_keywords",
            ["folha", "holerite", "salario", "salarios"],
        )
        return cls(
            supplier_fuzzy_threshold=float(
                settings.get("matching.supplier_fuzzy_threshold", 90.0)
            ),
            token_subset_fallback_score=float(
                settings.get("matching.token_subset_fallback_score", 88.0)
            ),
            approx_amount_tolerance_pct=float(
                settings.get("matching.approx_amount_tolerance_pct", 0.12)
            ),
            date_relaxation_days=int(settings.get("matching.date_relaxation_days", 3)),
            date_relaxation_min_beneficiary_score=float(
                settings.get("matching.date_relaxation_min_beneficiary_score", 90.0)
            ),
            payroll_cost_center=str(settings.get("payroll_cost_center", "CC-RH-02")),
            payroll_keywords=tuple(str(item) for item in raw_keywords),
            score_weight_beneficiary=float(
                settings.get("matching.score_weight_beneficiary", 0.45)
            ),
            score_weight_amount=float(
                settings.get("matching.score_weight_amount", 0.35)
            ),
            score_weight_date=float(settings.get("matching.score_weight_date", 0.20)),
            max_candidates_persisted=int(
                settings.get("matching.max_candidates_persisted", 50)
            ),
        )


class RequesterDirectoryRow(BaseModel):
    """Linha cadastral da tabela `requesters` em `olx.db`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    email: str
    name: str
    area: str
    slack_id: str | None = None


class ResolvedRequester(BaseModel):
    """Resultado da resolução cadastral do solicitante (sem avaliação de política)."""

    model_config = ConfigDict(extra="forbid")

    requester_id: str | None = None
    name: str | None = None
    email: str | None = None
    slack_id: str | None = None
    area: str | None = None
    requester_verified: bool = False
    resolution_method: ResolutionMethod = "unresolved"


class ReceiptRow(BaseModel):
    """Registro da tabela `receipts` em `olx.db` carregado para indexação."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: int
    protocol: str | None = None
    payment_date: str | None = None
    amount_cents: int | None = None
    cnpj: str | None = None
    beneficiary_name: str | None = None
    beneficiary_norm: str | None = None
    cost_center: str | None = None
    version: int = 1
    masked_account: str | None = None
    source_file: str
    quality_flags: tuple[str, ...] = ()


class SearchSignals(BaseModel):
    """Sinais estruturados da execução de busca e filtragem para um pedido."""

    model_config = ConfigDict(extra="forbid")

    is_payroll_request: bool = False
    has_minimum_criteria: bool = False
    is_out_of_scope: bool = False
    matched_beneficiary_norms: list[str] = Field(default_factory=list)
    beneficiary_match_scores: dict[str, float] = Field(default_factory=dict)
    amount_filter_mode: AmountFilterMode = "none"
    date_filter_mode: DateFilterMode = "none"


class CandidateReceipt(BaseModel):
    """Comprovante candidato deduplicado por protocolo, enriquecido e pontuado."""

    model_config = ConfigDict(extra="forbid")

    receipt_id: int
    protocol: str | None = None
    payment_date: str | None = None
    amount_cents: int | None = None
    cnpj: str | None = None
    beneficiary_name: str | None = None
    beneficiary_norm: str | None = None
    cost_center: str | None = None
    cost_center_area: str | None = None
    version: int = 1
    total_vias: int = 1
    has_via_conflict: bool = False
    masked_account: str | None = None
    source_file: str
    quality_flags: list[str] = Field(default_factory=list)
    beneficiary_score: float = Field(ge=0.0, le=100.0)
    amount_score: float = Field(ge=0.0, le=100.0)
    date_score: float = Field(ge=0.0, le=100.0)
    composite_score: float = Field(ge=0.0, le=100.0)


class RequestMatchResult(BaseModel):
    """Resultado consolidado de cruzamento persistido em `request_matches`."""

    model_config = ConfigDict(extra="forbid")

    id_pedido: str
    split: PersistedSplit
    requester: ResolvedRequester
    search_signals: SearchSignals
    candidate_count: int = Field(ge=0)
    candidates: list[CandidateReceipt] = Field(default_factory=list)


class MatchingBatchSummary(BaseModel):
    """Resumo operacional de uma execução em lote da Fase 4."""

    model_config = ConfigDict(extra="forbid")

    split: SplitName
    prompt_version: str
    model_name: str
    total_processed: int = 0
    zero_candidates: int = 0
    single_candidate: int = 0
    multiple_candidates: int = 0
    elapsed_seconds: float = 0.0
