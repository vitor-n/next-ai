"""Pipeline determinístico e CLI da Fase 6 com persistência em `request_decisions`."""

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
from src.decision.router import DecisionRouter
from src.decision.schema import (
    DECISION_LINE_DESCRIPTIONS,
    DecisionBatchSummary,
    DecisionConfig,
)
from src.matching.schema import (
    CandidateReceipt,
    PersistedSplit,
    RequestMatchResult,
    ResolvedRequester,
    SearchSignals,
    SplitName,
)
from src.policy.schema import CandidateVerdict, PolicyVerdict, RuleEvaluation

logger = logging.getLogger(__name__)

_CREATE_DECISIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS request_decisions (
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
)
"""

_CREATE_DECISIONS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_request_decisions_split
    ON request_decisions(split)
"""

_ACTIONS: tuple[str, ...] = ("enviar", "pedir_informacao", "escalar")


class DecisionTrainDiagnostics(BaseModel):
    """Diagnóstico completo da Fase 6 frente ao gabarito `train_labels`."""

    model_config = ConfigDict(extra="forbid")

    total_train_evaluated: int = 0
    action_exact_hits: int = 0
    action_mismatches: list[str] = Field(default_factory=list)
    fatal_enviar_on_perm_escalar: list[str] = Field(default_factory=list)
    confusion_matrix: dict[str, dict[str, int]] = Field(default_factory=dict)
    enviar_total: int = 0
    enviar_proto_file_hits: int = 0
    enviar_proto_file_mismatches: list[str] = Field(default_factory=list)
    escalar_perm_total: int = 0
    escalar_perm_proto_file_hits: int = 0
    escalar_perm_proto_file_mismatches: list[str] = Field(default_factory=list)
    ambiguous_two_payments_total: int = 0
    ambiguous_two_payments_proto_hits: int = 0
    ambiguous_two_payments_proto_mismatches: list[str] = Field(default_factory=list)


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


def ensure_request_decisions_schema(conn: sqlite3.Connection) -> None:
    """Cria a tabela `request_decisions` e seu índice de forma idempotente."""
    conn.execute(_CREATE_DECISIONS_TABLE_SQL)
    conn.execute(_CREATE_DECISIONS_INDEX_SQL)
    conn.commit()


def _load_match_and_policy_pairs(
    conn: sqlite3.Connection,
    split: SplitName,
) -> list[tuple[RequestMatchResult, PolicyVerdict]]:
    """Carrega pares `(RequestMatchResult, PolicyVerdict)` por `id_pedido`."""
    base_sql = """
        SELECT
            m.id_pedido,
            m.split,
            m.requester_json,
            m.search_signals_json,
            m.candidate_count,
            m.candidates_json,
            p.candidate_verdicts_json,
            p.authorized_count,
            p.unauthorized_count,
            p.candidates_truncated,
            p.exposed_truncated,
            p.rules_json,
            p.flags_json,
            p.is_compliant,
            p.has_permission_violation,
            p.has_integrity_issue,
            p.created_at
        FROM request_matches m
        INNER JOIN request_policies p
            ON p.id_pedido = m.id_pedido
    """
    if split == "all":
        rows = conn.execute(f"{base_sql} ORDER BY m.id_pedido ASC").fetchall()
    elif split in ("train", "eval"):
        rows = conn.execute(
            f"{base_sql} WHERE m.split = ? ORDER BY m.id_pedido ASC",
            (split,),
        ).fetchall()
    else:
        raise ValueError(f"Split inválido: {split!r}")

    pairs: list[tuple[RequestMatchResult, PolicyVerdict]] = []
    for row in rows:
        persisted_split = cast(PersistedSplit, str(row["split"]))
        candidates = [
            CandidateReceipt.model_validate(item)
            for item in json.loads(str(row["candidates_json"]))
        ]
        match = RequestMatchResult(
            id_pedido=str(row["id_pedido"]),
            split=persisted_split,
            requester=ResolvedRequester.model_validate_json(str(row["requester_json"])),
            search_signals=SearchSignals.model_validate_json(
                str(row["search_signals_json"])
            ),
            candidate_count=int(row["candidate_count"]),
            candidates=candidates,
        )
        verdict = PolicyVerdict(
            id_pedido=str(row["id_pedido"]),
            split=persisted_split,
            candidate_verdicts=[
                CandidateVerdict.model_validate(item)
                for item in json.loads(str(row["candidate_verdicts_json"]))
            ],
            authorized_count=int(row["authorized_count"]),
            unauthorized_count=int(row["unauthorized_count"]),
            candidates_truncated=bool(int(row["candidates_truncated"])),
            exposed_truncated=bool(int(row["exposed_truncated"])),
            rules=[
                RuleEvaluation.model_validate(item)
                for item in json.loads(str(row["rules_json"]))
            ],
            flags=[str(item) for item in json.loads(str(row["flags_json"]))],
            is_compliant=bool(int(row["is_compliant"])),
            has_permission_violation=bool(int(row["has_permission_violation"])),
            has_integrity_issue=bool(int(row["has_integrity_issue"])),
            created_at=str(row["created_at"]),
        )
        pairs.append((match, verdict))
    return pairs


