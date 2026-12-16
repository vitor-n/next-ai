"""Modelos Pydantic para pedidos de comprovantes e identidade de solicitantes."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

RequestChannel = Literal["csv", "slack", "email"]


class RequesterIdentity(BaseModel):
    """Identidade normalizada do solicitante resolvida contra a base oficial."""

    model_config = ConfigDict(extra="forbid")

    name: str
    email: str | None = None
    slack_id: str | None = None
    area: str | None = None
    declared_area: str | None = None
    is_resolved: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: str | None) -> str:
        """Remove espaços excedentes do nome do solicitante."""
        return (value or "").strip()

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: str | None) -> str | None:
        """Padroniza e-mail em minúsculas sem espaços laterais."""
        if value is None:
            return None
        cleaned = value.strip().lower()
        return cleaned or None

    @field_validator("slack_id", mode="before")
    @classmethod
    def _normalize_slack_id(cls, value: str | None) -> str | None:
        """Padroniza identificador do Slack sem espaços laterais."""
        if value is None:
            return None
        cleaned = value.strip().upper()
        return cleaned or None


class PaymentRequest(BaseModel):
    """DTO unificado de um pedido de comprovante oriundo de CSV, Slack ou e-mail."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    channel: RequestChannel
    timestamp: datetime
    requester: RequesterIdentity
    subject: str | None = None
    body: str
    source_file: str

    @field_validator("request_id", "source_file", mode="before")
    @classmethod
    def _strip_required_strings(cls, value: str) -> str:
        """Remove espaços laterais de identificadores obrigatórios."""
        return value.strip()

    @field_validator("subject", mode="before")
    @classmethod
    def _clean_subject(cls, value: str | None) -> str | None:
        """Limpa assunto de e-mail, convertendo strings vazias em None."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("body", mode="before")
    @classmethod
    def _clean_body(cls, value: str | None) -> str:
        """Normaliza quebras de linha e espaços laterais do texto do pedido."""
        if value is None:
            return ""
        return value.replace("\r\n", "\n").replace("\r", "\n").strip()

    @property
    def full_text(self) -> str:
        """Retorna assunto e corpo combinados para interpretação do pedido."""
        if self.subject:
            return f"{self.subject}\n{self.body}" if self.body else self.subject
        return self.body
