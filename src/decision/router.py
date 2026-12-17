"""Roteador determinístico de decisões da Fase 6 (sem redação de respostas)."""

from __future__ import annotations

from typing import Any

from src.decision.schema import DecisionConfig, RequestDecision
from src.matching.schema import CandidateReceipt, RequestMatchResult
from src.policy.schema import CandidateVerdict, PolicyVerdict


def _candidate_by_receipt_id(
    match: RequestMatchResult,
) -> dict[int, CandidateReceipt]:
    """Indexa `CandidateReceipt` por `receipt_id` para enriquecer evidências."""
    return {cand.receipt_id: cand for cand in match.candidates}


def _build_authorized_candidate_payload(
    verdict: CandidateVerdict,
    candidate: CandidateReceipt | None,
) -> dict[str, Any]:
    """Serializa apenas metadados seguros de um candidato autorizado para a Fase 7."""
    payload: dict[str, Any] = {
        "receipt_id": verdict.receipt_id,
        "protocol": verdict.protocol,
        "source_file": verdict.source_file,
        "effective_cost_center": verdict.effective_cost_center,
        "cost_center_area": verdict.cost_center_area,
        "is_payroll": verdict.is_payroll,
        "composite_score": verdict.composite_score,
    }
    if candidate is not None:
        payload.update(
            {
                "beneficiary_name": candidate.beneficiary_name,
                "payment_date": candidate.payment_date,
                "amount_cents": candidate.amount_cents,
                "masked_account": candidate.masked_account,
                "version": candidate.version,
                "total_vias": candidate.total_vias,
            }
        )
    return payload


def format_authorized_protocols(
    authorized_verdicts: list[CandidateVerdict],
    *,
    max_protocols: int = 6,
    candidates_truncated: bool = False,
) -> str | None:
    """Formata protocolos autorizados distintos ordenados no padrão do gabarito."""
    distinct_protocols = sorted({v.protocol for v in authorized_verdicts if v.protocol})
    if not distinct_protocols:
        return None
    if len(distinct_protocols) > max_protocols:
        return " | ".join(distinct_protocols[:max_protocols]) + " | ..."
    if candidates_truncated and len(distinct_protocols) == max_protocols:
        return " | ".join(distinct_protocols) + " | ..."
    return " | ".join(distinct_protocols)


def _select_top_blocked_candidate(
    blocked_verdicts: list[CandidateVerdict],
) -> CandidateVerdict:
    """Seleciona candidato bloqueado de maior `composite_score` (estável)."""
    return max(
        blocked_verdicts,
        key=lambda v: (v.composite_score, v.protocol or "", -v.receipt_id),
    )


