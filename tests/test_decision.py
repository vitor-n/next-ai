"""Testes unitários e de integração da Fase 6 (decisão de roteamento)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from src.config import PROJECT_ROOT, settings
from src.decision.pipeline import (
    evaluate_decision_train_diagnostics,
    run_decision_pipeline,
)
from src.decision.router import DecisionRouter
from src.decision.schema import DecisionConfig
from src.matching.schema import (
    CandidateReceipt,
    RequestMatchResult,
    ResolvedRequester,
    SearchSignals,
)
from src.policy.evaluator import PolicyEvaluator
from src.policy.schema import (
    CostCenterInfo,
    PolicyConfig,
    PolicyReferenceData,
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
            "CC-TEC-01": CostCenterInfo(code="CC-TEC-01", owner_area="Tech"),
            "CC-MKT-01": CostCenterInfo(code="CC-MKT-01", owner_area="Marketing"),
        },
        suppliers_by_cnpj={},
        suppliers_by_name={},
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
    source_file: str = "lote_001.txt",
    quality_flags: list[str] | None = None,
    has_via_conflict: bool = False,
    masked_account: str = "****1234",
    composite_score: float = 100.0,
) -> CandidateReceipt:
    """Constrói candidato de comprovante para testes."""
    return CandidateReceipt(
        receipt_id=receipt_id,
        protocol=protocol,
        payment_date="2026-03-10",
        amount_cents=150000,
        cnpj="11222333000181",
        beneficiary_name="Fornecedor Exemplo Ltda",
        beneficiary_norm="fornecedor exemplo ltda",
        cost_center=cost_center,
        cost_center_area=cost_center_area,
        version=1,
        total_vias=1,
        has_via_conflict=has_via_conflict,
        masked_account=masked_account,
        source_file=source_file,
        quality_flags=quality_flags or [],
        beneficiary_score=composite_score,
        amount_score=composite_score,
        date_score=composite_score,
        composite_score=composite_score,
    )


def _evaluate_and_route(match: RequestMatchResult):
    """Executa Fase 5 + Fase 6 em memória para um `RequestMatchResult`."""
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())
    router = DecisionRouter(config=DecisionConfig())
    verdict = evaluator.evaluate(match)
    return router.route(match, verdict)


def test_line_1_unverified_requester_escalates() -> None:
    """Linha 1: solicitante não verificado resulta em `escalar`."""
    match = RequestMatchResult(
        id_pedido="PED-D01",
        split="eval",
        requester=_make_requester(area="Tech", verified=False),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[_make_candidate()],
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 1
    assert decision.acao == "escalar"
    assert decision.rule_applied == "1 e 2"
    assert decision.reason_code == "requester_unverified"
    assert decision.protocolo is None
    assert decision.arquivo is None
    assert decision.edge_case is False


def test_line_2_missing_minimum_criteria_asks_info() -> None:
    """Linha 2: `has_minimum_criteria == False` (Regra 6) precede Regra 3."""
    match = RequestMatchResult(
        id_pedido="PED-D02",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=False),
        candidate_count=5,
        candidates=[
            _make_candidate(receipt_id=i, protocol=f"PAG-2026-00000{i}")
            for i in range(1, 6)
        ],
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 2
    assert decision.acao == "pedir_informacao"
    assert decision.rule_applied == "6"
    assert decision.reason_code == "missing_minimum_criteria"
    assert decision.protocolo is None
    assert decision.arquivo is None


def test_line_3_zero_candidates_escalates() -> None:
    """Linha 3: `candidate_count == 0` resulta em `escalar` (Regra 5)."""
    match = RequestMatchResult(
        id_pedido="PED-D03",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=0,
        candidates=[],
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 3
    assert decision.acao == "escalar"
    assert decision.rule_applied == "5"
    assert decision.reason_code == "no_receipt_found"
    assert decision.protocolo is None
    assert decision.arquivo is None


def test_line_4_all_blocked_escalates_with_top_score_protocol_and_file() -> None:
    """Linha 4: `authorized_count == 0` escala com protocolo/arquivo de maior score."""
    match = RequestMatchResult(
        id_pedido="PED-D04",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=2,
        candidates=[
            _make_candidate(
                receipt_id=10,
                protocol="PAG-2026-000010",
                cost_center="CC-MKT-01",
                cost_center_area="Marketing",
                source_file="lote_low.txt",
                composite_score=85.0,
            ),
            _make_candidate(
                receipt_id=11,
                protocol="PAG-2026-000011",
                cost_center="CC-RH-02",
                cost_center_area="RH",
                source_file="lote_top.txt",
                composite_score=99.0,
            ),
        ],
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 4
    assert decision.acao == "escalar"
    assert decision.rule_applied == "1"
    assert decision.reason_code == "permission_denied_payroll"
    assert decision.protocolo == "PAG-2026-000011"
    assert decision.arquivo == "lote_top.txt"
    assert decision.evidence["do_not_expose_to_requester"] is True


def test_line_5_multiple_authorized_mixed_list_asks_info_without_leak() -> None:
    """Linha 5 com lista mista: `pedir_informacao` sem vazar bloqueados."""
    candidates = [
        _make_candidate(
            receipt_id=i,
            protocol=f"PAG-2026-00000{i}",
            cost_center="CC-TEC-01",
            cost_center_area="Tech",
        )
        for i in range(7, 0, -1)
    ]
    candidates.append(
        _make_candidate(
            receipt_id=99,
            protocol="PAG-2026-999999",
            cost_center="CC-MKT-01",
            cost_center_area="Marketing",
            source_file="secreto_mkt.txt",
        )
    )
    match = RequestMatchResult(
        id_pedido="PED-D05",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=8,
        candidates=candidates,
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 5
    assert decision.acao == "pedir_informacao"
    assert decision.rule_applied == "3"
    assert decision.arquivo is None
    assert decision.protocolo == (
        "PAG-2026-000001 | PAG-2026-000002 | PAG-2026-000003 | "
        "PAG-2026-000004 | PAG-2026-000005 | PAG-2026-000006 | ..."
    )
    assert "PAG-2026-999999" not in json.dumps(decision.evidence)
    assert "secreto_mkt.txt" not in json.dumps(decision.evidence)


def test_line_6_single_authorized_clean_sends() -> None:
    """Linha 6: 1 autorizado, 0 bloqueados, íntegro resulta em `enviar`."""
    match = RequestMatchResult(
        id_pedido="PED-D06",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                receipt_id=1,
                protocol="PAG-2026-000001",
                cost_center="CC-TEC-01",
                cost_center_area="Tech",
                source_file="lote_001.txt",
            )
        ],
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 6
    assert decision.acao == "enviar"
    assert decision.protocolo == "PAG-2026-000001"
    assert decision.arquivo == "lote_001.txt"
    assert decision.edge_case is False


def test_line_7_unknown_cc_noise_with_single_authorized_sends_edge_case() -> None:
    """Linha 7: CC desconhecido + 1 autorizado resulta em `enviar` (`edge_case`)."""
    match = RequestMatchResult(
        id_pedido="PED-D07",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=2,
        candidates=[
            _make_candidate(
                receipt_id=1,
                protocol="PAG-2026-000001",
                cost_center="CC-TEC-01",
                cost_center_area="Tech",
                source_file="lote_ok.txt",
            ),
            _make_candidate(
                receipt_id=2,
                protocol="PAG-2026-000002",
                cost_center="CC-FAC-97",
                cost_center_area=None,
                source_file="lote_noise.txt",
                quality_flags=["unknown_cost_center"],
            ),
        ],
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 7
    assert decision.acao == "enviar"
    assert decision.edge_case is True
    assert decision.protocolo == "PAG-2026-000001"
    assert decision.arquivo == "lote_ok.txt"
    assert decision.evidence["ignored_unknown_cc_count"] == 1
    assert "PAG-2026-000002" not in json.dumps(decision.evidence)


def test_line_6_bank_privacy_violation_escalates_instead_of_sending() -> None:
    """Candidato autorizado com conta não mascarada escala pela Regra 4."""
    match = RequestMatchResult(
        id_pedido="PED-D06-PRIV",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                receipt_id=1,
                protocol="PAG-2026-000001",
                cost_center="CC-TEC-01",
                cost_center_area="Tech",
                source_file="lote_001.txt",
                masked_account="123456-7",
            )
        ],
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 9
    assert decision.acao == "escalar"
    assert decision.rule_applied == "4"
    assert decision.reason_code == "bank_privacy_violation"
    assert decision.evidence["bank_privacy_ok"] is False


def test_line_8_other_area_with_single_authorized_asks_info_without_leak() -> None:
    """Linha 8: 1 autorizado + 1 de outra área pede informação sem expor bloqueado."""
    match = RequestMatchResult(
        id_pedido="PED-D08",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=2,
        candidates=[
            _make_candidate(
                receipt_id=1,
                protocol="PAG-2026-000001",
                cost_center="CC-TEC-01",
                cost_center_area="Tech",
                source_file="lote_tech.txt",
            ),
            _make_candidate(
                receipt_id=2,
                protocol="PAG-2026-888888",
                cost_center="CC-MKT-01",
                cost_center_area="Marketing",
                source_file="lote_mkt_privado.txt",
            ),
        ],
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 8
    assert decision.acao == "pedir_informacao"
    assert decision.rule_applied == "3"
    assert decision.edge_case is True
    assert decision.arquivo is None
    evidence_str = json.dumps(decision.evidence)
    assert "PAG-2026-000001" in evidence_str
    assert "PAG-2026-888888" not in evidence_str
    assert "lote_mkt_privado.txt" not in evidence_str
    assert "Marketing" not in evidence_str
    assert len(decision.evidence["authorized_candidates"]) == 1


def test_line_9_integrity_issue_escalates() -> None:
    """Linha 9: `authorized_count == 1` com `integrity_ok == False` escala."""
    match = RequestMatchResult(
        id_pedido="PED-D09",
        split="eval",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                receipt_id=1,
                protocol="PAG-2026-000009",
                cost_center="CC-TEC-01",
                cost_center_area="Tech",
                source_file="lote_corrupt.txt",
                quality_flags=["invalid_date"],
            )
        ],
    )
    decision = _evaluate_and_route(match)

    assert decision.decision_line == 9
    assert decision.acao == "escalar"
    assert decision.reason_code == "integrity_issue"
    assert decision.protocolo == "PAG-2026-000009"
    assert decision.arquivo == "lote_corrupt.txt"


def test_decision_pipeline_idempotent_persistence_and_diagnostics(
    tmp_path: Path,
) -> None:
    """Pipeline persiste em `request_decisions` de forma idempotente."""
    db_path = tmp_path / "test_decision.db"
    evaluator = PolicyEvaluator(_make_reference(), config=PolicyConfig())

    match_ok = RequestMatchResult(
        id_pedido="PED-0001",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[_make_candidate(protocol="PAG-2026-000001", source_file="f1.txt")],
    )
    match_perm = RequestMatchResult(
        id_pedido="PED-0002",
        split="train",
        requester=_make_requester(area="Tech", verified=True),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                receipt_id=2,
                protocol="PAG-2026-000002",
                cost_center="CC-RH-02",
                cost_center_area="RH",
                source_file="f2.txt",
            )
        ],
    )

    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE request_matches (
                id_pedido TEXT PRIMARY KEY,
                split TEXT NOT NULL,
                requester_json TEXT NOT NULL,
                search_signals_json TEXT NOT NULL,
                candidate_count INTEGER NOT NULL,
                candidates_json TEXT NOT NULL
            );
            CREATE TABLE request_policies (
                id_pedido TEXT PRIMARY KEY,
                split TEXT NOT NULL,
                candidate_verdicts_json TEXT NOT NULL,
                authorized_count INTEGER NOT NULL,
                unauthorized_count INTEGER NOT NULL,
                candidates_truncated INTEGER NOT NULL,
                exposed_truncated INTEGER NOT NULL,
                rules_json TEXT NOT NULL,
                flags_json TEXT NOT NULL,
                is_compliant INTEGER NOT NULL,
                has_permission_violation INTEGER NOT NULL,
                has_integrity_issue INTEGER NOT NULL,
                created_at TEXT NOT NULL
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
        for m in (match_ok, match_perm):
            v = evaluator.evaluate(m)
            conn.execute(
                "INSERT INTO request_matches VALUES (?, ?, ?, ?, ?, ?)",
                (
                    m.id_pedido,
                    m.split,
                    m.requester.model_dump_json(),
                    m.search_signals.model_dump_json(),
                    m.candidate_count,
                    json.dumps([c.model_dump() for c in m.candidates]),
                ),
            )
            conn.execute(
                """
                INSERT INTO request_policies VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    v.id_pedido,
                    v.split,
                    json.dumps([cv.model_dump() for cv in v.candidate_verdicts]),
                    v.authorized_count,
                    v.unauthorized_count,
                    int(v.candidates_truncated),
                    int(v.exposed_truncated),
                    json.dumps([r.model_dump() for r in v.rules]),
                    json.dumps(v.flags),
                    int(v.is_compliant),
                    int(v.has_permission_violation),
                    int(v.has_integrity_issue),
                    v.created_at,
                ),
            )

        conn.executemany(
            "INSERT INTO train_labels VALUES (?, ?, ?, ?, ?)",
            [
                ("PED-0001", "enviar", "PAG-2026-000001", "f1.txt", "area"),
                ("PED-0002", "escalar", "PAG-2026-000002", "f2.txt", "folha"),
            ],
        )
        conn.commit()

    first = run_decision_pipeline(split="train", db_path=db_path)
    second = run_decision_pipeline(split="train", db_path=db_path)
    assert first.total_processed == 2
    assert second.total_processed == 2

    diag = evaluate_decision_train_diagnostics(db_path=db_path)
    assert diag.action_exact_hits == 2
    assert diag.fatal_enviar_on_perm_escalar == []
    assert diag.enviar_proto_file_hits == 1
    assert diag.escalar_perm_proto_file_hits == 1


