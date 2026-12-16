"""Normalização determinística de texto alinhada à geração de `beneficiary_norm`."""

from __future__ import annotations

import re
import unicodedata

_WHITESPACE_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Termos jurídicos e setoriais genéricos ignorados no fallback por subconjunto de tokens
_GENERIC_SUPPLIER_TOKENS: frozenset[str] = frozenset(
    {
        "ltda",
        "me",
        "epp",
        "sa",
        "s",
        "a",
        "eireli",
        "de",
        "da",
        "do",
        "das",
        "dos",
        "e",
        "servicos",
        "comercio",
        "industria",
        "tecnologia",
        "engenharia",
        "logistica",
        "consultoria",
        "construcoes",
        "materiais",
        "suprimentos",
        "assessoria",
        "comunicacao",
        "manutencao",
        "telecom",
        "sistemas",
        "solucoes",
        "producoes",
        "eventos",
        "transportes",
        "treinamentos",
        "hospedagem",
        "grafica",
    }
)


def normalize_search_text(text: str | None) -> str | None:
    """Normaliza texto para busca case-insensitive e sem acentos (espelha ETL)."""
    if not text:
        return None
    decomposed = unicodedata.normalize("NFKD", text.strip())
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = _WHITESPACE_RE.sub(" ", without_accents).casefold()
    return cleaned or None


def normalize_email(email: str | None) -> str | None:
    """Padroniza e-mail de solicitante removendo espaços e aplicando casefold."""
    if not email:
        return None
    cleaned = email.strip().casefold()
    return cleaned or None


def normalize_requester_name(name: str | None) -> str | None:
    """Padroniza nome de solicitante para fallback determinístico de cadastro."""
    return normalize_search_text(name)


def extract_alnum_tokens(normalized_text: str) -> set[str]:
    """Extrai conjunto de tokens alfanuméricos de um texto já normalizado."""
    return set(_TOKEN_RE.findall(normalized_text))


def extract_distinctive_tokens(normalized_text: str) -> set[str]:
    """Extrai tokens discriminativos excluindo termos genéricos e societários."""
    return {
        token
        for token in _TOKEN_RE.findall(normalized_text)
        if token not in _GENERIC_SUPPLIER_TOKENS
    }
