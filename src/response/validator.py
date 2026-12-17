"""Validação bloqueante de privacidade, formato e não vazamento (Fase 7)."""

from __future__ import annotations

import re

from src.decision.schema import RequestDecision
from src.matching.schema import RequestMatchResult
from src.response.schema import EXPORT_COLUMNS, RequestResponse, ResponseConfig
from src.response.templates import format_currency_br, format_date_br

_BOLETO_MARKER_RE = re.compile(r"\[?\s*BOLETO(?:\s+OMITIDO)?\s*\]?|BOL:", re.IGNORECASE)
_BANK_LABEL_RE = re.compile(
    r"\b(?:ag[êe]ncia|ag\.?|conta(?:\s+corrente|\s+poupan[çc]a)?|c/c)\s*[:#-]?\s*[\d*]{2,}",
    re.IGNORECASE,
)
_ACCOUNT_DASH_RE = re.compile(r"\b\d{4,}-\d\b")
_BARCODE_DIGITS_RE = re.compile(r"(?:\d[\s.\-]?){20,}")
_LONG_DIGIT_RUN_RE = re.compile(r"\b\d{5,}\b")
_PROTOCOL_RE = re.compile(r"\bPAG-\d{4}-\d+\b", re.IGNORECASE)
_CC_CODE_RE = re.compile(r"\bCC-[A-Z]{2,4}-\d{2}\b", re.IGNORECASE)
_RULE3_PROTOCOL_FORMAT_RE = re.compile(
    r"^PAG-\d{4}-\d+(?: \| PAG-\d{4}-\d+){0,5}(?: \| \.\.\.)?$"
)
_PERMISSION_LEAK_TERMS: tuple[str, ...] = (
    "centro de custo",
    "área dona",
    "area dona",
    "bloqueado",
    "sem permissão",
    "sem permissao",
    "acesso restrito",
    "não autorizado",
    "nao autorizado",
)


class ResponseValidationError(ValueError):
    """Erro bloqueante levantado quando qualquer linha falha na Seção 5."""


def check_bank_privacy_in_text(text: str) -> list[str]:
    """Verifica ausência de conta, agência, boleto ou sequências bancárias no texto."""
    flags: list[str] = []
    if _BOLETO_MARKER_RE.search(text):
        flags.append("boleto_marker_in_response")
    if _BANK_LABEL_RE.search(text):
        flags.append("bank_account_or_agency_in_response")
    if _ACCOUNT_DASH_RE.search(text):
        flags.append("account_number_pattern_in_response")
    if _BARCODE_DIGITS_RE.search(text):
        flags.append("barcode_digits_in_response")
    if _LONG_DIGIT_RUN_RE.search(text):
        flags.append("long_numeric_sequence_in_response")
    return flags