def run_decision_pipeline(
    *,
    split: SplitName = "all",
    db_path: Path | None = None,
    config: DecisionConfig | None = None,
) -> DecisionBatchSummary:
    """Executa o roteamento determinístico e persiste em `request_decisions`."""
    started_at = time.perf_counter()
    resolved_db = _resolve_db_path(db_path)
    router = DecisionRouter(config=config or DecisionConfig.from_settings())

    action_counts: dict[str, int] = {act: 0 for act in _ACTIONS}
    line_counts: dict[int, int] = {line: 0 for line in range(1, 10)}
    summary = DecisionBatchSummary(split=split)

    with _connect(resolved_db) as conn:
        ensure_request_decisions_schema(conn)
        pairs = _load_match_and_policy_pairs(conn, split)

        upsert_payload: list[
            tuple[str, str, str, str | None, str | None, int, str, str, int, str]
        ] = []

        for match, verdict in pairs:
            decision = router.route(match, verdict)
            summary.total_processed += 1
            action_counts[decision.acao] = action_counts.get(decision.acao, 0) + 1
            line_counts[decision.decision_line] = (
                line_counts.get(decision.decision_line, 0) + 1
            )
            if decision.edge_case:
                summary.edge_case_count += 1

            upsert_payload.append(
                (
                    decision.id_pedido,
                    decision.split,
                    decision.acao,
                    decision.protocolo,
                    decision.arquivo,
                    int(decision.decision_line),
                    decision.rule_applied,
                    decision.reason_code,
                    int(decision.edge_case),
                    json.dumps(decision.evidence, ensure_ascii=False),
                )
            )

        conn.executemany(
            """
            INSERT INTO request_decisions (
                id_pedido,
                split,
                acao,
                protocolo,
                arquivo,
                decision_line,
                rule_applied,
                reason_code,
                edge_case,
                evidence_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id_pedido) DO UPDATE SET
                split = excluded.split,
                acao = excluded.acao,
                protocolo = excluded.protocolo,
                arquivo = excluded.arquivo,
                decision_line = excluded.decision_line,
                rule_applied = excluded.rule_applied,
                reason_code = excluded.reason_code,
                edge_case = excluded.edge_case,
                evidence_json = excluded.evidence_json
            """,
            upsert_payload,
        )
        conn.commit()

    summary.action_counts = action_counts
    summary.line_counts = line_counts
    summary.elapsed_seconds = round(time.perf_counter() - started_at, 3)
    return summary


