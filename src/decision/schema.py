"""Contratos Pydantic e configuração da Fase 6 (decisão de roteamento)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.config import settings
from src.matching.schema import PersistedSplit, SplitName

DecisionAction = Literal["enviar", "pedir_informacao", "escalar"]
DecisionLine = Literal[1, 2, 3, 4, 5, 6, 7, 8, 9]

DECISION_LINE_DESCRIPTIONS: dict[int, str] = {
    1: "REQ_01: solicitante não verificado/sem área -> escalar",
    2: "Regra 6: sem critérios mínimos -> pedir_informacao",
    3: "Regra 5: candidate_count == 0 -> escalar",
    4: "Regras 1/2: authorized_count == 0 (todos bloqueados) -> escalar",
    5: "Regra 3: authorized_count >= 2 -> pedir_informacao",
    6: "Autorizado único, 0 bloqueados, íntegro -> enviar",
    7: "Autorizado único + bloqueados só por CC desconhecido (edge) -> enviar",
    8: "Autorizado único + bloqueado por outra área (edge) -> pedir_informacao",
    9: "Autorizado único com integrity_ok == False -> escalar",
}


class DecisionConfig(BaseModel):
    """Parâmetros externalizados para formatação de protocolos na Fase 6."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_exposed_protocols: int = Field(default=6, ge=1)

    @classmethod
    def from_settings(cls) -> DecisionConfig:
        """Carrega parâmetros de `settings.toml` via Dynaconf."""
        return cls(
            max_exposed_protocols=int(settings.get("policy.max_exposed_candidates", 6)),
        )


class RequestDecision(BaseModel):
    """Decisão determinística de roteamento persistida em `request_decisions`."""

    model_config = ConfigDict(extra="forbid")

    id_pedido: str
    split: PersistedSplit
    acao: DecisionAction
    protocolo: str | None = None
    arquivo: str | None = None
    decision_line: DecisionLine
    rule_applied: str
    reason_code: str
    edge_case: bool = False
    evidence: dict[str, Any] = Field(default_factory=dict)


class DecisionBatchSummary(BaseModel):
    """Resumo operacional de uma execução em lote da Fase 6."""

    model_config = ConfigDict(extra="forbid")

    split: SplitName
    total_processed: int = 0
    action_counts: dict[str, int] = Field(default_factory=dict)
    line_counts: dict[int, int] = Field(default_factory=dict)
    edge_case_count: int = 0
    elapsed_seconds: float = 0.0
