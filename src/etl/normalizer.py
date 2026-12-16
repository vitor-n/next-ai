"""Funções puras de normalização e validação de campos de comprovantes."""

import re
from collections.abc import Mapping, Set
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from src.config import settings

_PT_BR_MONTHS: dict[str, int] = {
    "jan": 1,
    "fev": 2,
    "mar": 3,
    "abr": 4,
    "mai": 5,
    "jun": 6,
    "jul": 7,
    "ago": 8,
    "set": 9,
    "out": 10,
    "nov": 11,
    "dez": 12,
}

_HYPHEN_PROTOCOL_RE = re.compile(r"^([A-Z]{2,5})-(\d{4})-(\d{1,6})$")
_COMPACT_PROTOCOL_RE = re.compile(r"^([A-Z]{2,5})-?(\d{4})-?(\d{6})$")
_COST_CENTER_RE = re.compile(r"^(?:CC-?)?([A-Z]{2,3})-?(\d{1,2})$")
_THOUSANDS_DOT_RE = re.compile(r"^\d{1,3}(?:\.\d{3})+$")
_THOUSANDS_COMMA_RE = re.compile(r"^\d{1,3}(?:,\d{3})+$")


def normalize_protocol(raw: str | None) -> str | None:
    """Padroniza o protocolo no formato PREFIXO-ANO-SEQUENCIAL (6 dígitos)."""
    if raw is None:
        return None
    cleaned = str(raw).strip().upper()
    if not cleaned:
        return None
    if match := _HYPHEN_PROTOCOL_RE.fullmatch(cleaned):
        prefix, year, seq = match.groups()
        return f"{prefix}-{year}-{int(seq):06d}"
    if match := _COMPACT_PROTOCOL_RE.fullmatch(cleaned):
        prefix, year, seq = match.groups()
        return f"{prefix}-{year}-{seq}"
    return None


def _parse_mixed_separators(sign: str, unsigned: str) -> str | None:
    """Resolve números contendo simultaneamente ponto e vírgula."""
    if unsigned.rfind(",") > unsigned.rfind("."):
        if unsigned.count(",") > 1:
            return None
        int_part, frac_part = unsigned.split(",")
        if not (_THOUSANDS_DOT_RE.fullmatch(int_part) and frac_part.isdigit()):
            return None
        return f"{sign}{int_part.replace('.', '')}.{frac_part}"
    if unsigned.count(".") > 1:
        return None
    int_part, frac_part = unsigned.split(".")
    if not (_THOUSANDS_COMMA_RE.fullmatch(int_part) and frac_part.isdigit()):
        return None
    return f"{sign}{int_part.replace(',', '')}.{frac_part}"


def _parse_single_separator(sign: str, unsigned: str) -> str | None:
    """Resolve números com apenas vírgula, apenas ponto ou somente dígitos."""
    if "," in unsigned:
        if unsigned.count(",") == 1:
            int_part, frac_part = unsigned.split(",")
            if int_part.isdigit() and frac_part.isdigit():
                return f"{sign}{int_part}.{frac_part}"
            return None
        if _THOUSANDS_COMMA_RE.fullmatch(unsigned):
            return f"{sign}{unsigned.replace(',', '')}"
        return None
    if "." in unsigned:
        if unsigned.count(".") == 1:
            int_part, frac_part = unsigned.split(".")
            if not (int_part.isdigit() and frac_part.isdigit()):
                return None
            if len(frac_part) == 3 and 1 <= len(int_part) <= 3 and int(int_part) != 0:
                return f"{sign}{int_part}{frac_part}"
            return f"{sign}{int_part}.{frac_part}"
        if _THOUSANDS_DOT_RE.fullmatch(unsigned):
            return f"{sign}{unsigned.replace('.', '')}"
        return None
    return f"{sign}{unsigned}" if unsigned.isdigit() else None


def _to_decimal_string(raw_text: str) -> str | None:
    """Limpa símbolos monetários e converte separadores para padrão Decimal."""
    cleaned = re.sub(r"(?i)(?:r\$|brl|\s|\xa0)", "", raw_text)
    if not cleaned:
        return None
    sign = "-" if cleaned[0] == "-" else ""
    unsigned = cleaned[1:] if cleaned[0] in "+-" else cleaned
    if not unsigned or re.search(r"[^0-9.,]", unsigned):
        return None
    if "," in unsigned and "." in unsigned:
        return _parse_mixed_separators(sign, unsigned)
    return _parse_single_separator(sign, unsigned)


