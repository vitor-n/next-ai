"""Carregamento centralizado de configurações via Dynaconf."""

from pathlib import Path

from dynaconf import Dynaconf

PROJECT_ROOT = Path(__file__).resolve().parent.parent

settings = Dynaconf(
    envvar_prefix=False,
    root_path=str(PROJECT_ROOT),
    settings_files=["settings.toml", ".secrets.toml"],
    load_dotenv=True,
)
