"""Orquestração do pipeline ETL: leitura, deduplicação Polars, SQLite e log JSON."""

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import polars as pl

from src.config import PROJECT_ROOT, settings
from src.etl.adapters import load_cost_center_catalog
from src.etl.database import load_train_answers, write_unified_sqlite
from src.etl.parsers import DiscardReason, FormatName, ParseResult, get_parser
from src.policy.catalog import PolicyCatalog
from src.requests.loaders import (
    load_csv_requests,
    load_email_requests,
    load_slack_requests,
)
from src.requests.models import PaymentRequest

_SUPPORTED_EXTENSIONS = {".txt", ".xml", ".xlsx", ".xls"}
_EXCLUDED_RAW_DIRS = {"pedidos", "treino"}
_ALL_FORMATS: tuple[FormatName, ...] = ("txt", "xml", "excel")
_ALL_DISCARD_REASONS: tuple[DiscardReason, ...] = (
    "total_row",
    "empty",
    "no_protocol",
    "malformed_row",
)
_RECEIPT_SCHEMA: dict[str, pl.DataType] = {
    "protocol": pl.String(),
    "payment_date": pl.String(),
    "amount_cents": pl.Int64(),
    "cnpj": pl.String(),
    "beneficiary_name": pl.String(),
    "cost_center": pl.String(),
    "version": pl.Int64(),
    "masked_account": pl.String(),
    "source_file": pl.String(),
    "quality_flags": pl.String(),
    "_format": pl.String(),
    "_row_order": pl.Int64(),
}


@dataclass(slots=True)
class _FormatAccumulator:
    """Acumula métricas de leitura, descartes, flags e erros de um formato."""

    files: int = 0
    read: int = 0
    valid: int = 0
    discarded_by_reason: dict[DiscardReason, int] = field(
        default_factory=lambda: {r: 0 for r in _ALL_DISCARD_REASONS}
    )
    discard_samples: dict[DiscardReason, list[dict[str, str]]] = field(
        default_factory=lambda: {r: [] for r in _ALL_DISCARD_REASONS}
    )
    flags_by_reason: Counter[str] = field(default_factory=Counter)
    file_errors: list[dict[str, str]] = field(default_factory=list)


def _resolve_path(custom: Path | str | None, setting_value: Any) -> Path:
    """Resolve caminho customizado ou valor do settings.toml relativo à raiz."""
    path = Path(custom) if custom is not None else Path(str(setting_value))
    return path if path.is_absolute() else PROJECT_ROOT / path


def _discover_receipt_files(raw_root: Path, catalog_path: Path) -> list[Path]:
    """Descobre arquivos de comprovantes ordenados alfabeticamente por source_file."""
    search_root = (
        raw_root / "comprovantes" if (raw_root / "comprovantes").is_dir() else raw_root
    )
    resolved_catalog = catalog_path.resolve() if catalog_path.exists() else None
    discovered: list[Path] = []
    for candidate in search_root.rglob("*"):
        if not candidate.is_file() or candidate.name.startswith("~$"):
            continue
        if candidate.suffix.lower() not in _SUPPORTED_EXTENSIONS:
            continue
        if resolved_catalog is not None and candidate.resolve() == resolved_catalog:
            continue
        rel_parts = candidate.relative_to(search_root).parts
        if rel_parts and rel_parts[0] in _EXCLUDED_RAW_DIRS:
            continue
        discovered.append(candidate)
    return sorted(discovered, key=lambda p: (p.name, str(p)))


