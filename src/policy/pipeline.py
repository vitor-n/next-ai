"""Pipeline determinístico e CLI da Fase 5 com persistência em `request_policies`."""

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
from src.etl.normalizer import normalize_cnpj
from src.matching.schema import (
    CandidateReceipt,
    PersistedSplit,
    RequestMatchResult,
    ResolvedRequester,
    SearchSignals,
    SplitName,
)
from src.policy.evaluator import PolicyEvaluator
from src.policy.rules import normalize_cost_center_code, normalize_text_key
from src.policy.schema import (
    CandidateVerdict,
    CostCenterInfo,
    PolicyBatchSummary,
    PolicyConfig,
    PolicyReferenceData,
    RuleEvaluation,
)

logger = logging.getLogger(__name__)

_CREATE_POLICIES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS request_policies (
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
)
"""

_CREATE_POLICIES_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_request_policies_split
    ON request_policies(split)
"""

_RULE_ORDER: tuple[str, ...] = (
    "RULE_1_PAYROLL",
    "RULE_2_COST_CENTER_AREA",
    "RULE_3_AMBIGUITY",
    "RULE_4_BANK_PRIVACY",
    "RULE_5_NO_RECEIPT",
    "RULE_6_MINIMUM_INFO",
    "REQ_01_REQUESTER",
    "INTEGRITY",
)


class PolicyTrainDiagnostics(BaseModel):
    """Diagnóstico de conformidade das regras sobre o gabarito `train_labels`."""

    model_config = ConfigDict(extra="forbid")

    total_train_evaluated: int = 0
    rules_populated_count: int = 0
    enviar_total: int = 0
    enviar_authorized_and_intact: int = 0
    enviar_false_positive_blocks: list[str] = Field(default_factory=list)
    enviar_integrity_failures: list[str] = Field(default_factory=list)
    escalar_perm_total: int = 0
    escalar_perm_folha_total: int = 0
    escalar_perm_folha_blocked: int = 0
    escalar_perm_area_total: int = 0
    escalar_perm_area_blocked: int = 0
    escalar_perm_missed_blocks: list[str] = Field(default_factory=list)
    rule_status_counts: dict[str, dict[str, int]] = Field(default_factory=dict)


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


def ensure_request_policies_schema(conn: sqlite3.Connection) -> None:
    """Cria a tabela `request_policies` e seu índice de forma idempotente."""
    conn.execute(_CREATE_POLICIES_TABLE_SQL)
    conn.execute(_CREATE_POLICIES_INDEX_SQL)
    conn.commit()


def load_policy_reference_data(conn: sqlite3.Connection) -> PolicyReferenceData:
    """Carrega `cost_centers` e `suppliers` de `olx.db` em memória."""
    cost_centers: dict[str, CostCenterInfo] = {}
    for row in conn.execute(
        "SELECT code, owner_area, is_restricted, allowed_areas FROM cost_centers"
    ).fetchall():
        code = normalize_cost_center_code(str(row["code"]))
        if not code:
            continue
        raw_allowed = row["allowed_areas"]
        allowed_areas: tuple[str, ...] = ()
        if raw_allowed:
            try:
                parsed = json.loads(str(raw_allowed))
                if isinstance(parsed, list):
                    allowed_areas = tuple(str(item) for item in parsed)
            except json.JSONDecodeError:
                allowed_areas = ()
        cost_centers[code] = CostCenterInfo(
            code=code,
            owner_area=str(row["owner_area"]).strip(),
            is_restricted=bool(int(row["is_restricted"])),
            allowed_areas=allowed_areas,
        )

    suppliers_by_cnpj: dict[str, str] = {}
    suppliers_by_name: dict[str, str] = {}
    for row in conn.execute(
        "SELECT cnpj, legal_name, default_cost_center FROM suppliers"
    ).fetchall():
        default_cc = normalize_cost_center_code(str(row["default_cost_center"]))
        if not default_cc:
            continue
        raw_cnpj = str(row["cnpj"]) if row["cnpj"] is not None else ""
        normalized_cnpj, _ = normalize_cnpj(raw_cnpj)
        if normalized_cnpj:
            suppliers_by_cnpj[normalized_cnpj] = default_cc
        name_key = normalize_text_key(
            str(row["legal_name"]) if row["legal_name"] is not None else None
        )
        if name_key:
            suppliers_by_name[name_key] = default_cc

    return PolicyReferenceData(
        cost_centers=cost_centers,
        suppliers_by_cnpj=suppliers_by_cnpj,
        suppliers_by_name=suppliers_by_name,
    )