def evaluate_decision_train_diagnostics(
    db_path: Path | None = None,
) -> DecisionTrainDiagnostics:
    """Compara `request_decisions` contra `train_labels` (matriz e gate rígido)."""
    resolved_db = _resolve_db_path(db_path)
    diagnostics = DecisionTrainDiagnostics()
    matrix: dict[str, dict[str, int]] = defaultdict(
        lambda: {act: 0 for act in _ACTIONS}
    )

    with _connect(resolved_db) as conn:
        rows = conn.execute(
            """
            SELECT
                d.id_pedido,
                d.acao,
                d.protocolo,
                d.arquivo,
                d.decision_line,
                t.action AS expected_action,
                t.protocol AS expected_protocol,
                t.source_file AS expected_file,
                t.reason AS expected_reason
            FROM request_decisions d
            INNER JOIN train_labels t
                ON t.request_id = d.id_pedido
            ORDER BY d.id_pedido ASC
            """
        ).fetchall()

    for row in rows:
        diagnostics.total_train_evaluated += 1
        id_pedido = str(row["id_pedido"])
        pred_action = str(row["acao"])
        exp_action = str(row["expected_action"])
        pred_proto = str(row["protocolo"]) if row["protocolo"] is not None else None
        pred_file = str(row["arquivo"]) if row["arquivo"] is not None else None
        exp_proto = (
            str(row["expected_protocol"])
            if row["expected_protocol"] is not None
            else None
        )
        exp_file = (
            str(row["expected_file"]) if row["expected_file"] is not None else None
        )

        matrix[exp_action][pred_action] = matrix[exp_action].get(pred_action, 0) + 1

        if pred_action == exp_action:
            diagnostics.action_exact_hits += 1
        else:
            diagnostics.action_mismatches.append(
                f"{id_pedido}(exp={exp_action}, pred={pred_action}, "
                f"line={row['decision_line']})"
            )

        if (
            exp_action == "escalar"
            and exp_proto is not None
            and pred_action == "enviar"
        ):
            diagnostics.fatal_enviar_on_perm_escalar.append(id_pedido)

        if exp_action == "enviar":
            diagnostics.enviar_total += 1
            if pred_proto == exp_proto and pred_file == exp_file:
                diagnostics.enviar_proto_file_hits += 1
            else:
                diagnostics.enviar_proto_file_mismatches.append(
                    f"{id_pedido}(exp=({exp_proto}, {exp_file}), "
                    f"pred=({pred_proto}, {pred_file}))"
                )

        elif exp_action == "escalar" and exp_proto is not None:
            diagnostics.escalar_perm_total += 1
            if pred_proto == exp_proto and pred_file == exp_file:
                diagnostics.escalar_perm_proto_file_hits += 1
            else:
                diagnostics.escalar_perm_proto_file_mismatches.append(
                    f"{id_pedido}(exp=({exp_proto}, {exp_file}), "
                    f"pred=({pred_proto}, {pred_file}))"
                )

        elif exp_action == "pedir_informacao" and exp_proto is not None:
            diagnostics.ambiguous_two_payments_total += 1
            if pred_proto == exp_proto:
                diagnostics.ambiguous_two_payments_proto_hits += 1
            else:
                diagnostics.ambiguous_two_payments_proto_mismatches.append(id_pedido)

    diagnostics.confusion_matrix = {
        act: dict(matrix[act]) for act in _ACTIONS if act in matrix
    }
    return diagnostics


def format_decision_line_table(
    line_counts: dict[int, int],
    *,
    total: int,
    title: str = "Contagem por Linha da Tabela (Seção 3)",
) -> str:
    """Formata tabela de contagem por linha (1 a 9) destacando linhas 7, 8 e 9."""
    lines = [
        f"=== {title} ===",
        f"{'#':>2s} | {'Qtd':>6s} | {'%':>6s} | Descrição",
        "-" * 78,
    ]
    for line_num in range(1, 10):
        count = line_counts.get(line_num, 0)
        pct = (count / total * 100.0) if total > 0 else 0.0
        marker = " *" if line_num in (7, 8, 9) else "  "
        desc = DECISION_LINE_DESCRIPTIONS[line_num]
        lines.append(f"{line_num:2d} | {count:6d} | {pct:5.2f}% |{marker}{desc}")
    line_9_pct = (line_counts.get(9, 0) / total * 100.0) if total > 0 else 0.0
    if line_9_pct > 2.0:
        lines.append(f"[ALERTA] Linha 9 ({line_9_pct:.2f}%) excede o limite de 2%!")
    return "\n".join(lines)