class DecisionRouter:
    """Aplica a tabela de precedência (linhas 1 a 9) da Fase 6 de forma pura."""

    def __init__(self, *, config: DecisionConfig | None = None) -> None:
        """Inicializa o roteador com configuração externalizada."""
        self._config = config or DecisionConfig.from_settings()

    @property
    def config(self) -> DecisionConfig:
        """Retorna a configuração ativa do roteador."""
        return self._config

    def route(
        self,
        match: RequestMatchResult,
        verdict: PolicyVerdict,
    ) -> RequestDecision:
        """Escolhe uma única ação determinística seguindo a tabela da seção 3."""
        cand_map = _candidate_by_receipt_id(match)
        req_01_failed = any(
            rule.rule_id == "REQ_01_REQUESTER" and rule.status == "fail"
            for rule in verdict.rules
        )
        has_area = bool(match.requester.area and match.requester.area.strip())

        # Linha 1: solicitante não verificado ou sem área (REQ_01) -> escalar
        if not match.requester.requester_verified or not has_area or req_01_failed:
            return RequestDecision(
                id_pedido=match.id_pedido,
                split=match.split,
                acao="escalar",
                protocolo=None,
                arquivo=None,
                decision_line=1,
                rule_applied="1 e 2",
                reason_code="requester_unverified",
                edge_case=False,
                evidence={
                    "requester_verified": match.requester.requester_verified,
                    "requester_area": match.requester.area,
                    "resolution_method": match.requester.resolution_method,
                },
            )

        # Linha 2: sem critérios mínimos (Regra 6) -> pedir_informacao
        if not match.search_signals.has_minimum_criteria:
            return RequestDecision(
                id_pedido=match.id_pedido,
                split=match.split,
                acao="pedir_informacao",
                protocolo=None,
                arquivo=None,
                decision_line=2,
                rule_applied="6",
                reason_code="missing_minimum_criteria",
                edge_case=False,
                evidence={
                    "has_minimum_criteria": False,
                    "is_out_of_scope": match.search_signals.is_out_of_scope,
                    "generic_question_required": True,
                },
            )

        # Linha 3: ausência de comprovante (Regra 5) -> escalar
        if match.candidate_count == 0:
            return RequestDecision(
                id_pedido=match.id_pedido,
                split=match.split,
                acao="escalar",
                protocolo=None,
                arquivo=None,
                decision_line=3,
                rule_applied="5",
                reason_code="no_receipt_found",
                edge_case=False,
                evidence={
                    "candidate_count": 0,
                    "has_minimum_criteria": True,
                },
            )

        authorized_verdicts = [v for v in verdict.candidate_verdicts if v.authorized]
        blocked_verdicts = [v for v in verdict.candidate_verdicts if not v.authorized]

        # Linha 4: todos os candidatos bloqueados (Regras 1 ou 2) -> escalar
        if verdict.authorized_count == 0:
            top_blocked = _select_top_blocked_candidate(blocked_verdicts)
            if top_blocked.is_payroll:
                rule_applied = "1"
                reason_code = "permission_denied_payroll"
            elif top_blocked.authorization_rule == "COST_CENTER_UNRESOLVED":
                rule_applied = "2"
                reason_code = "permission_denied_unresolved_cc"
            else:
                rule_applied = "2"
                reason_code = "permission_denied_area"

            return RequestDecision(
                id_pedido=match.id_pedido,
                split=match.split,
                acao="escalar",
                protocolo=top_blocked.protocol,
                arquivo=top_blocked.source_file,
                decision_line=4,
                rule_applied=rule_applied,
                reason_code=reason_code,
                edge_case=False,
                evidence={
                    "requester_area": match.requester.area,
                    "authorization_rule": top_blocked.authorization_rule,
                    "effective_cost_center": top_blocked.effective_cost_center,
                    "cost_center_area": top_blocked.cost_center_area,
                    "is_payroll": top_blocked.is_payroll,
                    "motivo": top_blocked.motivo,
                    "blocked_count": len(blocked_verdicts),
                    "do_not_expose_to_requester": True,
                },
            )

        # Linha 5: >= 2 candidatos autorizados (Regra 3) -> pedir_informacao
        if verdict.authorized_count >= 2:
            protocols_str = format_authorized_protocols(
                authorized_verdicts,
                max_protocols=self._config.max_exposed_protocols,
                candidates_truncated=verdict.candidates_truncated,
            )
            exposed_payload = [
                _build_authorized_candidate_payload(v, cand_map.get(v.receipt_id))
                for v in authorized_verdicts[: self._config.max_exposed_protocols]
            ]
            return RequestDecision(
                id_pedido=match.id_pedido,
                split=match.split,
                acao="pedir_informacao",
                protocolo=protocols_str,
                arquivo=None,
                decision_line=5,
                rule_applied="3",
                reason_code="ambiguous_multiple_authorized",
                edge_case=False,
                evidence={
                    "authorized_count": verdict.authorized_count,
                    "candidates_truncated": verdict.candidates_truncated,
                    "exposed_truncated": verdict.exposed_truncated,
                    "generic_question_required": True,
                    "authorized_candidates": exposed_payload,
                },
            )

        # A partir daqui: authorized_count == 1
        auth_verdict = authorized_verdicts[0]
        auth_candidate = cand_map.get(auth_verdict.receipt_id)
        auth_payload = _build_authorized_candidate_payload(auth_verdict, auth_candidate)

        # Linha 6: 1 autorizado, 0 bloqueados, íntegro e privacidade OK -> enviar
        if (
            verdict.unauthorized_count == 0
            and auth_verdict.integrity_ok
            and auth_verdict.bank_privacy_ok
        ):
            return RequestDecision(
                id_pedido=match.id_pedido,
                split=match.split,
                acao="enviar",
                protocolo=auth_verdict.protocol,
                arquivo=auth_verdict.source_file,
                decision_line=6,
                rule_applied="—",
                reason_code="authorized_unique",
                edge_case=False,
                evidence={
                    "selected_candidate": auth_payload,
                },
            )

        # Linhas 7 e 8: 1 autorizado + >= 1 bloqueado
        if verdict.unauthorized_count >= 1:
            all_blocked_unknown_cc = all(
                v.authorization_rule == "COST_CENTER_UNRESOLVED"
                for v in blocked_verdicts
            )
            # Linha 7: bloqueados só por CC desconhecido, íntegro e LGPD OK -> enviar
            if (
                all_blocked_unknown_cc
                and auth_verdict.integrity_ok
                and auth_verdict.bank_privacy_ok
            ):
                return RequestDecision(
                    id_pedido=match.id_pedido,
                    split=match.split,
                    acao="enviar",
                    protocolo=auth_verdict.protocol,
                    arquivo=auth_verdict.source_file,
                    decision_line=7,
                    rule_applied="—",
                    reason_code="authorized_unique_with_unknown_cc_noise",
                    edge_case=True,
                    evidence={
                        "selected_candidate": auth_payload,
                        "ignored_unknown_cc_count": len(blocked_verdicts),
                    },
                )

            # Linha 8: algum bloqueado por outra área -> pedir_informacao (edge)
            # Evidência entregue à Fase 7 contém SOMENTE o candidato autorizado.
            if not all_blocked_unknown_cc:
                return RequestDecision(
                    id_pedido=match.id_pedido,
                    split=match.split,
                    acao="pedir_informacao",
                    protocolo=auth_verdict.protocol,
                    arquivo=None,
                    decision_line=8,
                    rule_applied="3",
                    reason_code="mixed_single_authorized_other_area",
                    edge_case=True,
                    evidence={
                        "authorized_count": 1,
                        "generic_question_required": True,
                        "authorized_candidates": [auth_payload],
                    },
                )

        # Linha 9: authorized_count == 1 com falha de integridade ou LGPD -> escalar
        privacy_failed = not auth_verdict.bank_privacy_ok
        return RequestDecision(
            id_pedido=match.id_pedido,
            split=match.split,
            acao="escalar",
            protocolo=auth_verdict.protocol,
            arquivo=auth_verdict.source_file,
            decision_line=9,
            rule_applied="4" if privacy_failed else "—",
            reason_code="bank_privacy_violation"
            if privacy_failed
            else "integrity_issue",
            edge_case=False,
            evidence={
                "selected_candidate": auth_payload,
                "critical_quality_flags": auth_verdict.critical_quality_flags,
                "has_via_conflict": auth_verdict.has_via_conflict,
                "bank_privacy_ok": auth_verdict.bank_privacy_ok,
            },
        )
