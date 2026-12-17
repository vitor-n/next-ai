"""Detecção de folha de pagamento e fuzzy matching lexical de fornecedores."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from rapidfuzz import fuzz, process

from src.matching.normalizer import (
    extract_alnum_tokens,
    extract_distinctive_tokens,
    normalize_search_text,
)
from src.matching.schema import MatchingConfig

_LEGAL_SUFFIX_RE = re.compile(
    r"(?:\s+(?:ltda\.?|me|epp|s\.?a\.?|eireli|s/s|s\.?s\.?))+$",
    re.IGNORECASE,
)


def _strip_legal_suffix(normalized_name: str) -> str:
    """Remove sufixos societários comuns no fim da razão social normalizada."""
    return _LEGAL_SUFFIX_RE.sub("", normalized_name).strip()


class SupplierMatcher:
    """Identifica pedidos de folha ou recupera `beneficiary_norm` por similaridade."""

    def __init__(
        self,
        vocabulary: Iterable[str],
        config: MatchingConfig | None = None,
    ) -> None:
        """Pré-indexa vocabulário distinto de `beneficiary_norm` e termos de folha."""
        self._config = config or MatchingConfig.from_settings()
        unique_vocab = sorted({item for item in vocabulary if item})
        self._vocab: list[str] = unique_vocab
        self._vocab_set: frozenset[str] = frozenset(unique_vocab)
        self._vocab_tokens: list[tuple[str, set[str]]] = [
            (entry, extract_alnum_tokens(entry)) for entry in unique_vocab
        ]
        self._by_stripped_root: dict[str, list[str]] = {}
        for entry in unique_vocab:
            root = _strip_legal_suffix(entry)
            if root:
                self._by_stripped_root.setdefault(root, []).append(entry)

        normalized_keywords = [
            kw
            for kw in (
                normalize_search_text(item) for item in self._config.payroll_keywords
            )
            if kw
        ]
        if normalized_keywords:
            pattern = "|".join(re.escape(kw) for kw in normalized_keywords)
            self._payroll_re: re.Pattern[str] | None = re.compile(rf"\b(?:{pattern})\b")
        else:
            self._payroll_re = None

        self._query_cache: dict[str, dict[str, float]] = {}

    @property
    def config(self) -> MatchingConfig:
        """Retorna a configuração ativa do matcher."""
        return self._config

    def is_payroll_request(
        self,
        *,
        body: str,
        beneficiary_names: Sequence[str],
    ) -> bool:
        """Detecta se a solicitação refere-se à folha de pagamento."""
        if self._payroll_re is None:
            return False

        normalized_body = normalize_search_text(body)
        if normalized_body and self._payroll_re.search(normalized_body):
            return True

        for raw_name in beneficiary_names:
            normalized_name = normalize_search_text(raw_name)
            if normalized_name and self._payroll_re.search(normalized_name):
                return True
        return False

    def _match_single_query(self, normalized_query: str) -> dict[str, float]:
        """Executa busca exata, fuzzy lexical (`rapidfuzz`) e fallback por tokens."""
        cached = self._query_cache.get(normalized_query)
        if cached is not None:
            return cached

        matched: dict[str, float] = {}
        if normalized_query in self._vocab_set:
            matched[normalized_query] = 100.0

        stripped_query = _strip_legal_suffix(normalized_query)
        if stripped_query and len(stripped_query) >= 4:
            for entry in self._by_stripped_root.get(stripped_query, ()):
                if entry != normalized_query:
                    matched[entry] = max(matched.get(entry, 0.0), 95.0)

        fuzzy_hits = process.extract(
            normalized_query,
            self._vocab,
            scorer=fuzz.ratio,
            score_cutoff=self._config.supplier_fuzzy_threshold,
            limit=20,
        )
        for candidate, score, _ in fuzzy_hits:
            rounded = round(float(score), 2)
            if rounded > matched.get(candidate, 0.0):
                matched[candidate] = rounded

        if not matched:
            query_tokens = extract_distinctive_tokens(normalized_query)
            if query_tokens:
                fallback_score = round(self._config.token_subset_fallback_score, 2)
                for entry, entry_tokens in self._vocab_tokens:
                    if query_tokens.issubset(entry_tokens):
                        matched[entry] = fallback_score

        self._query_cache[normalized_query] = matched
        return matched

    def match_beneficiaries(
        self,
        beneficiary_names: Sequence[str],
    ) -> dict[str, float]:
        """Retorna mapa `{beneficiary_norm: score}` acima do limiar configurado."""
        combined: dict[str, float] = {}
        for raw_name in beneficiary_names:
            normalized = normalize_search_text(raw_name)
            if not normalized:
                continue
            for entry, score in self._match_single_query(normalized).items():
                if score > combined.get(entry, 0.0):
                    combined[entry] = score
        return dict(sorted(combined.items(), key=lambda item: (-item[1], item[0])))
