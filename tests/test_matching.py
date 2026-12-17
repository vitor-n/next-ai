"""Testes unitários e de integração para a Fase 4 (`src/matching/`)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from src.extraction.models import ExtractedEntities
from src.matching.candidate_scorer import CandidateScorer
from src.matching.normalizer import (
    extract_distinctive_tokens,
    normalize_email,
    normalize_requester_name,
    normalize_search_text,
)
from src.matching.pipeline import (
    evaluate_train_diagnostics,
    format_diagnostics_report,
    main,
    run_matching_pipeline,
)
from src.matching.requester_resolver import RequesterResolver
from src.matching.schema import (
    MatchingConfig,
    ReceiptRow,
    RequesterDirectoryRow,
)
from src.matching.supplier_matcher import SupplierMatcher


def _make_receipt(
    *,
    receipt_id: int,
    protocol: str | None = "PAG-2026-000001",
    payment_date: str | None = "2026-05-10",
    amount_cents: int | None = 100_000,
    beneficiary_name: str | None = "Vanguarda Tecnologia Ltda",
    beneficiary_norm: str | None = "vanguarda tecnologia ltda",
    cost_center: str | None = "CC-TEC-01",
    version: int = 1,
    source_file: str = "pagamentos_01.txt",
    quality_flags: tuple[str, ...] = (),
) -> ReceiptRow:
    """Fábrica auxiliar de comprovantes para testes determinísticos."""
    return ReceiptRow(
        id=receipt_id,
        protocol=protocol,
        payment_date=payment_date,
        amount_cents=amount_cents,
        cnpj="11222333000144",
        beneficiary_name=beneficiary_name,
        beneficiary_norm=beneficiary_norm,
        cost_center=cost_center,
        version=version,
        masked_account="****1234",
        source_file=source_file,
        quality_flags=quality_flags,
    )


def test_normalizer_aligns_with_etl_and_extracts_distinctive_tokens() -> None:
    """Valida normalização sem acentos, e-mail e tokens discriminativos."""
    assert normalize_search_text("  Orbital   Produções S.A. ") == (
        "orbital producoes s.a."
    )
    assert normalize_search_text("   ") is None
    assert normalize_email("  Maria.Silva@Empresa.EXAMPLE ") == (
        "maria.silva@empresa.example"
    )
    assert normalize_requester_name("João   César") == "joao cesar"
    assert extract_distinctive_tokens("nuvembr hospedagem ltda") == {"nuvembr"}


def test_requester_resolver_email_primary_name_fallback_and_unresolved() -> None:
    """Valida resolução por e-mail, fallback por nome e solicitante não cadastrado."""
    resolver = RequesterResolver(
        [
            RequesterDirectoryRow(
                email="ana.costa@olx.example",
                name="Ana Costa",
                area="Tech",
                slack_id="U123",
            ),
            RequesterDirectoryRow(
                email="joao.lima@olx.example",
                name="João Lima",
                area="RH",
                slack_id="U456",
            ),
        ]
    )

    by_email = resolver.resolve(email="ANA.COSTA@olx.example ", name="Nome Divergente")
    assert by_email.requester_verified is True
    assert by_email.resolution_method == "email"
    assert by_email.requester_id == "ana.costa@olx.example"
    assert by_email.area == "Tech"

    by_name = resolver.resolve(email=None, name="  joao lima ")
    assert by_name.requester_verified is True
    assert by_name.resolution_method == "name"
    assert by_name.requester_id == "joao.lima@olx.example"
    assert by_name.area == "RH"

    unknown = resolver.resolve(email="externo@fora.example", name="Externo")
    assert unknown.requester_verified is False
    assert unknown.resolution_method == "unresolved"
    assert unknown.area is None


def test_supplier_matcher_payroll_fuzzy_and_token_subset_fallback() -> None:
    """Valida detecção de folha, fuzzy lexical e fallback para nome parcial."""
    config = MatchingConfig(
        supplier_fuzzy_threshold=90.0,
        token_subset_fallback_score=88.0,
    )
    matcher = SupplierMatcher(
        [
            "vanguarda tecnologia ltda",
            "brisa comunicacao",
            "nuvembr hospedagem ltda",
        ],
        config=config,
    )

    assert matcher.is_payroll_request(
        body="Preciso do comprovante da folha de pagamento de 09/2026.",
        beneficiary_names=[],
    )
    assert not matcher.is_payroll_request(
        body="Comprovante da Vanguarda Tecnologia Ltda.",
        beneficiary_names=["Vanguarda Tecnologia Ltda"],
    )

    typo_match = matcher.match_beneficiaries(["Vaguarda Tecnologia Ltda"])
    assert "vanguarda tecnologia ltda" in typo_match
    assert typo_match["vanguarda tecnologia ltda"] >= 90.0

    # Não deve confundir fornecedor ausente que compartilha apenas termo genérico
    assert matcher.match_beneficiaries(["Sirius Comunicação"]) == {}

    # Fallback por token discriminativo recupera nome curto sem sufixo
    partial_match = matcher.match_beneficiaries(["NuvemBR"])
    assert partial_match == {"nuvembr hospedagem ltda": 88.0}


def test_candidate_scorer_amount_approximate_and_date_relaxation() -> None:
    """Valida banda de tolerância relativa de valor e relaxamento controlado de data."""
    config = MatchingConfig(
        approx_amount_tolerance_pct=0.12,
        date_relaxation_days=3,
        date_relaxation_min_beneficiary_score=90.0,
    )
    receipt = _make_receipt(
        receipt_id=10,
        protocol="PAG-2026-000010",
        payment_date="2026-04-11",
        amount_cents=27_316,
        beneficiary_name="Prumo Construções S.A.",
        beneficiary_norm="prumo construcoes s.a.",
        cost_center="CC-FAC-01",
    )
    matcher = SupplierMatcher(["prumo construcoes s.a."], config=config)
    scorer = CandidateScorer(
        receipts=[receipt],
        cost_center_areas={"CC-FAC-01": "Facilities"},
        supplier_matcher=matcher,
        config=config,
    )

    # Valor aproximado (~9.8% diff) + data com 2 dias de compensação -> relaxamento
    extracted = ExtractedEntities(
        beneficiary_names=["Prmo Construções S.A."],
        amount_cents=30_000,
        is_amount_approximate=True,
        exact_date="2026-04-09",
    )
    signals, candidates, total_count = scorer.score_request(
        extracted=extracted,
        body="Preciso do comprovante da Prmo Construções de uns 300 reais em 09/04.",
    )

    assert signals.has_minimum_criteria is True
    assert signals.amount_filter_mode == "approximate"
    assert signals.date_filter_mode == "relaxed"
    assert total_count == 1
    assert len(candidates) == 1
    assert candidates[0].protocol == "PAG-2026-000010"
    assert candidates[0].cost_center_area == "Facilities"
    assert 0.0 < candidates[0].composite_score < 100.0

    # Sem valor informado, o relaxamento de data não deve ser acionado
    extracted_no_amt = ExtractedEntities(
        beneficiary_names=["Prumo Construções S.A."],
        exact_date="2026-04-09",
    )
    signals_no_amt, candidates_no_amt, count_no_amt = scorer.score_request(
        extracted=extracted_no_amt,
        body="Comprovante da Prumo de 09/04.",
    )
    assert signals_no_amt.date_filter_mode == "exact"
    assert count_no_amt == 0
    assert candidates_no_amt == []


def test_candidate_scorer_vias_deduplication_and_conflict_flag() -> None:
    """Valida seleção de MAX(version), contagem de vias e detecção de conflito."""
    via1 = _make_receipt(
        receipt_id=1,
        protocol="PAG-2026-000777",
        version=1,
        amount_cents=50_000,
        source_file="lote_01.txt",
    )
    via2 = _make_receipt(
        receipt_id=2,
        protocol="PAG-2026-000777",
        version=2,
        amount_cents=50_000,
        source_file="lote_02.txt",
        quality_flags=("cost_center_inferred",),
    )
    via2_conflict = _make_receipt(
        receipt_id=3,
        protocol="PAG-2026-000888",
        version=1,
        amount_cents=50_000,
        payment_date="2026-05-10",
        source_file="lote_a.txt",
    )
    via2_conflict_dup = _make_receipt(
        receipt_id=4,
        protocol="PAG-2026-000888",
        version=2,
        amount_cents=50_000,
        payment_date="2026-05-11",
        source_file="lote_b.txt",
    )

    matcher = SupplierMatcher(["vanguarda tecnologia ltda"])
    scorer = CandidateScorer(
        receipts=[via1, via2, via2_conflict, via2_conflict_dup],
        cost_center_areas={"CC-TEC-01": "Tech"},
        supplier_matcher=matcher,
    )

    extracted = ExtractedEntities(
        beneficiary_names=["Vanguarda Tecnologia Ltda"],
        amount_cents=50_000,
    )
    _, candidates, total_count = scorer.score_request(
        extracted=extracted,
        body="Comprovante Vanguarda 500,00.",
    )

    assert total_count == 2
    by_proto = {cand.protocol: cand for cand in candidates}

    clean = by_proto["PAG-2026-000777"]
    assert clean.version == 2
    assert clean.total_vias == 2
    assert clean.has_via_conflict is False
    assert clean.source_file == "lote_02.txt"
    assert clean.quality_flags == ["cost_center_inferred"]

    conflicting = by_proto["PAG-2026-000888"]
    assert conflicting.version == 2
    assert conflicting.total_vias == 2
    assert conflicting.has_via_conflict is True


def test_candidate_scorer_underspecified_and_out_of_scope() -> None:
    """Valida sinal `has_minimum_criteria=False` com recuperação de ambiguidade."""
    r1 = _make_receipt(
        receipt_id=1, protocol="PAG-2026-000001", payment_date="2026-01-10"
    )
    r2 = _make_receipt(
        receipt_id=2, protocol="PAG-2026-000002", payment_date="2026-02-10"
    )
    matcher = SupplierMatcher(["vanguarda tecnologia ltda"])
    scorer = CandidateScorer(
        receipts=[r1, r2],
        cost_center_areas={"CC-TEC-01": "Tech"},
        supplier_matcher=matcher,
    )

    # Sem data e sem valor -> has_minimum_criteria=False, mas recupera ambos
    underspec = ExtractedEntities(beneficiary_names=["Vanguarda Tecnologia Ltda"])
    signals, candidates, total_count = scorer.score_request(
        extracted=underspec,
        body="Qual o comprovante da Vanguarda Tecnologia Ltda?",
    )
    assert signals.has_minimum_criteria is False
    assert total_count == 2
    assert len(candidates) == 2

    # Fora de escopo -> zero candidatos
    oos = ExtractedEntities(is_out_of_scope=True)
    signals_oos, candidates_oos, count_oos = scorer.score_request(
        extracted=oos,
        body="Oi, tudo bem?",
    )
    assert signals_oos.is_out_of_scope is True
    assert signals_oos.has_minimum_criteria is False
    assert count_oos == 0
    assert candidates_oos == []


def _seed_test_db(db_path: Path) -> None:
    """Cria banco SQLite mínimo compatível com o schema do `olx.db`."""
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            protocol TEXT,
            payment_date TEXT,
            amount_cents INTEGER,
            cnpj TEXT,
            beneficiary_name TEXT,
            beneficiary_norm TEXT,
            cost_center TEXT,
            version INTEGER NOT NULL,
            masked_account TEXT,
            source_file TEXT NOT NULL,
            quality_flags TEXT NOT NULL
        );
        CREATE TABLE cost_centers (
            code TEXT PRIMARY KEY,
            description TEXT NOT NULL,
            owner_area TEXT NOT NULL,
            is_restricted INTEGER NOT NULL,
            allowed_areas TEXT
        );
        CREATE TABLE requesters (
            email TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            area TEXT NOT NULL,
            slack_id TEXT NOT NULL
        );
        CREATE TABLE requests (
            request_id TEXT PRIMARY KEY,
            channel TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            requester_name TEXT NOT NULL,
            requester_email TEXT,
            slack_id TEXT,
            declared_area TEXT,
            official_area TEXT,
            is_area_divergent INTEGER NOT NULL,
            body TEXT NOT NULL,
            is_train INTEGER NOT NULL
        );
        CREATE TABLE request_extractions (
            request_id TEXT NOT NULL,
            prompt_version TEXT NOT NULL,
            model_name TEXT NOT NULL,
            extracted_json TEXT NOT NULL,
            tokens_in INTEGER NOT NULL,
            tokens_out INTEGER NOT NULL,
            latency_ms INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (request_id, prompt_version, model_name)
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

    conn.execute(
        "INSERT INTO cost_centers VALUES (?, ?, ?, ?, ?)",
        ("CC-TEC-01", "Cloud", "Tech", 0, None),
    )
    conn.execute(
        "INSERT INTO cost_centers VALUES (?, ?, ?, ?, ?)",
        ("CC-RH-02", "Folha", "RH", 1, '["RH","Finanças"]'),
    )
    conn.execute(
        "INSERT INTO requesters VALUES (?, ?, ?, ?)",
        ("ana@olx.example", "Ana Silva", "Tech", "U01"),
    )
    conn.execute(
        """
        INSERT INTO receipts (
            protocol, payment_date, amount_cents, cnpj, beneficiary_name,
            beneficiary_norm, cost_center, version, masked_account, source_file,
            quality_flags
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "PAG-2026-000100",
            "2026-06-15",
            125_000,
            "11222333000144",
            "Vanguarda Tecnologia Ltda",
            "vanguarda tecnologia ltda",
            "CC-TEC-01",
            1,
            "****9999",
            "arq_01.txt",
            "[]",
        ),
    )
    conn.execute(
        """
        INSERT INTO receipts (
            protocol, payment_date, amount_cents, cnpj, beneficiary_name,
            beneficiary_norm, cost_center, version, masked_account, source_file,
            quality_flags
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "PAG-2026-000200",
            "2026-07-05",
            999_999,
            "99888777000166",
            "Folha de pagamento - Colaboradores",
            "folha de pagamento - colaboradores",
            "CC-RH-02",
            1,
            "****0000",
            "folha_07.xlsx",
            "[]",
        ),
    )

    # Pedido 1 (train, enviar)
    conn.execute(
        """
        INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "PED-0001",
            "csv",
            "2026-06-20T10:00:00-03:00",
            "Ana Silva",
            "ana@olx.example",
            "U01",
            "Tech",
            "Tech",
            0,
            "Comprovante Vanguarda Tecnologia Ltda de 15/06 no valor de 1.250,00.",
            1,
        ),
    )
    conn.execute(
        """
        INSERT INTO request_extractions VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "PED-0001",
            "v1",
            "test-model",
            json.dumps(
                {
                    "beneficiary_names": ["Vanguarda Tecnologia Ltda"],
                    "amount_cents": 125_000,
                    "is_amount_approximate": False,
                    "exact_date": "2026-06-15",
                    "date_range_start": None,
                    "date_range_end": None,
                    "is_out_of_scope": False,
                }
            ),
            10,
            10,
            5,
            "2026-12-16T00:00:00Z",
        ),
    )
    conn.execute(
        "INSERT INTO train_labels VALUES (?, ?, ?, ?, ?)",
        ("PED-0001", "enviar", "PAG-2026-000100", "arq_01.txt", "ok"),
    )

    # Pedido 2 (eval, folha)
    conn.execute(
        """
        INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "PED-0002",
            "slack",
            "2026-07-10T10:00:00-03:00",
            "Ana Silva",
            None,
            "U01",
            "Tech",
            "Tech",
            0,
            "Preciso do comprovante da folha de julho.",
            0,
        ),
    )
    conn.execute(
        """
        INSERT INTO request_extractions VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "PED-0002",
            "v1",
            "test-model",
            json.dumps(
                {
                    "beneficiary_names": [],
                    "amount_cents": None,
                    "is_amount_approximate": False,
                    "exact_date": None,
                    "date_range_start": "2026-07-01",
                    "date_range_end": "2026-07-31",
                    "is_out_of_scope": False,
                }
            ),
            10,
            10,
            5,
            "2026-12-16T00:00:00Z",
        ),
    )
    conn.commit()
    conn.close()


def test_matching_pipeline_idempotent_persistence_and_diagnostics(
    tmp_path: Path,
) -> None:
    """Valida execução end-to-end, idempotência, folha e diagnóstico em SQLite."""
    db_path = tmp_path / "test_olx.db"
    _seed_test_db(db_path)

    summary_first = run_matching_pipeline(
        split="all",
        db_path=db_path,
        prompt_version="v1",
        model_name="test-model",
    )
    assert summary_first.total_processed == 2
    assert summary_first.single_candidate == 2

    # Segunda execução deve ser idempotente (sem duplicar linhas)
    summary_second = run_matching_pipeline(
        split="all",
        db_path=db_path,
        prompt_version="v1",
        model_name="test-model",
    )
    assert summary_second.total_processed == 2

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM request_matches ORDER BY id_pedido ASC"
    ).fetchall()
    conn.close()

    assert len(rows) == 2
    assert rows[0]["id_pedido"] == "PED-0001"
    assert rows[0]["split"] == "train"
    assert rows[0]["candidate_count"] == 1

    # PED-0002 resolveu solicitante por fallback de nome e identificou folha
    req2 = json.loads(str(rows[1]["requester_json"]))
    sig2 = json.loads(str(rows[1]["search_signals_json"]))
    cands2 = json.loads(str(rows[1]["candidates_json"]))
    assert req2["requester_verified"] is True
    assert req2["resolution_method"] == "name"
    assert sig2["is_payroll_request"] is True
    assert cands2[0]["protocol"] == "PAG-2026-000200"
    assert cands2[0]["cost_center_area"] == "RH"

    diagnostics = evaluate_train_diagnostics(db_path=db_path)
    assert diagnostics.total_train_matched == 1
    assert diagnostics.enviar_recall == 1.0
    assert diagnostics.enviar_unique_precision == 1.0
    report = format_diagnostics_report(diagnostics)
    assert "enviar" in report

    exit_code = main(
        [
            "--split",
            "train",
            "--db-path",
            str(db_path),
            "--prompt-version",
            "v1",
            "--model-name",
            "test-model",
            "--evaluate",
        ]
    )
    assert exit_code == 0


def test_reconcile_br_date_mil_scale_and_legal_suffix() -> None:
    """Valida correção determinística de DD/MM, escala '0,1 mil' e sufixo societário."""
    receipts = [
        ReceiptRow(
            id=1,
            protocol="PAG-2026-002084",
            payment_date="2026-01-06",
            amount_cents=475112,
            beneficiary_name="Barbosa & Moura Engenharia Ltda",
            beneficiary_norm="barbosa & moura engenharia ltda",
            cost_center="CC-FIN-05",
            version=1,
            source_file="lote_01.txt",
        ),
        ReceiptRow(
            id=2,
            protocol="PAG-2026-117646",
            payment_date="2026-08-31",
            amount_cents=5872089,
            beneficiary_name="BENEFÍCIOS VIVA LTDA",
            beneficiary_norm="beneficios viva ltda",
            cost_center="CC-RH-01",
            version=1,
            source_file="lote_02.txt",
        ),
        ReceiptRow(
            id=3,
            protocol="PAG-2026-099999",
            payment_date="2026-09-22",
            amount_cents=10450,
            beneficiary_name="Coleta Produções EPP",
            beneficiary_norm="coleta producoes epp",
            cost_center="CC-MKT-01",
            version=1,
            source_file="lote_03.txt",
        ),
    ]
    vocab = [r.beneficiary_norm for r in receipts if r.beneficiary_norm]
    matcher = SupplierMatcher(vocab, config=MatchingConfig())
    scorer = CandidateScorer(
        receipts=receipts,
        cost_center_areas={
            "CC-FIN-05": "Finanças",
            "CC-RH-01": "RH",
            "CC-MKT-01": "Marketing",
        },
        supplier_matcher=matcher,
        config=MatchingConfig(),
    )

    # 1. Inversão DD/MM -> MM/DD: texto traz '06/01', LLM extraiu '2026-06-01'
    sig1, cands1, cnt1 = scorer.score_request(
        extracted=ExtractedEntities(
            beneficiary_names=["Barbosa & Moura Engenharia Ltda"],
            amount_cents=475112,
            is_amount_approximate=False,
            exact_date="2026-06-01",
        ),
        body="Podem me enviar o pix para Barbosa & Moura Engenharia Ltda do 06/01?",
    )
    assert cnt1 == 1
    assert cands1[0].protocol == "PAG-2026-002084"
    assert sig1.date_filter_mode == "exact"

    # 2. Sufixo societário ausente na query ('Benefícios Viva' -> '... ltda')
    _, cands2, cnt2 = scorer.score_request(
        extracted=ExtractedEntities(
            beneficiary_names=["Benefícios Viva"],
            amount_cents=5872089,
            is_amount_approximate=False,
            exact_date="2026-08-31",
        ),
        body="Preciso do comprovante para a Benefícios Viva de 31/08.",
    )
    assert cnt2 == 1
    assert cands2[0].protocol == "PAG-2026-117646"

    # 3. Escala '0,1 mil' extraída como 10 centavos -> corrigida para 10000
    _, cands3, cnt3 = scorer.score_request(
        extracted=ExtractedEntities(
            beneficiary_names=["Coleta Produções EPP"],
            amount_cents=10,
            is_amount_approximate=True,
            exact_date="2026-09-22",
        ),
        body="Comprovante da Coleta Produções EPP em 2026-09-22? Cerca de R$ 0,1 mil.",
    )
    assert cnt3 == 1
    assert cands3[0].protocol == "PAG-2026-099999"
