"""Testes unitários, de privacidade e de varredura da Fase 7 (`src/response/`)."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

import pytest

from src.config import PROJECT_ROOT, settings
from src.decision.router import DecisionRouter
from src.decision.schema import DecisionConfig, RequestDecision
from src.matching.schema import (
    CandidateReceipt,
    RequestMatchResult,
    ResolvedRequester,
    SearchSignals,
)
from src.policy.evaluator import PolicyEvaluator
from src.policy.schema import CostCenterInfo, PolicyConfig, PolicyReferenceData
from src.response.pipeline import run_response_pipeline
from src.response.schema import EXPORT_COLUMNS, RequestResponse, ResponseConfig
from src.response.templates import render_draft_response, render_justification
from src.response.validator import (
    ResponseValidationError,
    scan_exported_csv_rows,
    validate_export_batch,
    validate_response_row,
)


def _make_reference() -> PolicyReferenceData:
    """Constrói cadastros oficiais mínimos para testes da Fase 7."""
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


def _make_requester(*, area: str = "Tech") -> ResolvedRequester:
    """Constrói solicitante verificado para testes."""
    return ResolvedRequester(
        requester_id="user@empresa.example",
        name="Usuário Teste",
        email="user@empresa.example",
        area=area,
        requester_verified=True,
        resolution_method="email",
    )


def _make_candidate(
    *,
    receipt_id: int = 1,
    protocol: str = "PAG-2026-000100",
    beneficiary_name: str = "Nuvem Brasil Ltda",
    payment_date: str = "2026-04-15",
    amount_cents: int = 123456,
    cost_center: str = "CC-TEC-01",
    cost_center_area: str = "Tech",
    masked_account: str | None = "****1234",
    source_file: str = "lote_001.txt",
) -> CandidateReceipt:
    """Constrói candidato de comprovante para testes."""
    return CandidateReceipt(
        receipt_id=receipt_id,
        protocol=protocol,
        payment_date=payment_date,
        amount_cents=amount_cents,
        cnpj="11222333000181",
        beneficiary_name=beneficiary_name,
        beneficiary_norm=beneficiary_name.lower(),
        cost_center=cost_center,
        cost_center_area=cost_center_area,
        version=1,
        total_vias=1,
        has_via_conflict=False,
        masked_account=masked_account,
        source_file=source_file,
        quality_flags=[],
        beneficiary_score=100.0,
        amount_score=100.0,
        date_score=100.0,
        composite_score=100.0,
    )


def _build_response(
    match: RequestMatchResult,
) -> tuple[RequestDecision, RequestResponse]:
    """Executa Fases 5, 6 e 7 em memória para um `RequestMatchResult`."""
    verdict = PolicyEvaluator(_make_reference(), config=PolicyConfig()).evaluate(match)
    decision = DecisionRouter(config=DecisionConfig()).route(match, verdict)
    just = render_justification(decision, match)
    draft = render_draft_response(decision, match)
    resp = RequestResponse(
        id_pedido=decision.id_pedido,
        split=decision.split,
        acao=decision.acao,
        protocolo=decision.protocolo,
        arquivo=decision.arquivo,
        justificativa=just,
        resposta_rascunho=draft,
    )
    resp.validation_flags = validate_response_row(
        resp, decision, match, config=ResponseConfig()
    )
    return decision, resp


@pytest.mark.parametrize("masked_account", ["****9876", "[BOLETO OMITIDO]", None])
def test_five_response_types_with_and_without_bank_data(
    masked_account: str | None,
) -> None:
    """Valida os 5 tipos de resposta com e sem dados bancários no candidato."""
    # 1. enviar
    m_send = RequestMatchResult(
        id_pedido="PED-R01",
        split="eval",
        requester=_make_requester(area="Tech"),
        search_signals=SearchSignals(
            has_minimum_criteria=True,
            date_filter_mode="exact",
            amount_filter_mode="exact",
        ),
        candidate_count=1,
        candidates=[_make_candidate(masked_account=masked_account)],
    )
    _, r_send = _build_response(m_send)
    assert r_send.validation_flags == []
    assert "Nuvem Brasil Ltda" in r_send.resposta_rascunho
    assert "15/04/2026" in r_send.resposta_rascunho
    assert "R$ 1.234,56" in r_send.resposta_rascunho
    assert "****" not in r_send.resposta_rascunho
    assert "BOLETO" not in r_send.resposta_rascunho.upper()

    # 2. pedir_informacao por Regra 6
    m_rule6 = RequestMatchResult(
        id_pedido="PED-R02",
        split="eval",
        requester=_make_requester(area="Tech"),
        search_signals=SearchSignals(
            has_minimum_criteria=False,
            matched_beneficiary_norms=["nuvem brasil ltda"],
            date_filter_mode="none",
            amount_filter_mode="none",
        ),
        candidate_count=1,
        candidates=[_make_candidate(masked_account=masked_account)],
    )
    _, r_rule6 = _build_response(m_rule6)
    assert r_rule6.validation_flags == []
    assert "data ou o valor" in r_rule6.resposta_rascunho

    # 3. pedir_informacao por Regra 3
    m_rule3 = RequestMatchResult(
        id_pedido="PED-R03",
        split="eval",
        requester=_make_requester(area="Tech"),
        search_signals=SearchSignals(
            has_minimum_criteria=True,
            date_filter_mode="range",
        ),
        candidate_count=2,
        candidates=[
            _make_candidate(
                receipt_id=1,
                protocol="PAG-2026-000101",
                masked_account=masked_account,
            ),
            _make_candidate(
                receipt_id=2,
                protocol="PAG-2026-000102",
                masked_account=masked_account,
            ),
        ],
    )
    _, r_rule3 = _build_response(m_rule3)
    assert r_rule3.validation_flags == []
    assert "Nuvem Brasil Ltda" not in r_rule3.resposta_rascunho
    assert "PAG-2026" not in r_rule3.resposta_rascunho
    assert "15/04/2026" not in r_rule3.resposta_rascunho
    assert "R$ 1.234,56" not in r_rule3.resposta_rascunho

    # 4. escalar por permissão (Regras 1 e 2)
    m_perm = RequestMatchResult(
        id_pedido="PED-R04",
        split="eval",
        requester=_make_requester(area="Tech"),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[
            _make_candidate(
                protocol="PAG-2026-000200",
                beneficiary_name="Agência Criativa Ltda",
                cost_center="CC-MKT-01",
                cost_center_area="Marketing",
                masked_account=masked_account,
            )
        ],
    )
    _, r_perm = _build_response(m_perm)
    assert r_perm.validation_flags == []
    for forbidden in (
        "Agência Criativa Ltda",
        "15/04/2026",
        "R$ 1.234,56",
        "PAG-2026-000200",
        "CC-MKT-01",
        "Marketing",
    ):
        assert forbidden not in r_perm.resposta_rascunho

    # 5. escalar por ausência (Regra 5)
    m_absent = RequestMatchResult(
        id_pedido="PED-R05",
        split="eval",
        requester=_make_requester(area="Tech"),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=0,
        candidates=[],
    )
    _, r_absent = _build_response(m_absent)
    assert r_absent.validation_flags == []
    assert "financeiro" in r_absent.resposta_rascunho.casefold()


def test_rule_3_mixed_list_does_not_mention_any_candidate() -> None:
    """Regra 3 com lista mista (linhas 5 e 8) não cita nenhum candidato."""
    m_mixed = RequestMatchResult(
        id_pedido="PED-R06",
        split="eval",
        requester=_make_requester(area="Tech"),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=3,
        candidates=[
            _make_candidate(
                receipt_id=1,
                protocol="PAG-2026-000301",
                beneficiary_name="Alpha Tech Ltda",
                cost_center="CC-TEC-01",
                cost_center_area="Tech",
            ),
            _make_candidate(
                receipt_id=2,
                protocol="PAG-2026-000302",
                beneficiary_name="Alpha Tech Ltda",
                cost_center="CC-TEC-01",
                cost_center_area="Tech",
            ),
            _make_candidate(
                receipt_id=3,
                protocol="PAG-2026-000303",
                beneficiary_name="Beta Mkt S.A.",
                cost_center="CC-MKT-01",
                cost_center_area="Marketing",
            ),
        ],
    )
    _, resp = _build_response(m_mixed)
    assert resp.validation_flags == []
    assert "Alpha Tech" not in resp.resposta_rascunho
    assert "Beta Mkt" not in resp.resposta_rascunho
    assert "PAG-2026" not in resp.resposta_rascunho


def test_six_or_more_lines_and_bank_leak_are_rejected_by_validator() -> None:
    """Resposta com >= 6 linhas ou dado bancário é bloqueada pela validação."""
    match = RequestMatchResult(
        id_pedido="PED-R07",
        split="eval",
        requester=_make_requester(area="Tech"),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[_make_candidate()],
    )
    decision, resp = _build_response(match)

    long_resp = resp.model_copy(
        update={
            "resposta_rascunho": (
                "Linha 1: Nuvem Brasil Ltda\n"
                "Linha 2: 15/04/2026\n"
                "Linha 3: R$ 1.234,56\n"
                "Linha 4: ok\n"
                "Linha 5: ok\n"
                "Linha 6: excede o limite"
            )
        }
    )
    flags = validate_response_row(long_resp, decision, match, config=ResponseConfig())
    assert "response_exceeds_5_lines" in flags
    long_resp.validation_flags = flags
    with pytest.raises(ResponseValidationError):
        validate_export_batch([long_resp])

    bank_resp = resp.model_copy(
        update={
            "resposta_rascunho": (
                "Olá! Pagamento Nuvem Brasil Ltda em 15/04/2026 de R$ 1.234,56 "
                "na conta 123456-7 [BOLETO OMITIDO]."
            )
        }
    )
    bank_flags = validate_response_row(
        bank_resp, decision, match, config=ResponseConfig()
    )
    assert "boleto_marker_in_response" in bank_flags
    assert "bank_account_or_agency_in_response" in bank_flags


def test_response_pipeline_end_to_end_persists_and_exports(tmp_path: Path) -> None:
    """Pipeline persiste em `request_responses` e exporta CSVs com colunas exatas."""
    db_path = tmp_path / "test_resp.db"
    eval_csv = tmp_path / "results" / "predicoes.csv"
    train_csv = tmp_path / "results" / "predicoes_train.csv"

    match_eval = RequestMatchResult(
        id_pedido="PED-9001",
        split="eval",
        requester=_make_requester(area="Tech"),
        search_signals=SearchSignals(has_minimum_criteria=True),
        candidate_count=1,
        candidates=[_make_candidate()],
    )
    dec_eval, _ = _build_response(match_eval)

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
            CREATE TABLE request_decisions (
                id_pedido TEXT PRIMARY KEY,
                split TEXT NOT NULL,
                acao TEXT NOT NULL,
                protocolo TEXT,
                arquivo TEXT,
                decision_line INTEGER NOT NULL,
                rule_applied TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                edge_case INTEGER NOT NULL,
                evidence_json TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO request_matches VALUES (?, ?, ?, ?, ?, ?)",
            (
                match_eval.id_pedido,
                match_eval.split,
                match_eval.requester.model_dump_json(),
                match_eval.search_signals.model_dump_json(),
                match_eval.candidate_count,
                json.dumps([c.model_dump() for c in match_eval.candidates]),
            ),
        )
        conn.execute(
            "INSERT INTO request_decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                dec_eval.id_pedido,
                dec_eval.split,
                dec_eval.acao,
                dec_eval.protocolo,
                dec_eval.arquivo,
                int(dec_eval.decision_line),
                dec_eval.rule_applied,
                dec_eval.reason_code,
                int(dec_eval.edge_case),
                json.dumps(dec_eval.evidence),
            ),
        )
        conn.commit()

    summary = run_response_pipeline(
        split="all",
        db_path=db_path,
        eval_output_path=eval_csv,
        train_output_path=train_csv,
        expected_eval_count=1,
    )
    assert summary.total_processed == 1
    assert summary.validation_failures == 0
    assert eval_csv.exists()

    with eval_csv.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert tuple(rows[0].keys()) == EXPORT_COLUMNS
    assert scan_exported_csv_rows(rows) == []


def test_scan_exported_predicoes_csv_real_output() -> None:
    """Varredura automatizada bloqueante sobre `results/predicoes.csv` (7.800)."""
    eval_csv = PROJECT_ROOT / str(
        settings.get("predictions_output_path", "results/predicoes.csv")
    )
    train_csv = PROJECT_ROOT / str(
        settings.get("predictions_train_output_path", "results/predicoes_train.csv")
    )
    if not eval_csv.exists():
        pytest.skip("`results/predicoes.csv` ainda não gerado neste ambiente.")

    with eval_csv.open("r", encoding="utf-8", newline="") as handle:
        eval_rows = list(csv.DictReader(handle))

    assert len(eval_rows) == 7800
    assert tuple(eval_rows[0].keys()) == EXPORT_COLUMNS
    assert scan_exported_csv_rows(eval_rows) == []

    if train_csv.exists():
        with train_csv.open("r", encoding="utf-8", newline="") as handle:
            train_rows = list(csv.DictReader(handle))
        assert len(train_rows) == 200
        assert tuple(train_rows[0].keys()) == EXPORT_COLUMNS
        assert scan_exported_csv_rows(train_rows) == []