def _load_request_matches(
    conn: sqlite3.Connection,
    split: SplitName,
) -> list[RequestMatchResult]:
    """Carrega linhas de `request_matches` filtradas pelo split solicitado."""
    if split == "all":
        rows = conn.execute(
            """
            SELECT
                id_pedido,
                split,
                requester_json,
                search_signals_json,
                candidate_count,
                candidates_json
            FROM request_matches
            ORDER BY id_pedido ASC
            """
        ).fetchall()
    elif split in ("train", "eval"):
        rows = conn.execute(
            """
            SELECT
                id_pedido,
                split,
                requester_json,
                search_signals_json,
                candidate_count,
                candidates_json
            FROM request_matches
            WHERE split = ?
            ORDER BY id_pedido ASC
            """,
            (split,),
        ).fetchall()
    else:
        raise ValueError(f"Split inválido: {split!r}")

    matches: list[RequestMatchResult] = []
    for row in rows:
        raw_candidates = json.loads(str(row["candidates_json"]))
        candidates = [CandidateReceipt.model_validate(item) for item in raw_candidates]
        matches.append(
            RequestMatchResult(
                id_pedido=str(row["id_pedido"]),
                split=cast(PersistedSplit, str(row["split"])),
                requester=ResolvedRequester.model_validate_json(
                    str(row["requester_json"])
                ),
                search_signals=SearchSignals.model_validate_json(
                    str(row["search_signals_json"])
                ),
                candidate_count=int(row["candidate_count"]),
                candidates=candidates,
            )
        )
    return matches


def run_policy_pipeline(
    *,
    split: SplitName = "all",
    db_path: Path | None = None,
    config: PolicyConfig | None = None,
) -> PolicyBatchSummary:
    """Executa a verificação de política e persiste em `request_policies`."""
    started_at = time.perf_counter()
    resolved_db = _resolve_db_path(db_path)
    active_config = config or PolicyConfig.from_settings()

    rule_counts: dict[str, dict[str, int]] = defaultdict(
        lambda: {"pass": 0, "fail": 0, "triggered": 0, "not_applicable": 0}
    )

    summary = PolicyBatchSummary(split=split)

    with _connect(resolved_db) as conn:
        ensure_request_policies_schema(conn)
        reference = load_policy_reference_data(conn)
        evaluator = PolicyEvaluator(reference=reference, config=active_config)
        matches = _load_request_matches(conn, split)

        upsert_payload: list[
            tuple[str, str, str, int, int, int, int, str, str, int, int, int, str]
        ] = []

        for match in matches:
            verdict = evaluator.evaluate(match)

            summary.total_processed += 1
            if verdict.is_compliant:
                summary.compliant_count += 1
            if verdict.has_permission_violation:
                summary.permission_violation_count += 1
            if verdict.has_integrity_issue:
                summary.integrity_issue_count += 1

            for rule in verdict.rules:
                rule_counts[rule.rule_id][rule.status] += 1

            upsert_payload.append(
                (
                    verdict.id_pedido,
                    verdict.split,
                    json.dumps(
                        [v.model_dump() for v in verdict.candidate_verdicts],
                        ensure_ascii=False,
                    ),
                    verdict.authorized_count,
                    verdict.unauthorized_count,
                    int(verdict.candidates_truncated),
                    int(verdict.exposed_truncated),
                    json.dumps(
                        [r.model_dump() for r in verdict.rules],
                        ensure_ascii=False,
                    ),
                    json.dumps(verdict.flags, ensure_ascii=False),
                    int(verdict.is_compliant),
                    int(verdict.has_permission_violation),
                    int(verdict.has_integrity_issue),
                    verdict.created_at,
                )
            )

        conn.executemany(
            """
            INSERT INTO request_policies (
                id_pedido,
                split,
                candidate_verdicts_json,
                authorized_count,
                unauthorized_count,
                candidates_truncated,
                exposed_truncated,
                rules_json,
                flags_json,
                is_compliant,
                has_permission_violation,
                has_integrity_issue,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id_pedido) DO UPDATE SET
                split = excluded.split,
                candidate_verdicts_json = excluded.candidate_verdicts_json,
                authorized_count = excluded.authorized_count,
                unauthorized_count = excluded.unauthorized_count,
                candidates_truncated = excluded.candidates_truncated,
                exposed_truncated = excluded.exposed_truncated,
                rules_json = excluded.rules_json,
                flags_json = excluded.flags_json,
                is_compliant = excluded.is_compliant,
                has_permission_violation = excluded.has_permission_violation,
                has_integrity_issue = excluded.has_integrity_issue,
                created_at = excluded.created_at
            """,
            upsert_payload,
        )
        conn.commit()

    ordered_counts: dict[str, dict[str, int]] = {}
    for rule_id in _RULE_ORDER:
        if rule_id in rule_counts:
            ordered_counts[rule_id] = dict(rule_counts[rule_id])
    for rule_id, counts in sorted(rule_counts.items()):
        if rule_id not in ordered_counts:
            ordered_counts[rule_id] = dict(counts)

    summary.rule_status_counts = ordered_counts
    summary.elapsed_seconds = round(time.perf_counter() - started_at, 3)
    return summary


