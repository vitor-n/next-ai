"""Filtragem escalonada, deduplicação de vias e pontuação determinística."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date

from src.extraction.models import ExtractedEntities
from src.matching.schema import (
    AmountFilterMode,
    CandidateReceipt,
    DateFilterMode,
    MatchingConfig,
    ReceiptRow,
    SearchSignals,
)
from src.matching.supplier_matcher import SupplierMatcher


@dataclass(frozen=True)
class _ScoredRow:
    """Estrutura intermediária para manter pontuações parciais antes da consolidação."""

    receipt: ReceiptRow
    beneficiary_score: float
    amount_score: float
    date_score: float


_BR_SHORT_DATE_RE = re.compile(r"\b(\d{2})/(\d{2})(?:/(\d{4}))?\b")
_MIL_AMOUNT_RE = re.compile(
    r"(?:r\$\s*)?(\d+(?:[.,]\d+)?)\s*mil\b",
    re.IGNORECASE,
)


def _reconcile_br_exact_date(exact_date: str | None, body: str) -> str | None:
    """Corrige inversão americana `MM/DD` quando o texto PT-BR traz `DD/MM`."""
    if not exact_date:
        return exact_date
    for d_str, m_str, y_str in _BR_SHORT_DATE_RE.findall(body):
        dd, mm = int(d_str), int(m_str)
        yy = int(y_str) if y_str else 2026
        if 1 <= dd <= 12 and 1 <= mm <= 12 and dd != mm:
            us_iso = f"{yy:04d}-{dd:02d}-{mm:02d}"
            br_iso = f"{yy:04d}-{mm:02d}-{dd:02d}"
            if exact_date == us_iso:
                return br_iso
    return exact_date


def _reconcile_mil_amount_cents(
    amount_cents: int | None,
    body: str,
) -> int | None:
    """Corrige erro de escala 1000x em valores aproximados no formato `'0,1 mil'`."""
    if amount_cents is None or amount_cents <= 0:
        return amount_cents
    for raw_num in _MIL_AMOUNT_RE.findall(body):
        try:
            numeric = float(raw_num.replace(",", "."))
        except ValueError:
            continue
        expected_cents = round(numeric * 100_000)
        if expected_cents > 0 and abs(expected_cents - amount_cents * 1000) <= 1:
            return expected_cents
    return amount_cents


def _parse_iso_date(raw: str | None) -> date | None:
    """Converte string ISO YYYY-MM-DD em `date`, retornando None se inválida."""
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _has_via_conflict(group: list[_ScoredRow], max_version: int) -> bool:
    """Detecta divergência factual entre vias ou duplicidade na maior via."""
    if len(group) <= 1:
        return False

    signatures = {
        (
            item.receipt.amount_cents,
            item.receipt.payment_date,
            item.receipt.beneficiary_norm,
            item.receipt.cost_center,
        )
        for item in group
    }
    if len(signatures) > 1:
        return True

    top_version_files = {
        item.receipt.source_file
        for item in group
        if item.receipt.version == max_version
    }
    return len(top_version_files) > 1


class CandidateScorer:
    """Recupera, filtra, deduplica vias e ranqueia comprovantes candidatos."""

    def __init__(
        self,
        receipts: Iterable[ReceiptRow],
        cost_center_areas: Mapping[str, str],
        supplier_matcher: SupplierMatcher,
        config: MatchingConfig | None = None,
    ) -> None:
        """Indexa comprovantes em memória por `beneficiary_norm` e centro de folha."""
        self._config = config or supplier_matcher.config
        self._supplier_matcher = supplier_matcher
        self._cost_center_areas: dict[str, str] = dict(cost_center_areas)

        self._by_beneficiary: dict[str, list[ReceiptRow]] = defaultdict(list)
        self._payroll_receipts: list[ReceiptRow] = []

        for receipt in receipts:
            if receipt.beneficiary_norm:
                self._by_beneficiary[receipt.beneficiary_norm].append(receipt)
            if receipt.cost_center == self._config.payroll_cost_center:
                self._payroll_receipts.append(receipt)

    def _compute_composite_score(
        self,
        *,
        beneficiary_score: float,
        amount_score: float,
        date_score: float,
        amount_active: bool,
        date_active: bool,
    ) -> float:
        """Calcula pontuação composta normalizada pelos pesos dos critérios ativos."""
        total_weight = self._config.score_weight_beneficiary
        weighted_sum = beneficiary_score * self._config.score_weight_beneficiary

        if amount_active:
            total_weight += self._config.score_weight_amount
            weighted_sum += amount_score * self._config.score_weight_amount
        if date_active:
            total_weight += self._config.score_weight_date
            weighted_sum += date_score * self._config.score_weight_date

        if total_weight <= 0.0:
            return 0.0
        return round(min(100.0, max(0.0, weighted_sum / total_weight)), 2)

    def _filter_by_amount(
        self,
        pool: list[tuple[ReceiptRow, float]],
        *,
        amount_cents: int | None,
        is_approximate: bool,
    ) -> tuple[list[tuple[ReceiptRow, float, float]], AmountFilterMode]:
        """Aplica filtro exato ou banda de tolerância relativa sobre `amount_cents`."""
        if amount_cents is None:
            return [(rec, b_score, 0.0) for rec, b_score in pool], "none"

        if not is_approximate:
            matched = [
                (rec, b_score, 100.0)
                for rec, b_score in pool
                if rec.amount_cents == amount_cents
            ]
            return matched, "exact"

        tolerance = self._config.approx_amount_tolerance_pct
        matched_approx: list[tuple[ReceiptRow, float, float]] = []
        for rec, b_score in pool:
            if rec.amount_cents is None or rec.amount_cents <= 0:
                continue
            denom = max(rec.amount_cents, amount_cents)
            rel_diff = abs(rec.amount_cents - amount_cents) / denom
            if rel_diff <= tolerance:
                if tolerance > 0.0:
                    score = round(max(0.0, 100.0 * (1.0 - rel_diff / tolerance)), 2)
                else:
                    score = 100.0
                matched_approx.append((rec, b_score, score))
        return matched_approx, "approximate"

    def _filter_by_date(
        self,
        pool: list[tuple[ReceiptRow, float, float]],
        *,
        exact_date: str | None,
        date_range_start: str | None,
        date_range_end: str | None,
        has_amount: bool,
        max_beneficiary_score: float,
    ) -> tuple[list[_ScoredRow], DateFilterMode]:
        """Aplica filtro exato com relaxamento controlado ou intervalo fechado."""
        if exact_date is not None:
            exact_hits = [
                _ScoredRow(
                    receipt=rec,
                    beneficiary_score=b_score,
                    amount_score=a_score,
                    date_score=100.0,
                )
                for rec, b_score, a_score in pool
                if rec.payment_date == exact_date
            ]
            if exact_hits:
                return exact_hits, "exact"

            can_relax = (
                has_amount
                and self._config.date_relaxation_days > 0
                and max_beneficiary_score
                >= self._config.date_relaxation_min_beneficiary_score
            )
            target_date = _parse_iso_date(exact_date)
            if not can_relax or target_date is None:
                return [], "exact"

            relax_days = self._config.date_relaxation_days
            relaxed_hits: list[_ScoredRow] = []
            for rec, b_score, a_score in pool:
                rec_date = _parse_iso_date(rec.payment_date)
                if rec_date is None:
                    continue
                day_diff = abs((rec_date - target_date).days)
                if day_diff <= relax_days:
                    d_score = round(100.0 * (1.0 - day_diff / (relax_days + 1)), 2)
                    relaxed_hits.append(
                        _ScoredRow(
                            receipt=rec,
                            beneficiary_score=b_score,
                            amount_score=a_score,
                            date_score=d_score,
                        )
                    )
            return relaxed_hits, "relaxed"

        if date_range_start is not None or date_range_end is not None:
            range_hits: list[_ScoredRow] = []
            for rec, b_score, a_score in pool:
                if rec.payment_date is None:
                    continue
                if date_range_start is not None and rec.payment_date < date_range_start:
                    continue
                if date_range_end is not None and rec.payment_date > date_range_end:
                    continue
                range_hits.append(
                    _ScoredRow(
                        receipt=rec,
                        beneficiary_score=b_score,
                        amount_score=a_score,
                        date_score=100.0,
                    )
                )
            return range_hits, "range"

        return [
            _ScoredRow(
                receipt=rec,
                beneficiary_score=b_score,
                amount_score=a_score,
                date_score=0.0,
            )
            for rec, b_score, a_score in pool
        ], "none"

    def _consolidate_vias(
        self,
        scored_rows: list[_ScoredRow],
        *,
        amount_active: bool,
        date_active: bool,
    ) -> list[CandidateReceipt]:
        """Deduplica logicamente por `protocol` (MAX version) e anexa metadados."""
        grouped: dict[str, list[_ScoredRow]] = defaultdict(list)
        for item in scored_rows:
            group_key = item.receipt.protocol or f"__no_protocol_{item.receipt.id}"
            grouped[group_key].append(item)

        candidates: list[CandidateReceipt] = []
        for group in grouped.values():
            selected = max(
                group,
                key=lambda item: (
                    item.receipt.version,
                    item.beneficiary_score,
                    item.amount_score,
                    item.date_score,
                    item.receipt.id,
                ),
            )
            max_version = selected.receipt.version
            total_vias = max(len(group), max_version)
            via_conflict = _has_via_conflict(group, max_version)
            cc_code = selected.receipt.cost_center
            cc_area = self._cost_center_areas.get(cc_code) if cc_code else None
            composite = self._compute_composite_score(
                beneficiary_score=selected.beneficiary_score,
                amount_score=selected.amount_score,
                date_score=selected.date_score,
                amount_active=amount_active,
                date_active=date_active,
            )
            candidates.append(
                CandidateReceipt(
                    receipt_id=selected.receipt.id,
                    protocol=selected.receipt.protocol,
                    payment_date=selected.receipt.payment_date,
                    amount_cents=selected.receipt.amount_cents,
                    cnpj=selected.receipt.cnpj,
                    beneficiary_name=selected.receipt.beneficiary_name,
                    beneficiary_norm=selected.receipt.beneficiary_norm,
                    cost_center=cc_code,
                    cost_center_area=cc_area,
                    version=max_version,
                    total_vias=total_vias,
                    has_via_conflict=via_conflict,
                    masked_account=selected.receipt.masked_account,
                    source_file=selected.receipt.source_file,
                    quality_flags=list(selected.receipt.quality_flags),
                    beneficiary_score=selected.beneficiary_score,
                    amount_score=selected.amount_score,
                    date_score=selected.date_score,
                    composite_score=composite,
                )
            )

        candidates.sort(
            key=lambda cand: (
                -cand.composite_score,
                -cand.version,
                cand.payment_date or "",
                cand.receipt_id,
            )
        )
        return candidates

    def score_request(
        self,
        *,
        extracted: ExtractedEntities,
        body: str,
    ) -> tuple[SearchSignals, list[CandidateReceipt], int]:
        """Executa o fluxo completo de recuperação, filtragem, consolidação e score."""
        is_payroll = self._supplier_matcher.is_payroll_request(
            body=body,
            beneficiary_names=extracted.beneficiary_names,
        )
        has_entity = is_payroll or bool(extracted.beneficiary_names)
        has_discriminator = (
            extracted.amount_cents is not None
            or extracted.exact_date is not None
            or extracted.date_range_start is not None
            or extracted.date_range_end is not None
        )
        has_minimum_criteria = (
            not extracted.is_out_of_scope and has_entity and has_discriminator
        )

        if extracted.is_out_of_scope or not has_entity:
            signals = SearchSignals(
                is_payroll_request=is_payroll,
                has_minimum_criteria=False,
                is_out_of_scope=extracted.is_out_of_scope,
            )
            return signals, [], 0

        matched_scores: dict[str, float] = {}
        initial_pool: list[tuple[ReceiptRow, float]] = []

        if is_payroll:
            initial_pool = [(rec, 100.0) for rec in self._payroll_receipts]
            max_benef_score = 100.0
        else:
            matched_scores = self._supplier_matcher.match_beneficiaries(
                extracted.beneficiary_names
            )
            seen_ids: set[int] = set()
            for norm, score in matched_scores.items():
                for rec in self._by_beneficiary.get(norm, ()):
                    if rec.id not in seen_ids:
                        seen_ids.add(rec.id)
                        initial_pool.append((rec, score))
            max_benef_score = max(matched_scores.values(), default=0.0)

        reconciled_date = _reconcile_br_exact_date(extracted.exact_date, body)
        reconciled_amount = _reconcile_mil_amount_cents(extracted.amount_cents, body)

        amount_pool, amount_mode = self._filter_by_amount(
            initial_pool,
            amount_cents=reconciled_amount,
            is_approximate=extracted.is_amount_approximate,
        )
        date_pool, date_mode = self._filter_by_date(
            amount_pool,
            exact_date=reconciled_date,
            date_range_start=extracted.date_range_start,
            date_range_end=extracted.date_range_end,
            has_amount=reconciled_amount is not None,
            max_beneficiary_score=max_benef_score,
        )

        consolidated = self._consolidate_vias(
            date_pool,
            amount_active=amount_mode != "none",
            date_active=date_mode != "none",
        )
        total_count = len(consolidated)
        persisted = consolidated[: self._config.max_candidates_persisted]

        signals = SearchSignals(
            is_payroll_request=is_payroll,
            has_minimum_criteria=has_minimum_criteria,
            is_out_of_scope=extracted.is_out_of_scope,
            matched_beneficiary_norms=list(matched_scores.keys()),
            beneficiary_match_scores=matched_scores,
            amount_filter_mode=amount_mode,
            date_filter_mode=date_mode,
        )
        return signals, persisted, total_count