def test_real_db_eval_counts_consistent_across_all_phases() -> None:
    """Garante contagem igual (eval=7.800, train=200) em todas as fases do olx.db."""
    db_path = PROJECT_ROOT / str(settings.db_path)
    if not db_path.exists():
        pytest.skip("Banco `data/processed/olx.db` não presente neste ambiente.")

    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        required = {
            "requests",
            "request_extractions",
            "request_matches",
            "request_policies",
            "request_decisions",
        }
        if not required.issubset(tables):
            pytest.skip("Nem todas as tabelas de pipeline estão populadas em olx.db.")

        counts_eval = {
            "requests": conn.execute(
                "SELECT COUNT(*) FROM requests WHERE is_train = 0"
            ).fetchone()[0],
            "request_extractions": conn.execute(
                """
                SELECT COUNT(*) FROM request_extractions e
                JOIN requests r ON r.request_id = e.request_id
                WHERE r.is_train = 0
                """
            ).fetchone()[0],
            "request_matches": conn.execute(
                "SELECT COUNT(*) FROM request_matches WHERE split = 'eval'"
            ).fetchone()[0],
            "request_policies": conn.execute(
                "SELECT COUNT(*) FROM request_policies WHERE split = 'eval'"
            ).fetchone()[0],
            "request_decisions": conn.execute(
                "SELECT COUNT(*) FROM request_decisions WHERE split = 'eval'"
            ).fetchone()[0],
        }
        counts_train = {
            "requests": conn.execute(
                "SELECT COUNT(*) FROM requests WHERE is_train = 1"
            ).fetchone()[0],
            "request_decisions": conn.execute(
                "SELECT COUNT(*) FROM request_decisions WHERE split = 'train'"
            ).fetchone()[0],
        }

    assert counts_eval == {
        "requests": 7800,
        "request_extractions": 7800,
        "request_matches": 7800,
        "request_policies": 7800,
        "request_decisions": 7800,
    }
    assert counts_train == {
        "requests": 200,
        "request_decisions": 200,
    }
