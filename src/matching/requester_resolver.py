"""Resolução cadastral de solicitantes contra a tabela `requesters`."""

from __future__ import annotations

from collections.abc import Iterable

from src.matching.normalizer import normalize_email, normalize_requester_name
from src.matching.schema import RequesterDirectoryRow, ResolvedRequester


class RequesterResolver:
    """Resolve identidade e área do solicitante por e-mail com fallback por nome."""

    def __init__(self, directory: Iterable[RequesterDirectoryRow]) -> None:
        """Indexa o diretório de solicitantes em memória para consultas O(1)."""
        self._by_email: dict[str, RequesterDirectoryRow] = {}
        self._by_name: dict[str, RequesterDirectoryRow] = {}
        for row in directory:
            email_key = normalize_email(row.email)
            if email_key:
                self._by_email[email_key] = row
            name_key = normalize_requester_name(row.name)
            if name_key and name_key not in self._by_name:
                self._by_name[name_key] = row

    def resolve(
        self,
        *,
        email: str | None,
        name: str | None,
    ) -> ResolvedRequester:
        """Resolve `requester_id`, `area` e `requester_verified` (email -> nome)."""
        email_key = normalize_email(email)
        if email_key and email_key in self._by_email:
            record = self._by_email[email_key]
            return ResolvedRequester(
                requester_id=record.email,
                name=record.name,
                email=record.email,
                slack_id=record.slack_id,
                area=record.area,
                requester_verified=True,
                resolution_method="email",
            )

        name_key = normalize_requester_name(name)
        if name_key and name_key in self._by_name:
            record = self._by_name[name_key]
            return ResolvedRequester(
                requester_id=record.email,
                name=record.name,
                email=record.email,
                slack_id=record.slack_id,
                area=record.area,
                requester_verified=True,
                resolution_method="name",
            )

        return ResolvedRequester(
            requester_id=email_key,
            name=name.strip() if name and name.strip() else None,
            email=email_key,
            slack_id=None,
            area=None,
            requester_verified=False,
            resolution_method="unresolved",
        )