def normalize_amount(
    raw: str | int | Decimal | None,
    *,
    in_cents: bool = False,
) -> tuple[Decimal | None, list[str]]:
    """Converte valor monetário para Decimal(2 casas) sem usar float."""
    if raw is None:
        return None, ["invalid_amount"]
    text = str(raw).strip()
    if not text:
        return None, ["invalid_amount"]
    try:
        if in_cents:
            if not re.fullmatch(r"[+-]?\d+", text):
                return None, ["invalid_amount"]
            quantized = (Decimal(text) / Decimal(100)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        else:
            decimal_str = _to_decimal_string(text)
            if decimal_str is None:
                return None, ["invalid_amount"]
            quantized = Decimal(decimal_str).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
    except InvalidOperation:
        return None, ["invalid_amount"]

    flags: list[str] = []
    if quantized < Decimal("0.00"):
        flags.append("negative_amount")
    elif quantized == Decimal("0.00"):
        flags.append("zero_amount")
    return quantized, flags


def _parse_calendar_date(text: str) -> date | None:
    """Tenta interpretar a string de data nos formatos suportados."""
    if re.fullmatch(r"\d{4,5}(?:\.0+)?", text):
        epoch = date.fromisoformat(str(settings.excel_epoch))
        return epoch + timedelta(days=int(text.split(".")[0]))
    if re.fullmatch(r"\d{8}", text):
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    if match := re.fullmatch(
        r"(\d{4})-(\d{2})-(\d{2})(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?)?", text
    ):
        y, m, d = (int(g) for g in match.groups())
        return date(y, m, d)
    if match := re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", text):
        d, m, y = (int(g) for g in match.groups())
        return date(y, m, d)
    if match := re.fullmatch(r"(\d{2})/(\d{2})/(\d{2})", text):
        d, m, yy = (int(g) for g in match.groups())
        return date(2000 + yy, m, d)
    if match := re.fullmatch(r"(\d{1,2})-([a-zA-ZçÇ]{3})-(\d{4})", text):
        day_s, mon_s, year_s = match.groups()
        month = _PT_BR_MONTHS.get(mon_s.lower())
        return date(int(year_s), month, int(day_s)) if month else None
    return None


def normalize_payment_date(raw: str | int | None) -> tuple[str | None, list[str]]:
    """Converte datas válidas para ISO YYYY-MM-DD e sinaliza anos fora de 2026."""
    if raw is None:
        return None, ["invalid_date"]
    text = str(raw).strip()
    if not text:
        return None, ["invalid_date"]
    try:
        parsed = _parse_calendar_date(text)
    except (ValueError, OverflowError):
        return None, ["invalid_date"]
    if parsed is None:
        return None, ["invalid_date"]

    flags: list[str] = []
    if parsed.year != int(settings.expected_year):
        flags.append("non_2026_year")
    return parsed.isoformat(), flags


def normalize_cnpj(raw: str | None) -> tuple[str | None, list[str]]:
    """Corrige letra O por 0, extrai dígitos do CNPJ e valida tamanho de 14 dígitos."""
    if raw is None:
        return None, ["invalid_cnpj"]
    cleaned = str(raw).strip()
    if not cleaned:
        return None, ["invalid_cnpj"]
    digits = re.sub(r"\D", "", cleaned.replace("O", "0").replace("o", "0"))
    if not digits:
        return None, ["invalid_cnpj"]
    if len(digits) != int(settings.cnpj_length):
        return digits, ["invalid_cnpj"]
    return digits, []


def _format_cost_center(code: str) -> str | None:
    """Formata código de centro de custo para CC-<AREA>-<NN>."""
    if match := _COST_CENTER_RE.fullmatch(code.strip().upper()):
        area, num = match.groups()
        return f"CC-{area}-{int(num):02d}"
    return None


def normalize_cost_center(
    raw: str | None,
    *,
    cnpj: str | None = None,
    supplier_cc_lookup: Mapping[str, str] | None = None,
    valid_cost_centers: Set[str] | None = None,
) -> tuple[str | None, list[str]]:
    """Normaliza centro de custo, infere via fornecedor se ausente e valida cadastro."""
    text = str(raw).strip() if raw is not None else ""
    flags: list[str] = []

    if not text:
        expected_len = int(settings.cnpj_length)
        if cnpj and len(cnpj) == expected_len and supplier_cc_lookup:
            inferred = supplier_cc_lookup.get(cnpj)
            if inferred:
                normalized = _format_cost_center(inferred) or inferred.strip().upper()
                flags.append("cost_center_inferred")
                if (
                    valid_cost_centers is not None
                    and normalized not in valid_cost_centers
                ):
                    flags.append("unknown_cost_center")
                return normalized, flags
        return None, ["missing_cost_center"]

    normalized = _format_cost_center(text)
    if normalized is None:
        return text.upper(), ["unknown_cost_center"]
    if valid_cost_centers is not None and normalized not in valid_cost_centers:
        flags.append("unknown_cost_center")
    return normalized, flags


def normalize_masked_account(
    raw: str | None,
    *,
    is_boleto: bool = False,
) -> str | None:
    """Aplica máscara LGPD (****1234 ou [BOLETO OMITIDO]) em conta/boleto."""
    boleto_mask = str(settings.boleto_mask)
    if is_boleto:
        return boleto_mask
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text == boleto_mask or text.upper().startswith("BOL:"):
        return boleto_mask
    all_digits = re.sub(r"\D", "", text)
    if len(all_digits) >= int(settings.boleto_min_digits):
        return boleto_mask
    account_segment = text.split("/")[-1]
    account_digits = re.sub(r"\D", "", account_segment)
    if not account_digits:
        return None
    visible = int(settings.account_visible_digits)
    prefix = str(settings.account_mask_prefix)
    return f"{prefix}{account_digits[-visible:]}"


def normalize_version(raw: str | int | None) -> int:
    """Extrai o número inteiro da via do comprovante (default 1)."""
    if raw is None:
        return 1
    if match := re.search(r"\d+", str(raw)):
        value = int(match.group(0))
        return value if value > 0 else 1
    return 1


def normalize_beneficiary_name(raw: str | None) -> str | None:
    """Remove espaços excedentes nas bordas e colapsa espaços internos."""
    if raw is None:
        return None
    collapsed = " ".join(str(raw).split())
    return collapsed or None
