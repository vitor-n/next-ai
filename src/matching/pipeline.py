"""Pipeline determinístico e CLI da Fase 4 com persistência em `request_matches`."""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from pydantic import BaseModel, ConfigDict, Field

from src.config import PROJECT_ROOT, settings
from src.extraction.models import ExtractedEntities
from src.matching.candidate_scorer import CandidateScorer
from src.matching.requester_resolver import RequesterResolver
from src.matching.schema import (
    CandidateReceipt,
    MatchingBatchSummary,
    MatchingConfig,
    PersistedSplit,
    ReceiptRow,
    RequesterDirectoryRow,
    RequestMatchResult,
    SplitName,
)
from src.matching.supplier_matcher import SupplierMatcher

logger = logging.getLogger(__name__)

_CREATE_MATCHES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS request_matches (
    id_pedido TEXT PRIMARY KEY,
    split TEXT NOT NULL,
    requester_json TEXT NOT NULL,
    search_signals_json TEXT NOT NULL,
    candidate_count INTEGER NOT NULL,
    candidates_json TEXT NOT NULL
)
"""

_CREATE_MATCHES_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_request_matches_split
    ON request_matches(split)
"""


class TrainDiagnostics(BaseModel):
    """Diagnóstico estratificado de cardinalidade e recall no conjunto `train`."""

    model_config = ConfigDict(extra="forbid")

    total_train_matched: int = 0
    enviar_total: int = 0
    enviar_recall_hits: int = 0
    enviar_unique_exact_hits: int = 0
    distribution_by_action: dict[str, dict[str, int]] = Field(default_factory=dict)
    escalar_breakdown: dict[str, dict[str, int]] = Field(default_factory=dict)

    @property
    def enviar_recall(self) -> float:
        """Recall do par `(protocol, source_file)` esperado nos casos `enviar`."""
        if self.enviar_total == 0:
            return 0.0
        return round(self.enviar_recall_hits / self.enviar_total, 4)

    @property
    def enviar_unique_precision(self) -> float:
        """Proporção de casos `enviar` com recall positivo e `candidate_count == 1`."""
        if self.enviar_total == 0:
            return 0.0
        return round(self.enviar_unique_exact_hits / self.enviar_total, 4)


def _resolve_db_path(db_path: Path | None = None) -> Path:
    """Resolve o caminho do banco `olx.db` a partir do argumento ou de `settings`."""
    if db_path is not None:
        return db_path
    configured = Path(str(settings.db_path))
    if configured.is_absolute():
        return configured
    return PROJECT_ROOT / configured


def _connect(db_path: Path) -> sqlite3.Connection:
    """Abre conexão SQLite com `Row` factory e pragmas seguros."""
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def ensure_request_matches_schema(conn: sqlite3.Connection) -> None:
    """Cria a tabela `request_matches` e seu índice de forma idempotente."""
    conn.execute(_CREATE_MATCHES_TABLE_SQL)
    conn.execute(_CREATE_MATCHES_INDEX_SQL)
    conn.commit()


def _split_where_clause(split: SplitName, alias: str = "r") -> str:
    """Retorna a cláusula SQL correspondente ao split solicitado."""
    if split == "train":
        return f"{alias}.is_train = 1"
    if split == "eval":
        return f"{alias}.is_train = 0"
    if split == "all":
        return "1 = 1"
    raise ValueError(f"Split inválido: {split!r}")


def _load_reference_data(
    conn: sqlite3.Connection,
) -> tuple[list[RequesterDirectoryRow], dict[str, str], list[ReceiptRow]]:
    """Carrega `requesters`, `cost_centers` e `receipts` em memória."""
    requester_rows = [
        RequesterDirectoryRow(
            email=str(row["email"]),
            name=str(row["name"]),
            area=str(row["area"]),
            slack_id=str(row["slack_id"]) if row["slack_id"] is not None else None,
        )
        for row in conn.execute(
            "SELECT email, name, area, slack_id FROM requesters"
        ).fetchall()
    ]

    cost_center_areas = {
        str(row["code"]): str(row["owner_area"])
        for row in conn.execute("SELECT code, owner_area FROM cost_centers").fetchall()
    }

    receipts: list[ReceiptRow] = []
    for row in conn.execute(
        """
        SELECT
            id,
            protocol,
            payment_date,
            amount_cents,
            cnpj,
            beneficiary_name,
            beneficiary_norm,
            cost_center,
            version,
            masked_account,
            source_file,
            quality_flags
        FROM receipts
        """
    ):
        raw_flags = row["quality_flags"]
        parsed_flags: tuple[str, ...] = ()
        if raw_flags:
            try:
                loaded = json.loads(str(raw_flags))
                if isinstance(loaded, list):
                    parsed_flags = tuple(str(item) for item in loaded)
            except json.JSONDecodeError:
                parsed_flags = ()

        receipts.append(
            ReceiptRow(
                id=int(row["id"]),
                protocol=str(row["protocol"]) if row["protocol"] is not None else None,
                payment_date=(
                    str(row["payment_date"])
                    if row["payment_date"] is not None
                    else None
                ),
                amount_cents=(
                    int(row["amount_cents"])
                    if row["amount_cents"] is not None
                    else None
                ),
                cnpj=str(row["cnpj"]) if row["cnpj"] is not None else None,
                beneficiary_name=(
                    str(row["beneficiary_name"])
                    if row["beneficiary_name"] is not None
                    else None
                ),
                beneficiary_norm=(
                    str(row["beneficiary_norm"])
                    if row["beneficiary_norm"] is not None
                    else None
                ),
                cost_center=(
                    str(row["cost_center"]) if row["cost_center"] is not None else None
                ),
                version=int(row["version"]),
                masked_account=(
                    str(row["masked_account"])
                    if row["masked_account"] is not None
                    else None
                ),
                source_file=str(row["source_file"]),
                quality_flags=parsed_flags,
            )
        )

    return requester_rows, cost_center_areas, receipts


