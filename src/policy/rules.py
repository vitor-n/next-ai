"""Regras puras e determinísticas da política de atendimento (Fase 5)."""

from __future__ import annotations

import re
import unicodedata

from src.etl.normalizer import normalize_cnpj, normalize_cost_center
from src.matching.schema import CandidateReceipt, ResolvedRequester, SearchSignals
from src.policy.schema import (
    AuthorizationRule,
    CandidateVerdict,
    CostCenterSource,
    PolicyConfig,
    PolicyReferenceData,
    RuleEvaluation,
    RuleStatus,
)

_WHITESPACE_RE = re.compile(r"\s+")
_DIGITS_ONLY_RE = re.compile(r"\D+")
_BARCODE_SEGMENT_RE = re.compile(r"(?:\d[\s.\-]?){40,}")


def normalize_text_key(text: str | None) -> str:
    """Normaliza texto para comparação case-insensitive e sem acentos."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text.strip())
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _WHITESPACE_RE.sub(" ", without_accents).casefold()


def normalize_cost_center_code(raw_code: str | None) -> str | None:
    """Normaliza código de centro de custo mantendo fallback seguro."""
    if raw_code is None:
        return None
    stripped = raw_code.strip()
    if not stripped:
        return None
    normalized, _ = normalize_cost_center(stripped)
    if normalized is not None:
        return normalized
    return stripped.upper()


def resolve_effective_cost_center(
    candidate: CandidateReceipt,
    reference: PolicyReferenceData,
) -> tuple[str | None, CostCenterSource, str | None]:
    """Resolve centro de custo efetivo (com fallback em `suppliers`) e área dona."""
    raw_cc = normalize_cost_center_code(candidate.cost_center)
    if raw_cc is not None:
        cc_info = reference.cost_centers.get(raw_cc)
        owner_area = cc_info.owner_area if cc_info is not None else None
        return raw_cc, "receipt", owner_area

    fallback_cc: str | None = None
    if candidate.cnpj:
        normalized_cnpj, _ = normalize_cnpj(candidate.cnpj)
        if normalized_cnpj and normalized_cnpj in reference.suppliers_by_cnpj:
            fallback_cc = reference.suppliers_by_cnpj[normalized_cnpj]

    if fallback_cc is None:
        for name_candidate in (candidate.beneficiary_name, candidate.beneficiary_norm):
            name_key = normalize_text_key(name_candidate)
            if name_key and name_key in reference.suppliers_by_name:
                fallback_cc = reference.suppliers_by_name[name_key]
                break

    if fallback_cc is not None:
        normalized_fallback = normalize_cost_center_code(fallback_cc)
        if normalized_fallback is not None:
            cc_info = reference.cost_centers.get(normalized_fallback)
            owner_area = cc_info.owner_area if cc_info is not None else None
            return normalized_fallback, "supplier_fallback", owner_area

    return None, "unresolved", None


def evaluate_candidate_integrity(
    candidate: CandidateReceipt,
    config: PolicyConfig,
) -> tuple[bool, list[str]]:
    """Verifica flags críticas de qualidade e conflito de vias de um candidato."""
    critical_set = set(config.critical_quality_flags)
    critical_flags = [flag for flag in candidate.quality_flags if flag in critical_set]
    integrity_ok = (len(critical_flags) == 0) and (not candidate.has_via_conflict)
    return integrity_ok, critical_flags


def evaluate_candidate_bank_privacy(
    candidate: CandidateReceipt,
    config: PolicyConfig,
) -> tuple[bool, list[str]]:
    """Sinaliza conta bancária sem máscara ou código de barras exposto (Regra 4)."""
    issues: list[str] = []
    masked_pattern = re.compile(
        rf"^{re.escape(config.account_mask_prefix)}\d{{1,{config.account_visible_digits}}}$"
    )

    account = candidate.masked_account
    if account is not None:
        cleaned = account.strip()
        if cleaned and cleaned != config.boleto_mask:
            if not masked_pattern.match(cleaned):
                digit_count = len(_DIGITS_ONLY_RE.sub("", cleaned))
                if digit_count >= config.boleto_min_digits:
                    issues.append("unmasked_barcode_in_account")
                else:
                    issues.append("unmasked_account")

    for field_name, value in (
        ("protocol", candidate.protocol),
        ("beneficiary_name", candidate.beneficiary_name),
    ):
        if value and _BARCODE_SEGMENT_RE.search(value):
            issues.append(f"unmasked_barcode_in_{field_name}")

    return len(issues) == 0, issues


def evaluate_candidate_verdict(
    candidate: CandidateReceipt,
    requester: ResolvedRequester,
    reference: PolicyReferenceData,
    config: PolicyConfig,
) -> CandidateVerdict:
    """Avalia autorização fail-closed, integridade e privacidade de um candidato."""
    effective_cc, cc_source, cc_area = resolve_effective_cost_center(
        candidate, reference
    )
    payroll_cc = normalize_cost_center_code(config.payroll_cost_center) or "CC-RH-02"
    is_payroll = effective_cc == payroll_cc

    allowed_payroll_keys = {
        normalize_text_key(area) for area in config.payroll_allowed_areas
    }
    requester_area = requester.area.strip() if requester.area else None
    requester_area_key = normalize_text_key(requester_area)

    authorized: bool
    auth_rule: AuthorizationRule
    motivo: str

    if not requester.requester_verified:
        authorized = False
        auth_rule = "REQ_01_REQUESTER"
        motivo = "Solicitante não verificado no cadastro oficial (fail-closed)."
    elif not requester_area:
        authorized = False
        auth_rule = "REQ_01_REQUESTER"
        motivo = "Solicitante sem área oficial cadastrada (fail-closed)."
    elif effective_cc is None:
        authorized = False
        auth_rule = "COST_CENTER_UNRESOLVED"
        motivo = (
            "Centro de custo ausente no comprovante e sem fallback em fornecedores "
            "(fail-closed)."
        )
    elif is_payroll:
        auth_rule = "RULE_1_PAYROLL"
        if requester_area_key in allowed_payroll_keys:
            authorized = True
            motivo = (
                f"Comprovante de folha ({effective_cc}) autorizado para área "
                f"{requester_area}."
            )
        else:
            authorized = False
            motivo = (
                f"Comprovante de folha ({effective_cc}) restrito a RH e Finanças; "
                f"solicitante é da área {requester_area}."
            )
    else:
        if cc_area is None:
            authorized = False
            auth_rule = "COST_CENTER_UNRESOLVED"
            motivo = (
                f"Centro de custo {effective_cc} não cadastrado em cost_centers "
                "(fail-closed)."
            )
        elif requester_area_key == normalize_text_key(cc_area):
            authorized = True
            auth_rule = "RULE_2_COST_CENTER_AREA"
            motivo = (
                f"Solicitante da área {requester_area} corresponde à área dona "
                f"({cc_area}) de {effective_cc}."
            )
        else:
            authorized = False
            auth_rule = "RULE_2_COST_CENTER_AREA"
            motivo = (
                f"Solicitante da área {requester_area}; centro de custo "
                f"{effective_cc} pertence à área {cc_area}."
            )

    integrity_ok, critical_flags = evaluate_candidate_integrity(candidate, config)
    bank_privacy_ok, bank_privacy_issues = evaluate_candidate_bank_privacy(
        candidate, config
    )

    return CandidateVerdict(
        receipt_id=candidate.receipt_id,
        protocol=candidate.protocol,
        source_file=candidate.source_file,
        effective_cost_center=effective_cc,
        cost_center_source=cc_source,
        cost_center_area=cc_area,
        is_payroll=is_payroll,
        authorized=authorized,
        authorization_rule=auth_rule,
        motivo=motivo,
        integrity_ok=integrity_ok,
        critical_quality_flags=critical_flags,
        has_via_conflict=candidate.has_via_conflict,
        bank_privacy_ok=bank_privacy_ok,
        bank_privacy_issues=bank_privacy_issues,
        composite_score=candidate.composite_score,
    )


def evaluate_rule_1_payroll(
    candidate_verdicts: list[CandidateVerdict],
    requester: ResolvedRequester,
    config: PolicyConfig,
) -> RuleEvaluation:
    """Regra 1: folha (`CC-RH-02`) exige solicitante de RH ou Finanças."""
    payroll_verdicts = [v for v in candidate_verdicts if v.is_payroll]
    if not payroll_verdicts:
        return RuleEvaluation(
            rule_id="RULE_1_PAYROLL",
            rule_name="Folha de pagamento (CC-RH-02)",
            status="not_applicable",
            reason="Nenhum candidato pertence ao centro de custo de folha.",
            evidence={
                "payroll_candidate_count": 0,
                "requester_area": requester.area,
                "allowed_areas": list(config.payroll_allowed_areas),
            },
        )

    authorized_payroll = [v for v in payroll_verdicts if v.authorized]
    unauthorized_payroll = [v for v in payroll_verdicts if not v.authorized]

    status: RuleStatus = "fail" if unauthorized_payroll else "pass"
    reason = (
        f"{len(unauthorized_payroll)} candidato(s) de folha bloqueado(s) para "
        f"solicitante da área {requester.area!r}."
        if unauthorized_payroll
        else (
            f"Todos os {len(authorized_payroll)} candidato(s) de folha autorizados "
            f"para área {requester.area}."
        )
    )
    return RuleEvaluation(
        rule_id="RULE_1_PAYROLL",
        rule_name="Folha de pagamento (CC-RH-02)",
        status=status,
        reason=reason,
        evidence={
            "payroll_candidate_count": len(payroll_verdicts),
            "authorized_payroll_count": len(authorized_payroll),
            "unauthorized_payroll_count": len(unauthorized_payroll),
            "requester_area": requester.area,
            "allowed_areas": list(config.payroll_allowed_areas),
        },
    )


def evaluate_rule_2_cost_center_area(
    candidate_verdicts: list[CandidateVerdict],
    requester: ResolvedRequester,
) -> RuleEvaluation:
    """Regra 2: comprovantes fora da folha exigem `requester.area == owner_area`."""
    non_payroll_verdicts = [v for v in candidate_verdicts if not v.is_payroll]
    if not non_payroll_verdicts:
        return RuleEvaluation(
            rule_id="RULE_2_COST_CENTER_AREA",
            rule_name="Área dona do centro de custo",
            status="not_applicable",
            reason="Nenhum candidato fora da folha para avaliar alçada por área.",
            evidence={
                "non_payroll_candidate_count": 0,
                "requester_area": requester.area,
            },
        )

    authorized_non_payroll = [v for v in non_payroll_verdicts if v.authorized]
    unauthorized_non_payroll = [v for v in non_payroll_verdicts if not v.authorized]
    fallback_used_count = sum(
        1 for v in non_payroll_verdicts if v.cost_center_source == "supplier_fallback"
    )
    unresolved_cc_count = sum(
        1
        for v in non_payroll_verdicts
        if v.effective_cost_center is None or v.cost_center_area is None
    )

    status: RuleStatus = "fail" if unauthorized_non_payroll else "pass"
    reason = (
        f"{len(unauthorized_non_payroll)} candidato(s) fora da folha sem permissão "
        f"para área {requester.area!r}."
        if unauthorized_non_payroll
        else (
            f"Todos os {len(authorized_non_payroll)} candidato(s) fora da folha "
            f"autorizados para área {requester.area}."
        )
    )
    return RuleEvaluation(
        rule_id="RULE_2_COST_CENTER_AREA",
        rule_name="Área dona do centro de custo",
        status=status,
        reason=reason,
        evidence={
            "non_payroll_candidate_count": len(non_payroll_verdicts),
            "authorized_non_payroll_count": len(authorized_non_payroll),
            "unauthorized_non_payroll_count": len(unauthorized_non_payroll),
            "fallback_used_count": fallback_used_count,
            "unresolved_cc_count": unresolved_cc_count,
            "requester_area": requester.area,
        },
    )


def evaluate_rule_3_ambiguity(
    authorized_count: int,
    candidate_verdicts: list[CandidateVerdict],
    config: PolicyConfig,
    *,
    candidates_truncated: bool = False,
) -> tuple[RuleEvaluation, bool]:
    """Regra 3: sinaliza ambiguidade quando há >= 2 pagamentos distintos autorizados."""
    authorized_verdicts = [v for v in candidate_verdicts if v.authorized]
    max_exposed = config.max_exposed_candidates
    exposed = authorized_verdicts[:max_exposed]
    exposed_truncated = len(authorized_verdicts) > max_exposed

    exposed_payload = [
        {
            "receipt_id": v.receipt_id,
            "protocol": v.protocol,
            "source_file": v.source_file,
            "effective_cost_center": v.effective_cost_center,
            "composite_score": v.composite_score,
        }
        for v in exposed
    ]

    status: RuleStatus
    if authorized_count >= 2:
        status = "triggered"
        reason = (
            f"Ambiguidade detectada: {authorized_count} pagamentos distintos "
            "autorizados correspondem ao pedido."
        )
    elif authorized_count == 1:
        status = "pass"
        reason = "Pagamento único autorizado identificado."
    else:
        status = "not_applicable"
        reason = "Nenhum pagamento autorizado disponível para desambiguação."

    evaluation = RuleEvaluation(
        rule_id="RULE_3_AMBIGUITY",
        rule_name="Ambiguidade entre pagamentos distintos",
        status=status,
        reason=reason,
        evidence={
            "authorized_count": authorized_count,
            "candidates_truncated": candidates_truncated,
            "exposed_count": len(exposed_payload),
            "exposed_truncated": exposed_truncated,
            "exposed_candidates": exposed_payload,
        },
    )
    return evaluation, exposed_truncated


def evaluate_rule_4_bank_privacy(
    candidate_verdicts: list[CandidateVerdict],
) -> RuleEvaluation:
    """Regra 4: verifica exposição de conta completa ou código de barras."""
    if not candidate_verdicts:
        return RuleEvaluation(
            rule_id="RULE_4_BANK_PRIVACY",
            rule_name="Privacidade de dados bancários",
            status="not_applicable",
            reason="Nenhum candidato para validar mascaramento bancário.",
            evidence={"checked_count": 0, "violation_count": 0, "violations": []},
        )

    violations = [
        {
            "receipt_id": v.receipt_id,
            "protocol": v.protocol,
            "issues": v.bank_privacy_issues,
        }
        for v in candidate_verdicts
        if not v.bank_privacy_ok
    ]
    status: RuleStatus = "fail" if violations else "pass"
    reason = (
        f"{len(violations)} candidato(s) com dados bancários sem máscara adequada."
        if violations
        else (
            f"Todos os {len(candidate_verdicts)} candidato(s) respeitam mascaramento "
            "bancário e omissão de boleto."
        )
    )
    return RuleEvaluation(
        rule_id="RULE_4_BANK_PRIVACY",
        rule_name="Privacidade de dados bancários",
        status=status,
        reason=reason,
        evidence={
            "checked_count": len(candidate_verdicts),
            "violation_count": len(violations),
            "violations": violations,
        },
    )


def evaluate_rule_5_no_receipt(
    candidate_count: int,
    search_signals: SearchSignals,
) -> RuleEvaluation:
    """Regra 5: ausência de comprovante quando há critérios mínimos de busca."""
    if not search_signals.has_minimum_criteria:
        return RuleEvaluation(
            rule_id="RULE_5_NO_RECEIPT",
            rule_name="Ausência de comprovante na base",
            status="not_applicable",
            reason="Critérios mínimos ausentes; Regra 6 aplicável.",
            evidence={
                "candidate_count": candidate_count,
                "has_minimum_criteria": False,
            },
        )

    if candidate_count == 0:
        return RuleEvaluation(
            rule_id="RULE_5_NO_RECEIPT",
            rule_name="Ausência de comprovante na base",
            status="triggered",
            reason=(
                "Nenhum comprovante encontrado na base para os critérios informados."
            ),
            evidence={
                "candidate_count": 0,
                "has_minimum_criteria": True,
            },
        )

    return RuleEvaluation(
        rule_id="RULE_5_NO_RECEIPT",
        rule_name="Ausência de comprovante na base",
        status="pass",
        reason=f"{candidate_count} candidato(s) localizado(s) na base.",
        evidence={
            "candidate_count": candidate_count,
            "has_minimum_criteria": True,
        },
    )


def evaluate_rule_6_minimum_info(search_signals: SearchSignals) -> RuleEvaluation:
    """Regra 6: verifica se o pedido traz critérios mínimos de identificação."""
    if not search_signals.has_minimum_criteria:
        return RuleEvaluation(
            rule_id="RULE_6_MINIMUM_INFO",
            rule_name="Informação mínima para identificação",
            status="triggered",
            reason="Pedido não contém critérios mínimos para localizar um pagamento.",
            evidence={
                "has_minimum_criteria": False,
                "is_out_of_scope": search_signals.is_out_of_scope,
            },
        )

    return RuleEvaluation(
        rule_id="RULE_6_MINIMUM_INFO",
        rule_name="Informação mínima para identificação",
        status="pass",
        reason="Pedido contém critérios mínimos de busca.",
        evidence={
            "has_minimum_criteria": True,
            "is_out_of_scope": search_signals.is_out_of_scope,
        },
    )


def evaluate_rule_req_01_requester(requester: ResolvedRequester) -> RuleEvaluation:
    """REQ_01: verifica se o solicitante foi autenticado e possui área oficial."""
    has_area = bool(requester.area and requester.area.strip())
    if not requester.requester_verified or not has_area:
        reason = (
            "Solicitante não verificado no cadastro oficial."
            if not requester.requester_verified
            else "Solicitante verificado sem área oficial definida."
        )
        return RuleEvaluation(
            rule_id="REQ_01_REQUESTER",
            rule_name="Verificação cadastral do solicitante",
            status="fail",
            reason=reason,
            evidence={
                "requester_verified": requester.requester_verified,
                "resolution_method": requester.resolution_method,
                "area": requester.area,
            },
        )

    return RuleEvaluation(
        rule_id="REQ_01_REQUESTER",
        rule_name="Verificação cadastral do solicitante",
        status="pass",
        reason=(
            f"Solicitante verificado ({requester.resolution_method}) na área "
            f"{requester.area}."
        ),
        evidence={
            "requester_verified": True,
            "resolution_method": requester.resolution_method,
            "area": requester.area,
        },
    )


def evaluate_rule_integrity(
    candidate_verdicts: list[CandidateVerdict],
) -> RuleEvaluation:
    """Integridade: verifica flags críticas de qualidade e conflito entre vias."""
    if not candidate_verdicts:
        return RuleEvaluation(
            rule_id="INTEGRITY",
            rule_name="Integridade cadastral e de vias",
            status="not_applicable",
            reason="Nenhum candidato para validar integridade.",
            evidence={"checked_count": 0, "issue_count": 0, "issues": []},
        )

    issues = [
        {
            "receipt_id": v.receipt_id,
            "protocol": v.protocol,
            "critical_quality_flags": v.critical_quality_flags,
            "has_via_conflict": v.has_via_conflict,
        }
        for v in candidate_verdicts
        if not v.integrity_ok
    ]
    status: RuleStatus = "fail" if issues else "pass"
    reason = (
        f"{len(issues)} candidato(s) apresentam flags críticas de qualidade ou "
        "conflito entre vias."
        if issues
        else f"Todos os {len(candidate_verdicts)} candidato(s) íntegros."
    )
    return RuleEvaluation(
        rule_id="INTEGRITY",
        rule_name="Integridade cadastral e de vias",
        status=status,
        reason=reason,
        evidence={
            "checked_count": len(candidate_verdicts),
            "issue_count": len(issues),
            "issues": issues,
        },
    )
