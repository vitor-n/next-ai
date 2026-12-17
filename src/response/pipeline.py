"""Pipeline determinístico e CLI da Fase 7 (persistência e exportação CSV)."""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import time
from collections.abc import Sequence
from pathlib import Path
from typing import cast

import polars as pl

from src.config import PROJECT_ROOT, settings
from src.decision.schema import DecisionAction, DecisionLine, RequestDecision
from src.matching.schema import (
    CandidateReceipt,
    PersistedSplit,
    RequestMatchResult,
    ResolvedRequester,
    SearchSignals,
    SplitName,
)
from src.response.schema import (
    EXPORT_COLUMNS,
    RequestResponse,
    ResponseBatchSummary,
    ResponseConfig,
)
from src.response.templates import render_draft_response, render_justification
from src.response.validator import validate_export_batch, validate_response_row

logger = logging.getLogger(__name__)

_CREATE_RESPONSES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS request_responses (
    id_pedido TEXT PRIMARY KEY,
    justificativa TEXT NOT NULL,
    resposta_rascunho TEXT NOT NULL,
    validation_flags TEXT NOT NULL
)
"""


def _resolve_path(raw: str | Path) -> Path:
    """Resolve caminho relativo a `PROJECT_ROOT` preservando absolutos."""
    path = Path(raw)
    return path if path.is_absolute() else PROJECT_ROOT / path


def _resolve_db_path(db_path: Path | None = None) -> Path:
    """Resolve caminho de `olx.db` a partir do argumento ou de `settings`."""
    if db_path is not None:
        return db_path
    return _resolve_path(str(settings.db_path))


def _connect(db_path: Path) -> sqlite3.Connection:
    """Abre conexão SQLite com `Row` factory e pragmas seguros."""
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def ensure_request_responses_schema(conn: sqlite3.Connection) -> None:
    """Cria a tabela `request_responses` de forma idempotente."""
    conn.execute(_CREATE_RESPONSES_TABLE_SQL)
    conn.commit()


def _load_decision_and_match_pairs(
    conn: sqlite3.Connection,
    split: SplitName,
) -> list[tuple[RequestDecision, RequestMatchResult]]:
    """Carrega pares `(RequestDecision, RequestMatchResult)` ordenados por ID."""
    base_sql = """
        SELECT
            d.id_pedido,
            d.split,
            d.acao,
            d.protocolo,
            d.arquivo,
            d.decision_line,
            d.rule_applied,
            d.reason_code,
            d.edge_case,
            d.evidence_json,
            m.requester_json,
            m.search_signals_json,
            m.candidate_count,
            m.candidates_json
        FROM request_decisions d
        INNER JOIN request_matches m
            ON m.id_pedido = d.id_pedido
    """
    if split == "all":
        rows = conn.execute(f"{base_sql} ORDER BY d.id_pedido ASC").fetchall()
    elif split in ("train", "eval"):
        rows = conn.execute(
            f"{base_sql} WHERE d.split = ? ORDER BY d.id_pedido ASC",
            (split,),
        ).fetchall()
    else:
        raise ValueError(f"Split inválido: {split!r}")

    pairs: list[tuple[RequestDecision, RequestMatchResult]] = []
    for row in rows:
        persisted_split = cast(PersistedSplit, str(row["split"]))
        decision = RequestDecision(
            id_pedido=str(row["id_pedido"]),
            split=persisted_split,
            acao=cast(DecisionAction, str(row["acao"])),
            protocolo=str(row["protocolo"]) if row["protocolo"] is not None else None,
            arquivo=str(row["arquivo"]) if row["arquivo"] is not None else None,
            decision_line=cast(DecisionLine, int(row["decision_line"])),
            rule_applied=str(row["rule_applied"]),
            reason_code=str(row["reason_code"]),
            edge_case=bool(int(row["edge_case"])),
            evidence=json.loads(str(row["evidence_json"])),
        )
        match = RequestMatchResult(
            id_pedido=str(row["id_pedido"]),
            split=persisted_split,
            requester=ResolvedRequester.model_validate_json(str(row["requester_json"])),
            search_signals=SearchSignals.model_validate_json(
                str(row["search_signals_json"])
            ),
            candidate_count=int(row["candidate_count"]),
            candidates=[
                CandidateReceipt.model_validate(item)
                for item in json.loads(str(row["candidates_json"]))
            ],
        )
        pairs.append((decision, match))
    return pairs


def _write_predictions_csv(
    responses: list[RequestResponse],
    output_path: Path,
) -> Path:
    """Exporta `responses` via Polars respeitando exatamente `EXPORT_COLUMNS`."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    records = [
        {
            "id_pedido": r.id_pedido,
            "acao": r.acao,
            "protocolo": r.protocolo or "",
            "arquivo": r.arquivo or "",
            "justificativa": r.justificativa,
            "resposta_rascunho": r.resposta_rascunho,
        }
        for r in responses
    ]
    df = pl.DataFrame(
        records,
        schema={col: pl.String for col in EXPORT_COLUMNS},
    )
    df.write_csv(output_path)
    return output_path