def run_matching_pipeline(
    *,
    split: SplitName = "all",
    db_path: Path | None = None,
    prompt_version: str | None = None,
    model_name: str | None = None,
    config: MatchingConfig | None = None,
) -> MatchingBatchSummary:
    """Executa o cruzamento determinístico em lote e persiste em `request_matches`."""
    started_at = time.perf_counter()
    resolved_db = _resolve_db_path(db_path)
    active_config = config or MatchingConfig.from_settings()
    effective_prompt = prompt_version or str(
        settings.get("extraction.prompt_version", "v1")
    )
    effective_model = model_name or str(
        settings.get("extraction.model_name", settings.get("gemini_model", ""))
    )

    with _connect(resolved_db) as conn:
        ensure_request_matches_schema(conn)
        requester_rows, cost_center_areas, receipts = _load_reference_data(conn)

        resolver = RequesterResolver(requester_rows)
        vocab = [rec.beneficiary_norm for rec in receipts if rec.beneficiary_norm]
        supplier_matcher = SupplierMatcher(vocab, config=active_config)
        scorer = CandidateScorer(
            receipts=receipts,
            cost_center_areas=cost_center_areas,
            supplier_matcher=supplier_matcher,
            config=active_config,
        )

        where_sql = _split_where_clause(split, alias="r")
        rows = conn.execute(
            f"""
            SELECT
                r.request_id,
                r.is_train,
                r.requester_email,
                r.requester_name,
                r.body,
                e.extracted_json
            FROM requests r
            INNER JOIN request_extractions e
                ON e.request_id = r.request_id
                AND e.prompt_version = ?
                AND e.model_name = ?
            WHERE {where_sql}
            ORDER BY r.request_id ASC
            """,
            (effective_prompt, effective_model),
        ).fetchall()

        summary = MatchingBatchSummary(
            split=split,
            prompt_version=effective_prompt,
            model_name=effective_model,
        )

        upsert_payload: list[tuple[str, str, str, str, int, str]] = []
        for row in rows:
            extracted = ExtractedEntities.model_validate_json(
                str(row["extracted_json"])
            )
            requester = resolver.resolve(
                email=(
                    str(row["requester_email"])
                    if row["requester_email"] is not None
                    else None
                ),
                name=(
                    str(row["requester_name"])
                    if row["requester_name"] is not None
                    else None
                ),
            )
            signals, candidates, total_count = scorer.score_request(
                extracted=extracted,
                body=str(row["body"]),
            )
            persisted_split: PersistedSplit = (
                "train" if int(row["is_train"]) == 1 else "eval"
            )
            match_result = RequestMatchResult(
                id_pedido=str(row["request_id"]),
                split=persisted_split,
                requester=requester,
                search_signals=signals,
                candidate_count=total_count,
                candidates=candidates,
            )

            summary.total_processed += 1
            if total_count == 0:
                summary.zero_candidates += 1
            elif total_count == 1:
                summary.single_candidate += 1
            else:
                summary.multiple_candidates += 1

            upsert_payload.append(
                (
                    match_result.id_pedido,
                    match_result.split,
                    match_result.requester.model_dump_json(),
                    match_result.search_signals.model_dump_json(),
                    match_result.candidate_count,
                    json.dumps(
                        [cand.model_dump() for cand in match_result.candidates],
                        ensure_ascii=False,
                    ),
                )
            )

        conn.executemany(
            """
            INSERT INTO request_matches (
                id_pedido,
                split,
                requester_json,
                search_signals_json,
                candidate_count,
                candidates_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id_pedido) DO UPDATE SET
                split = excluded.split,
                requester_json = excluded.requester_json,
                search_signals_json = excluded.search_signals_json,
                candidate_count = excluded.candidate_count,
                candidates_json = excluded.candidates_json
            """,
            upsert_payload,
        )
        conn.commit()

    summary.elapsed_seconds = round(time.perf_counter() - started_at, 3)
    return summary