def _ingest_result(
    res: ParseResult,
    acc: _FormatAccumulator,
    rows: list[dict[str, Any]],
    flag_samples: dict[str, list[dict[str, Any]]],
    sample_limit: int,
) -> None:
    """Incorpora o resultado de um arquivo nos acumuladores e linhas Polars."""
    acc.files += 1
    acc.read += res.read_count
    acc.valid += len(res.receipts)
    acc.file_errors.extend(res.file_errors)
    for reason in _ALL_DISCARD_REASONS:
        acc.discarded_by_reason[reason] += res.discarded_by_reason[reason]
        fmt_bucket = acc.discard_samples[reason]
        remaining = sample_limit - len(fmt_bucket)
        if remaining > 0:
            fmt_bucket.extend(res.discard_samples[reason][:remaining])

    for receipt in res.receipts:
        acc.flags_by_reason.update(receipt.quality_flags)
        for flag in receipt.quality_flags:
            fbucket = flag_samples.setdefault(flag, [])
            if len(fbucket) < sample_limit:
                fbucket.append(
                    {
                        "protocol": receipt.protocol,
                        "format": res.format_name,
                        "source_file": receipt.source_file,
                        "masked_account": receipt.masked_account,
                        "quality_flags": receipt.quality_flags,
                    }
                )
        rows.append(
            {
                "protocol": receipt.protocol,
                "payment_date": (
                    receipt.payment_date.isoformat()
                    if receipt.payment_date is not None
                    else None
                ),
                "amount_cents": receipt.amount_cents,
                "cnpj": receipt.cnpj,
                "beneficiary_name": receipt.beneficiary_name,
                "cost_center": receipt.cost_center,
                "version": receipt.version,
                "masked_account": receipt.masked_account,
                "source_file": receipt.source_file,
                "quality_flags": json.dumps(receipt.quality_flags, ensure_ascii=False),
                "_format": res.format_name,
                "_row_order": len(rows),
            }
        )


