"""Modelos de domínio e DTOs do pipeline de comprovantes."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PaymentReceipt(BaseModel):
    """DTO padronizado de um comprovante de pagamento sanitizado."""

    model_config = ConfigDict(extra="forbid")

    protocol: str | None = None
    payment_date: date | None = None
    amount: Decimal | None = None
    cnpj: str | None = None
    beneficiary_name: str | None = None
    cost_center: str | None = None
    version: int = 1
    masked_account: str | None = None
    source_file: str
    quality_flags: list[str] = Field(default_factory=list)

    @field_validator("payment_date", mode="before")
    @classmethod
    def _coerce_date_to_iso(cls, value: str | date | None) -> str | None:
        """Garante representação ISO YYYY-MM-DD caso receba instância de date."""
        if isinstance(value, date):
            return value.isoformat()
        return value

    @property
    def amount_cents(self) -> int | None:
        """Retorna o valor monetário convertido para centavos inteiros."""
        if self.amount is None:
            return None
        cents = (self.amount * Decimal(100)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
        return int(cents)
