"""Carregamento versionado de prompts XML via `importlib.resources`."""

from __future__ import annotations

import re
from importlib import resources

_VERSION_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")


def load_extraction_prompt(version: str = "v1") -> str:
    """Carrega o template XML de extração correspondente à versão informada."""
    normalized_version = version.strip()
    if not normalized_version or not _VERSION_PATTERN.fullmatch(normalized_version):
        raise ValueError(f"Versão de prompt inválida: {version!r}")

    filename = f"extract_entities_{normalized_version}.xml"
    package_name = __package__ or "src.extraction.prompts"
    prompt_resource = resources.files(package_name).joinpath(filename)
    if not prompt_resource.is_file():
        raise FileNotFoundError(
            f"Prompt de extração não encontrado para versão "
            f"{normalized_version!r}: {filename}"
        )

    return prompt_resource.read_text(encoding="utf-8").strip()
