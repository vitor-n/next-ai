"""Contratos Pydantic e configuração externalizada da Fase 7 (redação e saída)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.config import settings
from src.decision.schema import DecisionAction
from src.matching.schema import PersistedSplit, SplitName

EXPORT_COLUMNS: tuple[str, ...] = (
    "id_pedido",
    "acao",
    "protocolo",
    "arquivo",
    "justificativa",
    "resposta_rascunho",
)


class ResponseConfig(BaseModel):
    """Parâmetros externalizados para redação, validação e exportação."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_response_lines: int = Field(default=5, ge=1)
    use_llm_polish: bool = Field(default=False)
    predictions_output_path: str = Field(default="results/predicoes.csv")
    predictions_train_output_path: str = Field(default="results/predicoes_train.csv")
    boleto_min_digits: int = Field(default=40, ge=1)
    boleto_mask: str = Field(default="[BOLETO OMITIDO]")

    @classmethod
    def from_settings(cls) -> ResponseConfig:
        """Carrega parâmetros de `settings.toml` via Dynaconf."""
        return cls(
            max_response_lines=int(settings.get("response.max_response_lines", 5)),
            use_llm_polish=bool(settings.get("response.use_llm_polish", False)),
            predictions_output_path=str(
                settings.get("predictions_output_path", "results/predicoes.csv")
            ),
            predictions_train_output_path=str(
                settings.get(
                    "predictions_train_output_path", "results/predicoes_train.csv"
                )
            ),
            boleto_min_digits=int(settings.get("boleto_min_digits", 40)),
            boleto_mask=str(settings.get("boleto_mask", "[BOLETO OMITIDO]")),
        )


class RequestResponse(BaseModel):
    """Linha consolidada da Fase 7 para persistência e exportação CSV."""

    model_config = ConfigDict(extra="forbid")

    id_pedido: str
    split: PersistedSplit
    acao: DecisionAction
    protocolo: str | None = None
    arquivo: str | None = None
    justificativa: str
    resposta_rascunho: str
    validation_flags: list[str] = Field(default_factory=list)


class ResponseBatchSummary(BaseModel):
    """Resumo operacional de uma execução em lote da Fase 7."""

    model_config = ConfigDict(extra="forbid")

    split: SplitName
    total_processed: int = 0
    validation_failures: int = 0
    eval_csv_path: str | None = None
    train_csv_path: str | None = None
    elapsed_seconds: float = 0.0