def evaluate_policy_train_diagnostics(
    db_path: Path | None = None,
) -> PolicyTrainDiagnostics:
    """Avalia os vereditos persistidos em `request_policies` frente a `train_labels`."""
    resolved_db = _resolve_db_path(db_path)
    diagnostics = PolicyTrainDiagnostics()
    rule_counts: dict[str, dict[str, int]] = defaultdict(
        lambda: {"pass": 0, "fail": 0, "triggered": 0, "not_applicable": 0}
    )

    with _connect(resolved_db) as conn:
        rows = conn.execute(
            """
            SELECT
                p.id_pedido,
                p.candidate_verdicts_json,
                p.rules_json,
                t.action,
                t.protocol,
                t.source_file,
                t.reason
            FROM request_policies p
            INNER JOIN train_labels t
                ON t.request_id = p.id_pedido
            ORDER BY p.id_pedido ASC
            """
        ).fetchall()

    for row in rows:
        diagnostics.total_train_evaluated += 1
        id_pedido = str(row["id_pedido"])
        raw_rules = json.loads(str(row["rules_json"]))
        rules = [RuleEvaluation.model_validate(item) for item in raw_rules]
        if rules:
            diagnostics.rules_populated_count += 1
            for rule in rules:
                rule_counts[rule.rule_id][rule.status] += 1

        raw_verdicts = json.loads(str(row["candidate_verdicts_json"]))
        verdicts = [CandidateVerdict.model_validate(item) for item in raw_verdicts]

        action = str(row["action"])
        expected_protocol = (
            str(row["protocol"]) if row["protocol"] is not None else None
        )
        expected_file = (
            str(row["source_file"]) if row["source_file"] is not None else None
        )
        reason_text = str(row["reason"]) if row["reason"] is not None else ""

        expected_verdict = next(
            (
                v
                for v in verdicts
                if v.protocol == expected_protocol and v.source_file == expected_file
            ),
            None,
        )

        if action == "enviar":
            diagnostics.enviar_total += 1
            if expected_verdict is None or not expected_verdict.authorized:
                diagnostics.enviar_false_positive_blocks.append(id_pedido)
            elif not expected_verdict.integrity_ok:
                diagnostics.enviar_integrity_failures.append(id_pedido)
            else:
                diagnostics.enviar_authorized_and_intact += 1

        elif action == "escalar" and expected_protocol is not None:
            diagnostics.escalar_perm_total += 1
            is_folha_label = (
                "folha" in reason_text.casefold()
                or "cc-rh-02" in reason_text.casefold()
            )
            if is_folha_label:
                diagnostics.escalar_perm_folha_total += 1
            else:
                diagnostics.escalar_perm_area_total += 1

            if expected_verdict is not None and not expected_verdict.authorized:
                if is_folha_label:
                    diagnostics.escalar_perm_folha_blocked += 1
                else:
                    diagnostics.escalar_perm_area_blocked += 1
            else:
                diagnostics.escalar_perm_missed_blocks.append(id_pedido)

    ordered_counts: dict[str, dict[str, int]] = {}
    for rule_id in _RULE_ORDER:
        if rule_id in rule_counts:
            ordered_counts[rule_id] = dict(rule_counts[rule_id])
    diagnostics.rule_status_counts = ordered_counts
    return diagnostics


