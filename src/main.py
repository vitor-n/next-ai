"""Ponto de entrada CLI para execução do pipeline de ETL de comprovantes."""

import argparse
from collections.abc import Sequence

from src.config import settings
from src.etl.pipeline import run_etl_pipeline


def _build_arg_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos de linha de comando do pipeline."""
    parser = argparse.ArgumentParser(
        prog="python -m src.main",
        description="Executa o pipeline ETL de comprovantes (TXT, XML e Excel).",
    )
    parser.add_argument(
        "--raw-dir", default=None, help="Diretório raiz de dados brutos"
    )
    parser.add_argument("--db-path", default=None, help="Caminho do banco SQLite")
    parser.add_argument(
        "--cost-centers-path",
        default=None,
        help="Caminho da planilha centros_de_custo.xlsx",
    )
    parser.add_argument(
        "--anomalies-log-path",
        default=None,
        help="Caminho de saída do JSON de anomalias",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Executa o pipeline ETL e imprime o resumo de reconciliação no terminal."""
    args = _build_arg_parser().parse_args(argv)
    report = run_etl_pipeline(
        raw_dir=args.raw_dir,
        db_path=args.db_path,
        cost_centers_path=args.cost_centers_path,
        anomalies_log_path=args.anomalies_log_path,
    )
    totals = report["totals"]
    db_target = args.db_path or settings.db_path
    log_target = args.anomalies_log_path or settings.anomalies_log_path
    tables = report.get("tables", {})
    print(
        "ETL concluído | "
        f"read={totals['read']} | "
        f"valid={totals['valid']} | "
        f"written={totals['written']} | "
        f"discarded={totals['discarded']} | "
        f"deduplicated={totals['deduplicated']}"
    )
    if tables:
        summary = " | ".join(f"{name}={count}" for name, count in tables.items())
        print(f"Tabelas SQLite: {summary}")
    print(f"SQLite: {db_target} | Log de anomalias: {log_target}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