def evaluate_train_diagnostics(db_path: Path | None = None) -> TrainDiagnostics:
    """Gera o diagnóstico obrigatório de `candidate_count` e recall sobre `train`."""
    resolved_db = _resolve_db_path(db_path)
    dist: dict[str, dict[str, int]] = defaultdict(lambda: {"0": 0, "1": 0, ">=2": 0})
    escalar_sub: dict[str, dict[str, int]] = defaultdict(
        lambda: {"0": 0, "1": 0, ">=2": 0}
    )

    diagnostics = TrainDiagnostics()
    with _connect(resolved_db) as conn:
        rows = conn.execute(
            """
            SELECT
                m.id_pedido,
                m.candidate_count,
                m.candidates_json,
                t.action,
                t.protocol,
                t.source_file
            FROM request_matches m
            INNER JOIN train_labels t
                ON t.request_id = m.id_pedido
            ORDER BY m.id_pedido ASC
            """
        ).fetchall()

    for row in rows:
        diagnostics.total_train_matched += 1
        count = int(row["candidate_count"])
        bucket = "0" if count == 0 else ("1" if count == 1 else ">=2")
        action = str(row["action"])
        dist[action][bucket] += 1

        if action == "escalar":
            sub_key = (
                "ausente_na_base" if row["protocol"] is None else "politica_ou_folha"
            )
            escalar_sub[sub_key][bucket] += 1

        if action == "enviar":
            diagnostics.enviar_total += 1
            raw_cands = json.loads(str(row["candidates_json"]))
            candidates = [CandidateReceipt.model_validate(item) for item in raw_cands]
            expected_protocol = (
                str(row["protocol"]) if row["protocol"] is not None else None
            )
            expected_file = (
                str(row["source_file"]) if row["source_file"] is not None else None
            )
            matched_expected = any(
                cand.protocol == expected_protocol and cand.source_file == expected_file
                for cand in candidates
            )
            if matched_expected:
                diagnostics.enviar_recall_hits += 1
                if count == 1:
                    diagnostics.enviar_unique_exact_hits += 1

    diagnostics.distribution_by_action = {k: dict(v) for k, v in sorted(dist.items())}
    diagnostics.escalar_breakdown = {k: dict(v) for k, v in sorted(escalar_sub.items())}
    return diagnostics


def format_diagnostics_report(diagnostics: TrainDiagnostics) -> str:
    """Formata relatório textual estratificado por ação para inspeção CLI."""
    lines = [
        "=== Diagnóstico Fase 4 (train) ===",
        f"Total avaliado: {diagnostics.total_train_matched}",
        (
            f"Casos enviar: recall={diagnostics.enviar_recall_hits}/"
            f"{diagnostics.enviar_total} ({diagnostics.enviar_recall:.2%}), "
            f"unicidade exata={diagnostics.enviar_unique_exact_hits}/"
            f"{diagnostics.enviar_total} ({diagnostics.enviar_unique_precision:.2%})"
        ),
        "Distribuição de candidate_count por acao:",
    ]
    for action, buckets in diagnostics.distribution_by_action.items():
        lines.append(
            f"  - {action:18s}: 0={buckets['0']:3d} | 1={buckets['1']:3d} | "
            f">=2={buckets['>=2']:3d}"
        )
    if diagnostics.escalar_breakdown:
        lines.append("Detalhamento de escalar:")
        for sub_key, buckets in diagnostics.escalar_breakdown.items():
            lines.append(
                f"  - {sub_key:18s}: 0={buckets['0']:3d} | 1={buckets['1']:3d} | "
                f">=2={buckets['>=2']:3d}"
            )
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos da CLI da Fase 4."""
    parser = argparse.ArgumentParser(
        description=(
            "Executa busca e cruzamento determinístico entre `request_extractions` "
            "e `receipts`, persistindo candidatos em `request_matches`."
        )
    )
    parser.add_argument(
        "--split",
        choices=("train", "eval", "all"),
        default="all",
        help="Subconjunto de pedidos a processar (padrão: all).",
    )
    parser.add_argument(
        "--prompt-version",
        type=str,
        default=None,
        help="Versão do prompt de extração em `request_extractions`.",
    )
    parser.add_argument(
        "--model-name",
        type=str,
        default=None,
        help="Nome do modelo de extração em `request_extractions`.",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Caminho alternativo para o banco SQLite `olx.db`.",
    )
    parser.add_argument(
        "--evaluate",
        action="store_true",
        help="Imprime relatório diagnóstico de cardinalidade e recall sobre `train`.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do pipeline de busca e cruzamento determinístico."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    split = cast(SplitName, args.split)

    summary = run_matching_pipeline(
        split=split,
        db_path=args.db_path,
        prompt_version=args.prompt_version,
        model_name=args.model_name,
    )
    print(
        f"[Matching] split={summary.split} model={summary.model_name} "
        f"prompt={summary.prompt_version} processed={summary.total_processed} "
        f"zero={summary.zero_candidates} single={summary.single_candidate} "
        f"multiple={summary.multiple_candidates} elapsed={summary.elapsed_seconds:.3f}s"
    )

    if args.evaluate or split in ("train", "all"):
        diagnostics = evaluate_train_diagnostics(db_path=args.db_path)
        if diagnostics.total_train_matched > 0:
            print(format_diagnostics_report(diagnostics))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
