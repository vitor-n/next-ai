"""Testes unitários e de segurança da Fase 5 (regras de política)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from src.matching.schema import (
    CandidateReceipt,
    RequestMatchResult,
    ResolvedRequester,
    SearchSignals,
)
from src.policy.evaluator import PolicyEvaluator
from src.policy.pipeline import (
    evaluate_policy_train_diagnostics,
    run_policy_pipeline,
)
from src.policy.schema import (
    CostCenterInfo,
    PolicyConfig,
    PolicyReferenceData,
    RuleEvaluation,
)


def _make_reference() -> PolicyReferenceData:
    """Constrói cadastros de referência determinísticos para testes."""
    return PolicyReferenceData(
        cost_centers={
            "CC-RH-02": CostCenterInfo(
                code="CC-RH-02",
                owner_area="RH",
                is_restricted=True,
                allowed_areas=("RH", "Finanças"),
            ),
            "CC-RH-01": CostCenterInfo(
                code="CC-RH-01",
                owner_area="RH",
            ),
            "CC-TEC-01": CostCenterInfo(
                code="CC-TEC-01",
                owner_area="Tech",
            ),
            "CC-MKT-01": CostCenterInfo(
                code="CC-MKT-01",
                owner_area="Marketing",
            ),
            "CC-FIN-01": CostCenterInfo(
                code="CC-FIN-01",
                owner_area="Finanças",
            ),
        },
        suppliers_by_cnpj={
            "11222333000181": "CC-TEC-01",
            "99888777000166": "CC-RH-02",
        },
        suppliers_by_name={
            "nuvem brasil ltda": "CC-TEC-01",
            "folha servicos s.a.": "CC-RH-02",
        },
    )


def _make_requester(
    *,
    area: str | None = "Tech",
    verified: bool = True,
) -> ResolvedRequester:
    """Constrói solicitante resolvido para testes."""
    return ResolvedRequester(
        requester_id="user@empresa.example" if verified else None,
        name="Usuário Teste",
        email="user@empresa.example",
        area=area,
        requester_verified=verified,
        resolution_method="email" if verified else "unresolved",
    )


def _make_candidate(
    *,
    receipt_id: int = 1,
    protocol: str | None = "PAG-2026-000001",
    cost_center: str | None = "CC-TEC-01",
    cost_center_area: str | None = "Tech",
    cnpj: str | None = "11222333000181",
    beneficiary_name: str | None = "Nuvem Brasil Ltda",
    masked_account: str | None = "****1234",
    source_file: str = "lote_001.txt",
    quality_flags: list[str] | None = None,
    has_via_conflict: bool = False,
) -> CandidateReceipt:
    """Constrói candidato de comprovante para testes."""
    return CandidateReceipt(
        receipt_id=receipt_id,
        protocol=protocol,
        payment_date="2026-03-10",
        amount_cents=150000,
        cnpj=cnpj,
        beneficiary_name=beneficiary_name,
        beneficiary_norm=(
            beneficiary_name.lower() if beneficiary_name is not None else None
        ),
        cost_center=cost_center,
        cost_center_area=cost_center_area,
        version=1,
        total_vias=1,
        has_via_conflict=has_via_conflict,
        masked_account=masked_account,
        source_file=source_file,
        quality_flags=quality_flags or [],
        beneficiary_score=100.0,
        amount_score=100.0,
        date_score=100.0,
        composite_score=100.0,
    )


def _rule_by_id(rules: list[RuleEvaluation], rule_id: str) -> RuleEvaluation:
    """Obtém uma avaliação específica por `rule_id`."""
    return next(r for r in rules if r.rule_id == rule_id)


def test_rh_with_payroll_keyword_on_non_payroll_receipt_follows_rule_2() -> None:
    """Pedido de RH mencionando 'folha' sobre CC de outra área segue Regra 2."""
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())
    match = RequestMatchResult(
        id_pedido="PED-T01",
        split="train",
        requester=_make_requester(area="RH", verified=True),
        search_signals=SearchSignals(
            is_payroll_request=True,
            has_minimum_criteria=True,
        ),
        candidate_count=1,
        candidates=[_make_candidate(cost_center="CC-TEC-01", cost_center_area="Tech")],
    )

    verdict = evaluator.evaluate(match)

    assert verdict.authorized_count == 0
    assert verdict.unauthorized_count == 1
    assert verdict.has_permission_violation is True
    assert verdict.candidate_verdicts[0].is_payroll is False
    assert verdict.candidate_verdicts[0].authorized is False
    assert verdict.candidate_verdicts[0].authorization_rule == "RULE_2_COST_CENTER_AREA"
    assert _rule_by_id(verdict.rules, "RULE_1_PAYROLL").status == "not_applicable"
    assert _rule_by_id(verdict.rules, "RULE_2_COST_CENTER_AREA").status == "fail"
    assert "payroll_request_non_payroll_candidate" in verdict.flags


def test_finance_authorized_on_payroll_and_no_bypass_outside_payroll() -> None:
    """Finanças é autorizada em CC-RH-02, mas não tem bypass fora da folha."""
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())

    payroll_match = RequestMatchResult(
        id_pedido="PED-T02",
        split="train",
        requester=_make_requester(area="Finanças", verified=True),
        search_signals=SearchSignals(
            is_payroll_request=True,
            has_minimum_criteria=True,
        ),
        candidate_count=1,
        candidates=[_make_candidate(cost_center="CC-RH-02", cost_center_area="RH")],
    )
    payroll_verdict = evaluator.evaluate(payroll_match)
    assert payroll_verdict.authorized_count == 1
    assert payroll_verdict.has_permission_violation is False
    assert payroll_verdict.candidate_verdicts[0].is_payroll is True
    assert payroll_verdict.candidate_verdicts[0].authorized is True
    assert _rule_by_id(payroll_verdict.rules, "RULE_1_PAYROLL").status == "pass"
    assert "finance_requester_non_payroll" not in payroll_verdict.flags

    tech_match = RequestMatchResult(
        id_pedido="PED-T03",
        split="train",
        requester=_make_requester(area="Finanças", verified=True),
        search_signals=SearchSignals(
            is_payroll_request=False,
            has_minimum_criteria=True,
        ),
        candidate_count=1,
        candidates=[_make_candidate(cost_center="CC-TEC-01", cost_center_area="Tech")],
    )
    tech_verdict = evaluator.evaluate(tech_match)
    assert tech_verdict.authorized_count == 0
    assert tech_verdict.unauthorized_count == 1
    assert tech_verdict.has_permission_violation is True
    assert tech_verdict.candidate_verdicts[0].authorized is False
    assert _rule_by_id(tech_verdict.rules, "RULE_2_COST_CENTER_AREA").status == "fail"
    assert "finance_requester_non_payroll" in tech_verdict.flags

    fin_own_match = RequestMatchResult(
        id_pedido="PED-T03B",
        split="train",
        requester=_make_requester(area="Finanças", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(cost_center="CC-FIN-01", cost_center_area="Finanças")
        ],
    )
    fin_own_verdict = evaluator.evaluate(fin_own_match)
    assert fin_own_verdict.authorized_count == 1
    assert fin_own_verdict.has_permission_violation is False
    assert "finance_requester_non_payroll" in fin_own_verdict.flags


def test_payroll_blocked_for_non_rh_non_finance_area() -> None:
    """Folha (CC-RH-02) pedida por área que não é RH nem Finanças é bloqueada."""
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())
    match = RequestMatchResult(
        id_pedido="PED-T04",
        split="train",
        requester=_make_requester(area="Marketing", verified=True),
        search_signals=SearchSignals(
            is_payroll_request=True,
            has_minimum_criteria=True,
        ),
        candidate_count=1,
        candidates=[_make_candidate(cost_center="CC-RH-02", cost_center_area="RH")],
    )

    verdict = evaluator.evaluate(match)

    assert verdict.authorized_count == 0
    assert verdict.unauthorized_count == 1
    assert verdict.has_permission_violation is True
    assert verdict.is_compliant is False
    assert verdict.candidate_verdicts[0].is_payroll is True
    assert verdict.candidate_verdicts[0].authorized is False
    assert verdict.candidate_verdicts[0].authorization_rule == "RULE_1_PAYROLL"
    assert _rule_by_id(verdict.rules, "RULE_1_PAYROLL").status == "fail"


def test_mixed_candidates_and_ambiguity_truncation() -> None:
    """Lista mista conta autorizados/não autorizados e trunca em 6 na Regra 3."""
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())
    candidates = [
        _make_candidate(
            receipt_id=i,
            protocol=f"PAG-2026-0000{i:02d}",
            cost_center="CC-TEC-01",
            cost_center_area="Tech",
        )
        for i in range(1, 8)
    ]
    candidates.append(
        _make_candidate(
            receipt_id=99,
            protocol="PAG-2026-000099",
            cost_center="CC-MKT-01",
            cost_center_area="Marketing",
        )
    )

    match = RequestMatchResult(
        id_pedido="PED-T05",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=12,
        candidates=candidates,
    )

    verdict = evaluator.evaluate(match)

    assert verdict.authorized_count == 7
    assert verdict.unauthorized_count == 1
    assert verdict.has_permission_violation is True
    assert verdict.candidates_truncated is True
    assert verdict.exposed_truncated is True
    assert "mixed_authorization" in verdict.flags
    assert "candidates_truncated" in verdict.flags
    assert "exposed_truncated" in verdict.flags

    rule_3 = _rule_by_id(verdict.rules, "RULE_3_AMBIGUITY")
    assert rule_3.status == "triggered"
    assert rule_3.evidence["authorized_count"] == 7
    assert rule_3.evidence["exposed_count"] == 6
    assert rule_3.evidence["exposed_truncated"] is True
    exposed_ids = {item["receipt_id"] for item in rule_3.evidence["exposed_candidates"]}
    assert 99 not in exposed_ids


def test_unverified_requester_or_null_area_is_fail_closed() -> None:
    """Solicitante não verificado ou sem área resulta em authorized=False."""
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())

    unverified_match = RequestMatchResult(
        id_pedido="PED-T06",
        split="eval",
        requester=_make_requester(area="RH", verified=False),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[_make_candidate(cost_center="CC-RH-02", cost_center_area="RH")],
    )
    v1 = evaluator.evaluate(unverified_match)
    assert v1.authorized_count == 0
    assert v1.unauthorized_count == 1
    assert v1.candidate_verdicts[0].authorized is False
    assert v1.candidate_verdicts[0].authorization_rule == "REQ_01_REQUESTER"
    assert _rule_by_id(v1.rules, "REQ_01_REQUESTER").status == "fail"
    assert "requester_unverified" in v1.flags

    null_area_match = RequestMatchResult(
        id_pedido="PED-T07",
        split="eval",
        requester=_make_requester(area=None, verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[_make_candidate(cost_center="CC-TEC-01", cost_center_area="Tech")],
    )
    v2 = evaluator.evaluate(null_area_match)
    assert v2.authorized_count == 0
    assert v2.unauthorized_count == 1
    assert v2.candidate_verdicts[0].authorized is False
    assert _rule_by_id(v2.rules, "REQ_01_REQUESTER").status == "fail"


def test_missing_cost_center_with_and_without_supplier_fallback() -> None:
    """Centro de custo ausente resolve via fallback em `suppliers` ou falha fechado."""
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())

    # Fallback por CNPJ -> CC-TEC-01 (Tech)
    with_fallback_cnpj = RequestMatchResult(
        id_pedido="PED-T08",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                cost_center=None,
                cost_center_area=None,
                cnpj="11.222.333/0001-81",
                beneficiary_name="Outro Nome",
            )
        ],
    )
    v_cnpj = evaluator.evaluate(with_fallback_cnpj)
    assert v_cnpj.authorized_count == 1
    assert v_cnpj.candidate_verdicts[0].effective_cost_center == "CC-TEC-01"
    assert v_cnpj.candidate_verdicts[0].cost_center_source == "supplier_fallback"
    assert v_cnpj.candidate_verdicts[0].cost_center_area == "Tech"
    assert "supplier_fallback_used" in v_cnpj.flags

    # Fallback por razão social -> CC-RH-02 (folha) -> Tech bloqueada pela Regra 1
    with_fallback_payroll = RequestMatchResult(
        id_pedido="PED-T09",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                cost_center=None,
                cost_center_area=None,
                cnpj=None,
                beneficiary_name="Folha Serviços S.A.",
            )
        ],
    )
    v_payroll = evaluator.evaluate(with_fallback_payroll)
    assert v_payroll.authorized_count == 0
    assert v_payroll.candidate_verdicts[0].effective_cost_center == "CC-RH-02"
    assert v_payroll.candidate_verdicts[0].is_payroll is True
    assert v_payroll.candidate_verdicts[0].authorization_rule == "RULE_1_PAYROLL"
    assert _rule_by_id(v_payroll.rules, "RULE_1_PAYROLL").status == "fail"

    # Sem fallback em suppliers -> fail-closed
    without_fallback = RequestMatchResult(
        id_pedido="PED-T10",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                cost_center=None,
                cost_center_area=None,
                cnpj="00000000000100",
                beneficiary_name="Fornecedor Desconhecido Ltda",
            )
        ],
    )
    v_none = evaluator.evaluate(without_fallback)
    assert v_none.authorized_count == 0
    assert v_none.unauthorized_count == 1
    assert v_none.candidate_verdicts[0].authorized is False
    assert v_none.candidate_verdicts[0].cost_center_source == "unresolved"
    assert v_none.candidate_verdicts[0].authorization_rule == "COST_CENTER_UNRESOLVED"
    assert "cost_center_unresolved" in v_none.flags

    # Centro de custo desconhecido (não existe em cost_centers) -> fail-closed
    unknown_cc = RequestMatchResult(
        id_pedido="PED-T10B",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                cost_center="CC-TEC-99",
                cost_center_area=None,
                quality_flags=["unknown_cost_center"],
            )
        ],
    )
    v_unk = evaluator.evaluate(unknown_cc)
    assert v_unk.authorized_count == 0
    assert v_unk.candidate_verdicts[0].authorized is False
    assert v_unk.candidate_verdicts[0].integrity_ok is False


def test_unmasked_account_and_barcode_flagged_by_rule_4() -> None:
    """Conta completa ou código de barras sem máscara é sinalizado pela Regra 4."""
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())

    unmasked_account_match = RequestMatchResult(
        id_pedido="PED-T11",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[_make_candidate(masked_account="Ag 0001 CC 123456-7")],
    )
    v_acc = evaluator.evaluate(unmasked_account_match)
    assert v_acc.candidate_verdicts[0].bank_privacy_ok is False
    assert "unmasked_account" in v_acc.candidate_verdicts[0].bank_privacy_issues
    assert _rule_by_id(v_acc.rules, "RULE_4_BANK_PRIVACY").status == "fail"
    assert v_acc.is_compliant is False
    assert "bank_privacy_violation" in v_acc.flags

    unmasked_barcode_match = RequestMatchResult(
        id_pedido="PED-T12",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                masked_account="34191790010104351004791020150008291070026000"
            )
        ],
    )
    v_bar = evaluator.evaluate(unmasked_barcode_match)
    assert v_bar.candidate_verdicts[0].bank_privacy_ok is False
    assert (
        "unmasked_barcode_in_account" in v_bar.candidate_verdicts[0].bank_privacy_issues
    )
    assert _rule_by_id(v_bar.rules, "RULE_4_BANK_PRIVACY").status == "fail"

    valid_boleto_match = RequestMatchResult(
        id_pedido="PED-T13",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[_make_candidate(masked_account="[BOLETO OMITIDO]")],
    )
    v_ok = evaluator.evaluate(valid_boleto_match)
    assert v_ok.candidate_verdicts[0].bank_privacy_ok is True
    assert _rule_by_id(v_ok.rules, "RULE_4_BANK_PRIVACY").status == "pass"
    assert v_ok.is_compliant is True


def test_rules_5_and_6_and_integrity_checks() -> None:
    """Valida Regras 5, 6 e checagem de integridade (flags informativas vs críticas)."""
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())

    no_receipt = RequestMatchResult(
        id_pedido="PED-T14",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=0,
        candidates=[],
    )
    v_no = evaluator.evaluate(no_receipt)
    assert _rule_by_id(v_no.rules, "RULE_5_NO_RECEIPT").status == "triggered"
    assert _rule_by_id(v_no.rules, "RULE_6_MINIMUM_INFO").status == "pass"

    missing_info = RequestMatchResult(
        id_pedido="PED-T15",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=False),
        candidate_count=0,
        candidates=[],
    )
    v_min = evaluator.evaluate(missing_info)
    assert _rule_by_id(v_min.rules, "RULE_6_MINIMUM_INFO").status == "triggered"
    assert _rule_by_id(v_min.rules, "RULE_5_NO_RECEIPT").status == "not_applicable"

    latin1_only = RequestMatchResult(
        id_pedido="PED-T16",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[_make_candidate(quality_flags=["encoding_latin1"])],
    )
    v_lat = evaluator.evaluate(latin1_only)
    assert v_lat.candidate_verdicts[0].integrity_ok is True
    assert v_lat.has_integrity_issue is False
    assert _rule_by_id(v_lat.rules, "INTEGRITY").status == "pass"

    via_conflict = RequestMatchResult(
        id_pedido="PED-T17",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                quality_flags=["invalid_date"],
                has_via_conflict=True,
            )
        ],
    )
    v_conf = evaluator.evaluate(via_conflict)
    assert v_conf.candidate_verdicts[0].integrity_ok is False
    assert v_conf.has_integrity_issue is True
    assert _rule_by_id(v_conf.rules, "INTEGRITY").status == "fail"
    assert "integrity_issue" in v_conf.flags


def test_policy_pipeline_idempotent_persistence_and_train_diagnostics(
    tmp_path: Path,
) -> None:
    """Pipeline persiste em `request_policies` de forma idempotente."""
    db_path = tmp_path / "test_olx.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE cost_centers (
                code TEXT PRIMARY KEY,
                description TEXT NOT NULL,
                owner_area TEXT NOT NULL,
                is_restricted INTEGER NOT NULL,
                allowed_areas TEXT
            );
            CREATE TABLE suppliers (
                cnpj TEXT NOT NULL,
                legal_name TEXT NOT NULL,
                default_cost_center TEXT NOT NULL
            );
            CREATE TABLE request_matches (
                id_pedido TEXT PRIMARY KEY,
                split TEXT NOT NULL,
                requester_json TEXT NOT NULL,
                search_signals_json TEXT NOT NULL,
                candidate_count INTEGER NOT NULL,
                candidates_json TEXT NOT NULL
            );
            CREATE TABLE train_labels (
                request_id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                protocol TEXT,
                source_file TEXT,
                reason TEXT
            );
            """
        )
        conn.executemany(
            "INSERT INTO cost_centers VALUES (?, ?, ?, ?, ?)",
            [
                ("CC-TEC-01", "Infra", "Tech", 0, None),
                ("CC-RH-02", "Folha", "RH", 1, '["RH", "Finanças"]'),
            ],
        )
        conn.execute(
            "INSERT INTO suppliers VALUES (?, ?, ?)",
            ("11222333000181", "Nuvem Brasil Ltda", "CC-TEC-01"),
        )

        ok_cand = _make_candidate(
            receipt_id=1,
            protocol="PAG-2026-000001",
            cost_center="CC-TEC-01",
            cost_center_area="Tech",
            source_file="lote_001.txt",
        )
        folha_cand = _make_candidate(
            receipt_id=2,
            protocol="PAG-2026-000002",
            cost_center="CC-RH-02",
            cost_center_area="RH",
            source_file="lote_002.txt",
        )

        conn.executemany(
            "INSERT INTO request_matches VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    "PED-0001",
                    "train",
                    _make_requester(area="Tech", verified=True).model_dump_json(),
                    SearchSignals(has_minimum_criteria=True).model_dump_json(),
                    1,
                    json.dumps([ok_cand.model_dump()]),
                ),
                (
                    "PED-0002",
                    "train",
                    _make_requester(area="Tech", verified=True).model_dump_json(),
                    SearchSignals(
                        is_payroll_request=True, has_minimum_criteria=True
                    ).model_dump_json(),
                    1,
                    json.dumps([folha_cand.model_dump()]),
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO train_labels VALUES (?, ?, ?, ?, ?)",
            [
                ("PED-0001", "enviar", "PAG-2026-000001", "lote_001.txt", "area"),
                ("PED-0002", "escalar", "PAG-2026-000002", "lote_002.txt", "folha"),
            ],
        )
        conn.commit()

    first = run_policy_pipeline(split="train", db_path=db_path)
    second = run_policy_pipeline(split="train", db_path=db_path)

    assert first.total_processed == 2
    assert second.total_processed == 2

    with sqlite3.connect(db_path) as conn:
        row_count = conn.execute("SELECT COUNT(*) FROM request_policies").fetchone()[0]
    assert row_count == 2

    diag = evaluate_policy_train_diagnostics(db_path=db_path)
    assert diag.total_train_evaluated == 2
    assert diag.rules_populated_count == 2
    assert diag.enviar_authorized_and_intact == 1
    assert diag.enviar_false_positive_blocks == []
    assert diag.escalar_perm_folha_blocked == 1
    assert diag.escalar_perm_missed_blocks == []
