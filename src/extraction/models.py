"""Modelos Pydantic e pós-normalização determinística para a extração de entidades."""

from __future__ import annotations

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

SplitName = Literal["train", "eval", "all"]

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _dedupe_preserving_order(items: list[str]) -> list[str]:
    """Remove duplicatas de uma lista preservando a ordem original."""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


class PendingRequest(BaseModel):
    """Payload mínimo (sem PII) de uma solicitação pendente de extração."""

    request_id: str
    channel: str
    timestamp: str
    body: str


class ExtractedEntities(BaseModel):
    """Contrato estruturado de entidades extraídas do texto livre da solicitação."""

    beneficiary_names: list[str] = Field(
        default_factory=list,
        description="Nomes ou razões sociais de fornecedores/favorecidos citados.",
    )
    amount_cents: int | None = Field(
        default=None,
        description="Valor monetário em centavos (ex.: R$ 1.250,90 -> 125090).",
    )
    is_amount_approximate: bool = Field(
        default=False,
        description="True apenas se o texto indicar aproximação do valor.",
    )
    exact_date: str | None = Field(
        default=None,
        description="Data específica no formato YYYY-MM-DD.",
    )
    date_range_start: str | None = Field(
        default=None,
        description="Início do período no formato YYYY-MM-DD.",
    )
    date_range_end: str | None = Field(
        default=None,
        description="Fim do período no formato YYYY-MM-DD.",
    )
    is_out_of_scope: bool = Field(
        default=False,
        description="True apenas se a mensagem não tiver relação com pagamentos.",
    )

    @field_validator("beneficiary_names", mode="after")
    @classmethod
    def _normalize_beneficiary_names(cls, value: list[str]) -> list[str]:
        """Remove espaços extras, itens vazios e duplicatas de nomes de favorecidos."""
        cleaned = [item.strip() for item in value if item and item.strip()]
        return _dedupe_preserving_order(cleaned)

    @field_validator("exact_date", "date_range_start", "date_range_end", mode="after")
    @classmethod
    def _normalize_iso_date(cls, value: str | None) -> str | None:
        """Valida datas YYYY-MM-DD e converte valores inválidos para None."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or not _ISO_DATE_RE.fullmatch(cleaned):
            return None
        try:
            date.fromisoformat(cleaned)
        except ValueError:
            return None
        return cleaned

    @field_validator("amount_cents", mode="after")
    @classmethod
    def _validate_amount_cents(cls, value: int | None) -> int | None:
        """Descarta valores monetários negativos ou zero implausíveis."""
        if value is None or value <= 0:
            return None
        return value


class ExtractionRecord(BaseModel):
    """Registro persistido na tabela `request_extractions` do `olx.db`."""

    request_id: str
    prompt_version: str
    model_name: str
    extracted: ExtractedEntities
    tokens_in: int = Field(ge=0)
    tokens_out: int = Field(ge=0)
    latency_ms: int = Field(ge=0)
    created_at: str


class ExtractionBatchSummary(BaseModel):
    """Resumo consolidado de uma execução do pipeline de extração."""

    split: SplitName
    prompt_version: str
    model_name: str
    total_in_split: int = 0
    already_cached: int = 0
    attempted: int = 0
    succeeded: int = 0
    failed: int = 0
    total_tokens_in: int = 0
    total_tokens_out: int = 0
    total_latency_ms: int = 0

    @property
    def avg_latency_ms(self) -> float:
        """Latência média por chamada bem-sucedida em milissegundos."""
        if self.succeeded == 0:
            return 0.0
        return round(self.total_latency_ms / self.succeeded, 2)
