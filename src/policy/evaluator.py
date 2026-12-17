"""Avaliador determinístico que agrega candidatos e regras sem curto-circuito."""

from __future__ import annotations

from datetime import UTC, datetime

from src.matching.schema import RequestMatchResult
from src.policy.rules import (
    evaluate_candidate_verdict,
    evaluate_rule_1_payroll,
    evaluate_rule_2_cost_center_area,
    evaluate_rule_3_ambiguity,
    evaluate_rule_4_bank_privacy,
    evaluate_rule_5_no_receipt,
    evaluate_rule_6_minimum_info,
    evaluate_rule_integrity,
    evaluate_rule_req_01_requester,
    normalize_text_key,
)
from src.policy.schema import (
    CandidateVerdict,
    PolicyConfig,
    PolicyReferenceData,
    PolicyVerdict,
    RuleEvaluation,
)


class PolicyEvaluator:
    """Executa todas as regras da política sobre um `RequestMatchResult`."""

    def __init__(
        self,
        reference: PolicyReferenceData,
        *,
        config: PolicyConfig | None = None,
    ) -> None:
        """Inicializa o avaliador com cadastros oficiais e configuração."""
        self._reference = reference
        self._config = config or PolicyConfig.from_settings()

    @property
    def config(self) -> PolicyConfig:
        """Retorna a configuração ativa do avaliador."""
        return self._config

    def evaluate(
        self,
        match: RequestMatchResult,
        *,
        evaluated_at: str | None = None,
    ) -> PolicyVerdict:
        """Avalia candidatos e todas as regras da política sem curto-circuito."""
        candidate_verdicts: list[CandidateVerdict] = [
            evaluate_candidate_verdict(
                candidate=cand,
                requester=match.requester,
                reference=self._reference,
                config=self._config,
            )
            for cand in match.candidates
        ]

        authorized_count = sum(1 for v in candidate_verdicts if v.authorized)
        unauthorized_count = len(candidate_verdicts) - authorized_count
        candidates_truncated = match.candidate_count > len(match.candidates)

        rule_1 = evaluate_rule_1_payroll(
            candidate_verdicts=candidate_verdicts,
            requester=match.requester,
            config=self._config,
        )
        rule_2 = evaluate_rule_2_cost_center_area(
            candidate_verdicts=candidate_verdicts,
            requester=match.requester,
        )
        rule_3, exposed_truncated = evaluate_rule_3_ambiguity(
            authorized_count=authorized_count,
            candidate_verdicts=candidate_verdicts,
            config=self._config,
            candidates_truncated=candidates_truncated,
        )
        rule_4 = evaluate_rule_4_bank_privacy(candidate_verdicts)
        rule_5 = evaluate_rule_5_no_receipt(
            candidate_count=match.candidate_count,
            search_signals=match.search_signals,
        )
        rule_6 = evaluate_rule_6_minimum_info(match.search_signals)
        rule_req_01 = evaluate_rule_req_01_requester(match.requester)
        rule_integrity = evaluate_rule_integrity(candidate_verdicts)

        rules: list[RuleEvaluation] = [
            rule_1,
            rule_2,
            rule_3,
            rule_4,
            rule_5,
            rule_6,
            rule_req_01,
            rule_integrity,
        ]

        has_permission_violation = unauthorized_count > 0
        has_integrity_issue = any(not v.integrity_ok for v in candidate_verdicts)
        is_compliant = not any(rule.status == "fail" for rule in rules)

        flags = self._collect_flags(
            match=match,
            candidate_verdicts=candidate_verdicts,
            authorized_count=authorized_count,
            unauthorized_count=unauthorized_count,
            candidates_truncated=candidates_truncated,
            exposed_truncated=exposed_truncated,
            has_integrity_issue=has_integrity_issue,
        )

        timestamp = evaluated_at or datetime.now(UTC).isoformat()

        return PolicyVerdict(
            id_pedido=match.id_pedido,
            split=match.split,
            candidate_verdicts=candidate_verdicts,
            authorized_count=authorized_count,
            unauthorized_count=unauthorized_count,
            candidates_truncated=candidates_truncated,
            exposed_truncated=exposed_truncated,
            rules=rules,
            flags=flags,
            is_compliant=is_compliant,
            has_permission_violation=has_permission_violation,
            has_integrity_issue=has_integrity_issue,
            created_at=timestamp,
        )

    @staticmethod
    def _collect_flags(
        *,
        match: RequestMatchResult,
        candidate_verdicts: list[CandidateVerdict],
        authorized_count: int,
        unauthorized_count: int,
        candidates_truncated: bool,
        exposed_truncated: bool,
        has_integrity_issue: bool,
    ) -> list[str]:
        """Monta lista determinística de sinais e divergências para auditoria."""
        flags: list[str] = []

        if match.search_signals.is_payroll_request and any(
            not v.is_payroll for v in candidate_verdicts
        ):
            flags.append("payroll_request_non_payroll_candidate")

        requester_area_key = normalize_text_key(match.requester.area)
        if requester_area_key == "financas":
            has_non_payroll_cand = any(not v.is_payroll for v in candidate_verdicts)
            if has_non_payroll_cand or (
                not candidate_verdicts and not match.search_signals.is_payroll_request
            ):
                flags.append("finance_requester_non_payroll")

        if candidates_truncated:
            flags.append("candidates_truncated")

        if exposed_truncated:
            flags.append("exposed_truncated")

        if authorized_count > 0 and unauthorized_count > 0:
            flags.append("mixed_authorization")

        if any(v.cost_center_source == "supplier_fallback" for v in candidate_verdicts):
            flags.append("supplier_fallback_used")

        if any(
            v.effective_cost_center is None or v.cost_center_area is None
            for v in candidate_verdicts
        ):
            flags.append("cost_center_unresolved")

        if match.search_signals.is_out_of_scope:
            flags.append("out_of_scope_request")

        if not match.requester.requester_verified or not (
            match.requester.area and match.requester.area.strip()
        ):
            flags.append("requester_unverified")

        if any(not v.bank_privacy_ok for v in candidate_verdicts):
            flags.append("bank_privacy_violation")

        if has_integrity_issue:
            flags.append("integrity_issue")

        return flags