def format_decision_diagnostics_report(
    diagnostics: DecisionTrainDiagnostics,
) -> str:
    """Formata relatório diagnóstico e matriz de confusão sobre `train`."""
    lines = [
        "=== Diagnóstico Fase 6 (train) ===",
        (
            f"Acurácia de ação: {diagnostics.action_exact_hits}/"
            f"{diagnostics.total_train_evaluated}"
        ),
        (
            f"Gate rígido (enviar em escalar por permissão): "
            f"{len(diagnostics.fatal_enviar_on_perm_escalar)} (esperado: 0)"
        ),
        (
            f"Enviar (protocolo + arquivo exatos): "
            f"{diagnostics.enviar_proto_file_hits}/{diagnostics.enviar_total}"
        ),
        (
            f"Escalar por permissão (protocolo + arquivo exatos): "
            f"{diagnostics.escalar_perm_proto_file_hits}/"
            f"{diagnostics.escalar_perm_total}"
        ),
        (
            f"Pedir informação - 2 pagamentos (protocolo exato): "
            f"{diagnostics.ambiguous_two_payments_proto_hits}/"
            f"{diagnostics.ambiguous_two_payments_total}"
        ),
        "Matriz de confusão (linhas = real, colunas = predito):",
        f"{'Real / Predito':18s} | {'enviar':>8s} | {'pedir_in':>8s} | {'escalar':>8s}",
        "-" * 52,
    ]
    for real_act in _ACTIONS:
        row = diagnostics.confusion_matrix.get(real_act, {})
        lines.append(
            f"{real_act:18s} | {row.get('enviar', 0):8d} | "
            f"{row.get('pedir_informacao', 0):8d} | {row.get('escalar', 0):8d}"
        )
    if diagnostics.action_mismatches:
        mismatches = ", ".join(diagnostics.action_mismatches)
        lines.append(f"Divergências de ação: {mismatches}")
    if diagnostics.enviar_proto_file_mismatches:
        lines.append(
            "Divergências enviar (proto/arq): "
            + ", ".join(diagnostics.enviar_proto_file_mismatches)
        )
    if diagnostics.escalar_perm_proto_file_mismatches:
        lines.append(
            "Divergências escalar perm (proto/arq): "
            + ", ".join(diagnostics.escalar_perm_proto_file_mismatches)
        )
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos da CLI da Fase 6."""
    parser = argparse.ArgumentParser(
        description=(
            "Executa decisão determinística de roteamento sobre `request_matches` "
            "e `request_policies`, persistindo em `request_decisions`."
        )
    )
    parser.add_argument(
        "--split",
        choices=("train", "eval", "all"),
        default="all",
        help="Subconjunto de pedidos a rotear (padrão: all).",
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
        help="Imprime matriz de confusão e diagnóstico detalhado sobre `train`.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do pipeline de decisão de roteamento."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    split = cast(SplitName, args.split)

    summary = run_decision_pipeline(split=split, db_path=args.db_path)
    print(
        f"[Decision] split={summary.split} processed={summary.total_processed} "
        f"enviar={summary.action_counts.get('enviar', 0)} "
        f"pedir_informacao={summary.action_counts.get('pedir_informacao', 0)} "
        f"escalar={summary.action_counts.get('escalar', 0)} "
        f"edge_cases={summary.edge_case_count} "
        f"elapsed={summary.elapsed_seconds:.3f}s"
    )
    print(
        format_decision_line_table(
            summary.line_counts,
            total=summary.total_processed,
            title=f"Contagem por Linha da Tabela ({summary.split})",
        )
    )

    if args.evaluate or split in ("train", "all"):
        diagnostics = evaluate_decision_train_diagnostics(db_path=args.db_path)
        if diagnostics.total_train_evaluated > 0:
            print(format_decision_diagnostics_report(diagnostics))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