def validate_response_row(
    response: RequestResponse,
    decision: RequestDecision,
    match: RequestMatchResult,
    *,
    config: ResponseConfig | None = None,
) -> list[str]:
    """Valida uma linha completa frente a todos os requisitos da Seção 5."""
    cfg = config or ResponseConfig.from_settings()
    flags: list[str] = []
    draft = response.resposta_rascunho
    draft_stripped = draft.strip()

    if not draft_stripped:
        flags.append("empty_response")
        return flags

    lines = draft.splitlines()
    if len(lines) > cfg.max_response_lines:
        flags.append(f"response_exceeds_{cfg.max_response_lines}_lines")

    if not response.justificativa.strip():
        flags.append("empty_justification")

    flags.extend(check_bank_privacy_in_text(draft))

    draft_lower = draft.casefold()

    # Validação de completude em `enviar`
    if decision.acao == "enviar":
        cand = decision.evidence.get("selected_candidate", {})
        supplier = str(cand.get("beneficiary_name") or "").strip()
        date_br = format_date_br(cand.get("payment_date"))
        amount_br = format_currency_br(cand.get("amount_cents"))
        if not supplier or supplier.casefold() not in draft_lower:
            flags.append("enviar_missing_supplier")
        if not date_br or date_br not in draft:
            flags.append("enviar_missing_date")
        if not amount_br or amount_br not in draft:
            flags.append("enviar_missing_amount")

    # Validação de formato de protocolo na Regra 3 (linha 5)
    if decision.decision_line == 5 and response.protocolo:
        if not _RULE3_PROTOCOL_FORMAT_RE.match(response.protocolo):
            flags.append("invalid_rule3_protocol_format")
        else:
            parts = [p for p in response.protocolo.split(" | ") if p != "..."]
            if parts != sorted(parts):
                flags.append("unsorted_rule3_protocols")

    # Não vazamento em `pedir_informacao` por Regra 3 (linhas 5 e 8)
    # e `escalar` por permissão (linha 4)
    if decision.decision_line in (4, 5, 8):
        if _PROTOCOL_RE.search(draft):
            flags.append("protocol_leaked_in_response")
        for cand in match.candidates:
            if cand.protocol and cand.protocol.casefold() in draft_lower:
                flags.append("candidate_protocol_leaked")
                break
            if (
                cand.beneficiary_name
                and len(cand.beneficiary_name.strip()) >= 3
                and cand.beneficiary_name.strip().casefold() in draft_lower
            ):
                flags.append("candidate_supplier_leaked")
                break
            if cand.payment_date:
                date_br = format_date_br(cand.payment_date)
                if (date_br and date_br in draft) or (cand.payment_date in draft):
                    flags.append("candidate_date_leaked")
                    break
            if cand.amount_cents is not None:
                amount_br = format_currency_br(cand.amount_cents)
                if amount_br and amount_br in draft:
                    flags.append("candidate_amount_leaked")
                    break

    # Não vazamento adicional em `escalar` por permissão (linha 4)
    if decision.decision_line == 4:
        if _CC_CODE_RE.search(draft):
            flags.append("cost_center_leaked_in_permission_escalar")
        owner_area = decision.evidence.get("cost_center_area")
        if (
            isinstance(owner_area, str)
            and owner_area.strip()
            and owner_area.strip().casefold() in draft_lower
        ):
            flags.append("owner_area_leaked_in_permission_escalar")
        for term in _PERMISSION_LEAK_TERMS:
            if term in draft_lower:
                flags.append("permission_reason_leaked_in_escalar")
                break

    # Remove duplicatas preservando ordem
    return list(dict.fromkeys(flags))


def validate_export_batch(
    responses: list[RequestResponse],
    *,
    expected_count: int | None = None,
) -> None:
    """Valida lote antes de exportar CSV; qualquer falha bloqueia a geração."""
    if expected_count is not None and len(responses) != expected_count:
        raise ResponseValidationError(
            f"Contagem esperada ({expected_count}) difere da obtida ({len(responses)})."
        )

    seen_ids: set[str] = set()
    duplicates: list[str] = []
    failed_rows: list[str] = []

    for row in responses:
        if row.id_pedido in seen_ids:
            duplicates.append(row.id_pedido)
        seen_ids.add(row.id_pedido)
        if row.validation_flags:
            failed_rows.append(f"{row.id_pedido}: {', '.join(row.validation_flags)}")

    if duplicates:
        raise ResponseValidationError(
            f"IDs duplicados detectados antes da exportação: {duplicates[:10]}"
        )
    if failed_rows:
        sample = "; ".join(failed_rows[:10])
        raise ResponseValidationError(
            f"Validação bloqueante falhou em {len(failed_rows)} linha(s): {sample}"
        )


def scan_exported_csv_rows(rows: list[dict[str, str]]) -> list[str]:
    """Varredura independente sobre CSV exportado (colunas, privacidade, linhas)."""
    issues: list[str] = []
    if not rows:
        return ["empty_csv"]

    actual_cols = tuple(rows[0].keys())
    if actual_cols != EXPORT_COLUMNS:
        issues.append(f"invalid_columns: {actual_cols}")

    seen_ids: set[str] = set()
    for idx, row in enumerate(rows, start=1):
        id_pedido = row.get("id_pedido", "")
        if not id_pedido:
            issues.append(f"row_{idx}: missing_id_pedido")
        elif id_pedido in seen_ids:
            issues.append(f"row_{idx}: duplicate_id_pedido({id_pedido})")
        seen_ids.add(id_pedido)

        draft = row.get("resposta_rascunho", "")
        if not draft.strip():
            issues.append(f"{id_pedido}: empty_resposta_rascunho")
        if len(draft.splitlines()) > 5:
            issues.append(f"{id_pedido}: resposta_exceeds_5_lines")

        privacy_flags = check_bank_privacy_in_text(draft)
        for flag in privacy_flags:
            issues.append(f"{id_pedido}: {flag}")

        if row.get("acao") == "escalar" and row.get("protocolo"):
            if _PROTOCOL_RE.search(draft):
                issues.append(f"{id_pedido}: protocol_leaked_in_escalar")
            if _CC_CODE_RE.search(draft):
                issues.append(f"{id_pedido}: cost_center_leaked_in_escalar")

    return issues