def run_response_pipeline(
    *,
    split: SplitName = "all",
    db_path: Path | None = None,
    config: ResponseConfig | None = None,
    eval_output_path: Path | None = None,
    train_output_path: Path | None = None,
    expected_eval_count: int | None = None,
    expected_train_count: int | None = None,
) -> ResponseBatchSummary:
    """Redige, valida de forma bloqueante, persiste em SQLite e exporta CSVs."""
    started_at = time.perf_counter()
    resolved_db = _resolve_db_path(db_path)
    cfg = config or ResponseConfig.from_settings()

    summary = ResponseBatchSummary(split=split)
    responses_eval: list[RequestResponse] = []
    responses_train: list[RequestResponse] = []

    with _connect(resolved_db) as conn:
        ensure_request_responses_schema(conn)
        pairs = _load_decision_and_match_pairs(conn, split)

        all_responses: list[RequestResponse] = []
        for decision, match in pairs:
            justificativa = render_justification(decision, match)
            resposta_rascunho = render_draft_response(decision, match)
            response = RequestResponse(
                id_pedido=decision.id_pedido,
                split=decision.split,
                acao=decision.acao,
                protocolo=decision.protocolo,
                arquivo=decision.arquivo,
                justificativa=justificativa,
                resposta_rascunho=resposta_rascunho,
                validation_flags=[],
            )
            flags = validate_response_row(response, decision, match, config=cfg)
            response.validation_flags = flags
            if flags:
                summary.validation_failures += 1

            all_responses.append(response)
            if response.split == "eval":
                responses_eval.append(response)
            else:
                responses_train.append(response)

        # Validação bloqueante ANTES de persistir e exportar CSVs
        if split in ("eval", "all") and responses_eval:
            validate_export_batch(
                responses_eval,
                expected_count=expected_eval_count,
            )
        if split in ("train", "all") and responses_train:
            validate_export_batch(
                responses_train,
                expected_count=expected_train_count,
            )

        upsert_payload = [
            (
                r.id_pedido,
                r.justificativa,
                r.resposta_rascunho,
                json.dumps(r.validation_flags, ensure_ascii=False),
            )
            for r in all_responses
        ]
        conn.executemany(
            """
            INSERT INTO request_responses (
                id_pedido,
                justificativa,
                resposta_rascunho,
                validation_flags
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(id_pedido) DO UPDATE SET
                justificativa = excluded.justificativa,
                resposta_rascunho = excluded.resposta_rascunho,
                validation_flags = excluded.validation_flags
            """,
            upsert_payload,
        )
        conn.commit()

    if split in ("eval", "all") and responses_eval:
        target_eval = eval_output_path or _resolve_path(cfg.predictions_output_path)
        _write_predictions_csv(responses_eval, target_eval)
        summary.eval_csv_path = str(target_eval)

    if split in ("train", "all") and responses_train:
        target_train = train_output_path or _resolve_path(
            cfg.predictions_train_output_path
        )
        _write_predictions_csv(responses_train, target_train)
        summary.train_csv_path = str(target_train)

    summary.total_processed = len(responses_eval) + len(responses_train)
    summary.elapsed_seconds = round(time.perf_counter() - started_at, 3)
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos da CLI da Fase 7."""
    parser = argparse.ArgumentParser(
        description=(
            "Redige `justificativa` e `resposta_rascunho` por templates "
            "determinísticos, valida saída e exporta `results/predicoes.csv`."
        )
    )
    parser.add_argument(
        "--split",
        choices=("train", "eval", "all"),
        default="all",
        help="Subconjunto de pedidos a redigir e exportar (padrão: all).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Caminho alternativo para o banco SQLite `olx.db`.",
    )
    parser.add_argument(
        "--eval-output",
        type=Path,
        default=None,
        help="Caminho alternativo para `results/predicoes.csv`.",
    )
    parser.add_argument(
        "--train-output",
        type=Path,
        default=None,
        help="Caminho alternativo para `results/predicoes_train.csv`.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI da Fase 7 (redação e exportação)."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    split = cast(SplitName, args.split)

    summary = run_response_pipeline(
        split=split,
        db_path=args.db_path,
        eval_output_path=args.eval_output,
        train_output_path=args.train_output,
    )
    print(
        f"[Response] split={summary.split} processed={summary.total_processed} "
        f"validation_failures={summary.validation_failures} "
        f"eval_csv={summary.eval_csv_path} train_csv={summary.train_csv_path} "
        f"elapsed={summary.elapsed_seconds:.3f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