def _deduplicate_frame(df: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Deduplica por protocol priorizando maior version e completude de campos."""
    if df.height == 0:
        empty_ranked = df.with_columns(
            pl.lit(0, dtype=pl.Int64).alias("_dup_rank"),
            pl.lit(0, dtype=pl.Int64).alias("_kept_version"),
            pl.lit("", dtype=pl.String).alias("_kept_source_file"),
        )
        return empty_ranked, empty_ranked

    with_proto = df.filter(pl.col("protocol").is_not_null())
    without_proto = df.filter(pl.col("protocol").is_null()).with_columns(
        pl.lit(0, dtype=pl.Int64).alias("_dup_rank"),
        pl.col("version").alias("_kept_version"),
        pl.col("source_file").alias("_kept_source_file"),
    )

    if with_proto.height == 0:
        empty_dropped = without_proto.head(0)
        return without_proto.sort(by=["source_file", "_row_order"]), empty_dropped

    completeness_expr = pl.sum_horizontal(
        pl.col(col).is_not_null().cast(pl.Int64)
        for col in (
            "payment_date",
            "amount_cents",
            "cnpj",
            "beneficiary_name",
            "cost_center",
            "masked_account",
        )
    )
    scored_df = with_proto.with_columns(
        completeness_expr.alias("_completeness"),
    )
    sorted_df = scored_df.sort(
        by=["protocol", "version", "_completeness", "source_file", "_row_order"],
        descending=[False, True, True, False, False],
        maintain_order=True,
    )
    ranked_df = sorted_df.drop("_completeness").with_columns(
        pl.int_range(pl.len()).over("protocol").alias("_dup_rank"),
        pl.col("version").first().over("protocol").alias("_kept_version"),
        pl.col("source_file").first().over("protocol").alias("_kept_source_file"),
    )
    proto_winners = ranked_df.filter(pl.col("_dup_rank") == 0)
    dropped = ranked_df.filter(pl.col("_dup_rank") > 0).sort(
        by=["protocol", "_dup_rank"]
    )
    winners = (
        pl.concat([proto_winners, without_proto], how="vertical")
        if without_proto.height > 0
        else proto_winners
    ).sort(by=["source_file", "_row_order"])
    return winners, dropped


def _load_policy_catalog_safe(cc_path: Path) -> PolicyCatalog | None:
    """Carrega PolicyCatalog quando todas as abas oficiais estiverem disponíveis."""
    if not cc_path.exists():
        return None
    try:
        return PolicyCatalog.from_excel(cc_path)
    except Exception:
        return None


def _load_available_requests(
    policy_catalog: PolicyCatalog | None,
    *,
    csv_path: Path,
    slack_path: Path,
    emails_dir: Path,
) -> list[PaymentRequest]:
    """Carrega pedidos disponíveis nos canais existentes ordenados por id_pedido."""
    if policy_catalog is None:
        return []
    requests: list[PaymentRequest] = []
    if csv_path.is_file():
        requests.extend(load_csv_requests(policy_catalog, path=csv_path))
    if slack_path.is_file():
        requests.extend(load_slack_requests(policy_catalog, path=slack_path))
    if emails_dir.is_dir() and any(emails_dir.glob("*.eml")):
        requests.extend(load_email_requests(policy_catalog, directory=emails_dir))
    requests.sort(key=lambda r: r.request_id)
    return requests


def _summarize_duplicates(
    dropped_df: pl.DataFrame,
    sample_limit: int,
) -> tuple[dict[str, int], dict[str, Any]]:
    """Extrai contagem integral por formato e amostra limitada de duplicados."""
    dedup_by_fmt = {fmt: 0 for fmt in _ALL_FORMATS}
    higher_ver = 0
    same_ver = 0
    records: list[dict[str, Any]] = []

    cols = (
        "protocol",
        "_kept_version",
        "_kept_source_file",
        "version",
        "source_file",
        "_format",
    )
    for proto, kept_v, kept_src, drop_v, drop_src, fmt in dropped_df.select(
        cols
    ).iter_rows():
        dedup_by_fmt[fmt] = dedup_by_fmt.get(fmt, 0) + 1
        if kept_v > drop_v:
            higher_ver += 1
            resolution = "higher_version_won"
        else:
            same_ver += 1
            resolution = "same_version_tie_first_won"
        if len(records) < sample_limit:
            records.append(
                {
                    "protocol": proto,
                    "kept_version": kept_v,
                    "kept_source_file": kept_src,
                    "dropped_version": drop_v,
                    "dropped_source_file": drop_src,
                    "dropped_format": fmt,
                    "resolution": resolution,
                }
            )

    distinct_protos = (
        dropped_df.select(pl.col("protocol").n_unique()).item()
        if dropped_df.height > 0
        else 0
    )
    summary = {
        "total_removed": dropped_df.height,
        "distinct_protocols": int(distinct_protos),
        "by_resolution": {
            "higher_version_won": higher_ver,
            "same_version_tie_first_won": same_ver,
        },
        "records": records,
    }
    return dedup_by_fmt, summary


def _count_written_flags(winners_df: pl.DataFrame) -> dict[str, int]:
    """Contabiliza flags presentes nos comprovantes finais gravados no SQLite."""
    counts: Counter[str] = Counter()
    if winners_df.height == 0:
        return {}
    for flags_json in winners_df.get_column("quality_flags").to_list():
        counts.update(json.loads(flags_json))
    return dict(counts.most_common())


def _merge_discard_samples(
    format_accs: dict[FormatName, _FormatAccumulator],
    sample_limit: int,
) -> dict[DiscardReason, list[dict[str, str]]]:
    """Intercala amostras de descarte entre formatos respeitando log_sample_limit."""
    merged: dict[DiscardReason, list[dict[str, str]]] = {}
    for reason in _ALL_DISCARD_REASONS:
        combined: list[dict[str, str]] = []
        max_len = max(len(format_accs[f].discard_samples[reason]) for f in _ALL_FORMATS)
        for idx in range(max_len):
            for fmt in _ALL_FORMATS:
                bucket = format_accs[fmt].discard_samples[reason]
                if idx < len(bucket) and len(combined) < sample_limit:
                    combined.append(bucket[idx])
        merged[reason] = combined
    return merged


def _build_anomaly_report(
    format_accs: dict[FormatName, _FormatAccumulator],
    winners_df: pl.DataFrame,
    dropped_df: pl.DataFrame,
    written_count: int,
    flag_samples: dict[str, list[dict[str, Any]]],
    sample_limit: int,
) -> dict[str, Any]:
    """Monta o dicionário consolidado do relatório docs/anomalias_log.json."""
    dedup_by_fmt, dup_summary = _summarize_duplicates(dropped_df, sample_limit)
    written_by_fmt = {fmt: 0 for fmt in _ALL_FORMATS}
    if winners_df.height > 0:
        for fmt, count in winners_df.group_by("_format").len().iter_rows():
            written_by_fmt[fmt] = int(count)

    total_discards = {
        r: sum(format_accs[f].discarded_by_reason[r] for f in _ALL_FORMATS)
        for r in _ALL_DISCARD_REASONS
    }
    total_flags: Counter[str] = Counter()
    by_format_report: dict[str, Any] = {}
    all_file_errors: list[dict[str, str]] = []

    for fmt in _ALL_FORMATS:
        acc = format_accs[fmt]
        total_flags.update(acc.flags_by_reason)
        fmt_flags = dict(acc.flags_by_reason.most_common())
        all_file_errors.extend(acc.file_errors)
        by_format_report[fmt] = {
            "files": acc.files,
            "read": acc.read,
            "valid": acc.valid,
            "written": written_by_fmt[fmt],
            "deduplicated": dedup_by_fmt[fmt],
            "discarded": sum(acc.discarded_by_reason.values()),
            "discarded_by_reason": dict(acc.discarded_by_reason),
            "flags_by_reason": fmt_flags,
            "file_errors": acc.file_errors,
        }

    return {
        "totals": {
            "read": sum(format_accs[f].read for f in _ALL_FORMATS),
            "valid": sum(format_accs[f].valid for f in _ALL_FORMATS),
            "written": written_count,
            "discarded": sum(total_discards.values()),
            "deduplicated": dropped_df.height,
        },
        "by_format": by_format_report,
        "discarded_by_reason": total_discards,
        "flags_by_reason": dict(total_flags.most_common()),
        "written_flags_by_reason": _count_written_flags(winners_df),
        "file_errors": all_file_errors,
        "duplicates": dup_summary,
        "samples": {
            "discarded": _merge_discard_samples(format_accs, sample_limit),
            "flagged_receipts": flag_samples,
        },
    }


def run_etl_pipeline(
    *,
    raw_dir: Path | str | None = None,
    db_path: Path | str | None = None,
    cost_centers_path: Path | str | None = None,
    anomalies_log_path: Path | str | None = None,
    requests_csv_path: Path | str | None = None,
    requests_slack_path: Path | str | None = None,
    requests_emails_dir: Path | str | None = None,
    train_answers_path: Path | str | None = None,
) -> dict[str, Any]:
    """Executa o pipeline completo de ETL, grava no SQLite unificado e gera log."""
    resolved_raw = _resolve_path(raw_dir, settings.raw_dir)
    resolved_db = _resolve_path(db_path, settings.db_path)
    resolved_cc = _resolve_path(cost_centers_path, settings.cost_centers_path)
    resolved_log = _resolve_path(anomalies_log_path, settings.anomalies_log_path)
    sample_limit = int(settings.log_sample_limit)

    if raw_dir is not None:
        resolved_csv = (
            Path(requests_csv_path)
            if requests_csv_path is not None
            else resolved_raw / "pedidos" / "pedidos.csv"
        )
        resolved_slack = (
            Path(requests_slack_path)
            if requests_slack_path is not None
            else resolved_raw / "pedidos" / "slack_export.json"
        )
        resolved_emails = (
            Path(requests_emails_dir)
            if requests_emails_dir is not None
            else resolved_raw / "pedidos" / "emails"
        )
        resolved_train = (
            Path(train_answers_path)
            if train_answers_path is not None
            else resolved_raw / "treino" / "respostas_treino.csv"
        )
    else:
        resolved_csv = _resolve_path(requests_csv_path, settings.requests_csv_path)
        resolved_slack = _resolve_path(
            requests_slack_path, settings.requests_slack_path
        )
        resolved_emails = _resolve_path(
            requests_emails_dir, settings.requests_emails_dir
        )
        resolved_train = _resolve_path(train_answers_path, settings.train_answers_path)

    catalog = load_cost_center_catalog(resolved_cc) if resolved_cc.exists() else None
    policy_catalog = _load_policy_catalog_safe(resolved_cc)
    files = _discover_receipt_files(resolved_raw, resolved_cc)

    format_accs: dict[FormatName, _FormatAccumulator] = {
        fmt: _FormatAccumulator() for fmt in _ALL_FORMATS
    }
    flag_samples: dict[str, list[dict[str, Any]]] = {}
    rows: list[dict[str, Any]] = []

    for file_path in files:
        parser = get_parser(file_path)
        res = parser.parse(file_path, catalog=catalog)
        _ingest_result(
            res,
            format_accs[res.format_name],
            rows,
            flag_samples,
            sample_limit,
        )

    df = pl.DataFrame(rows, schema=_RECEIPT_SCHEMA)
    winners_df, dropped_df = _deduplicate_frame(df)

    requests = _load_available_requests(
        policy_catalog,
        csv_path=resolved_csv,
        slack_path=resolved_slack,
        emails_dir=resolved_emails,
    )
    train_answers = load_train_answers(resolved_train)

    table_counts = write_unified_sqlite(
        db_file=resolved_db,
        winners_df=winners_df,
        policy_catalog=policy_catalog,
        requests=requests,
        train_answers=train_answers,
    )
    written_count = table_counts["comprovantes"]

    report = _build_anomaly_report(
        format_accs,
        winners_df,
        dropped_df,
        written_count,
        flag_samples,
        sample_limit,
    )
    report["tables"] = table_counts
    resolved_log.parent.mkdir(parents=True, exist_ok=True)
    resolved_log.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report
