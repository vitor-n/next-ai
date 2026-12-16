"""Fase 4: busca e cruzamento determinístico entre pedidos e comprovantes."""

from src.matching.candidate_scorer import CandidateScorer
from src.matching.normalizer import (
    normalize_email,
    normalize_requester_name,
    normalize_search_text,
)
from src.matching.requester_resolver import RequesterResolver
from src.matching.schema import (
    CandidateReceipt,
    MatchingBatchSummary,
    MatchingConfig,
    ReceiptRow,
    RequesterDirectoryRow,
    RequestMatchResult,
    ResolvedRequester,
    SearchSignals,
)
from src.matching.supplier_matcher import SupplierMatcher

__all__ = [
    "CandidateReceipt",
    "CandidateScorer",
    "MatchingBatchSummary",
    "MatchingConfig",
    "ReceiptRow",
    "RequestMatchResult",
    "RequesterDirectoryRow",
    "RequesterResolver",
    "ResolvedRequester",
    "SearchSignals",
    "SupplierMatcher",
    "normalize_email",
    "normalize_requester_name",
    "normalize_search_text",
]