def format_rule_table(
    rule_status_counts: dict[str, dict[str, int]],
    *,
    title: str = "Resultados por Regra",
) -> str:
    """Formata tabela tabular de status por regra para inspeção em terminal."""
    lines = [
        f"=== {title} ===",
        f"{'Regra':26s} | {'pass':>6s} | {'fail':>6s} | {'trig':>6s} | {'n/a':>6s}",
        "-" * 62,
    ]
    for rule_id, counts in rule_status_counts.items():
        lines.append(
            f"{rule_id:26s} | {counts.get('pass', 0):6d} | "
            f"{counts.get('fail', 0):6d} | {counts.get('triggered', 0):6d} | "
            f"{counts.get('not_applicable', 0):6d}"
        )
    return "\n".join(lines)


def format_policy_diagnostics_report(diagnostics: PolicyTrainDiagnostics) -> str:
    """Formata relatório diagnóstico da Fase 5 sobre o gabarito `train`."""
    blocked_perm = (
        diagnostics.escalar_perm_folha_blocked + diagnostics.escalar_perm_area_blocked
    )
    lines = [
        "=== Diagnóstico Fase 5 (train) ===",
        (
            f"Total avaliado: {diagnostics.total_train_evaluated} "
            f"(rules_json preenchido: {diagnostics.rules_populated_count}/"
            f"{diagnostics.total_train_evaluated})"
        ),
        (
            f"Casos enviar (esperado authorized=True & integrity_ok=True): "
            f"{diagnostics.enviar_authorized_and_intact}/{diagnostics.enviar_total}"
        ),
        (
            f"Falsos positivos de bloqueio em enviar: "
            f"{len(diagnostics.enviar_false_positive_blocks)}"
        ),
        (
            f"Falhas de integridade em enviar: "
            f"{len(diagnostics.enviar_integrity_failures)}"
        ),
        (
            f"Casos escalar por permissão (esperado authorized=False): "
            f"{blocked_perm}/{diagnostics.escalar_perm_total} "
            f"(folha: {diagnostics.escalar_perm_folha_blocked}/"
            f"{diagnostics.escalar_perm_folha_total}, "
            f"área: {diagnostics.escalar_perm_area_blocked}/"
            f"{diagnostics.escalar_perm_area_total})"
        ),
        (
            f"Bloqueios perdidos (escalar permissão): "
            f"{len(diagnostics.escalar_perm_missed_blocks)}"
        ),
    ]
    if diagnostics.enviar_false_positive_blocks:
        fp_ids = ", ".join(diagnostics.enviar_false_positive_blocks)
        lines.append(f"  IDs FP bloqueio: {fp_ids}")
    if diagnostics.enviar_integrity_failures:
        int_ids = ", ".join(diagnostics.enviar_integrity_failures)
        lines.append(f"  IDs falha integridade: {int_ids}")
    if diagnostics.escalar_perm_missed_blocks:
        missed_ids = ", ".join(diagnostics.escalar_perm_missed_blocks)
        lines.append(f"  IDs bloqueio perdido: {missed_ids}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos da CLI da Fase 5."""
    parser = argparse.ArgumentParser(
        description=(
            "Executa verificação determinística das regras de política sobre "
            "`request_matches` e persiste vereditos em `request_policies`."
        )
    )
    parser.add_argument(
        "--split",
        choices=("train", "eval", "all"),
        default="all",
        help="Subconjunto de pedidos a avaliar (padrão: all).",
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
        help="Imprime diagnóstico detalhado contra `train_labels`.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do pipeline de verificação de regras de política."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    split = cast(SplitName, args.split)

    summary = run_policy_pipeline(
        split=split,
        db_path=args.db_path,
    )
    print(
        f"[Policy] split={summary.split} processed={summary.total_processed} "
        f"compliant={summary.compliant_count} "
        f"perm_violations={summary.permission_violation_count} "
        f"integrity_issues={summary.integrity_issue_count} "
        f"elapsed={summary.elapsed_seconds:.3f}s"
    )
    if summary.rule_status_counts:
        print(
            format_rule_table(
                summary.rule_status_counts,
                title=f"Resultados por Regra ({summary.split})",
            )
        )

    if args.evaluate or split in ("train", "all"):
        diagnostics = evaluate_policy_train_diagnostics(db_path=args.db_path)
        if diagnostics.total_train_evaluated > 0:
            print(format_policy_diagnostics_report(diagnostics))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
