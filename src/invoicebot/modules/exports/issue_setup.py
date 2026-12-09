"""What is still "falta" before a document kind can be issued from here (R-E40, E-D610).

Pure: the caller says which secret names the store holds and whether a real issuer exists. No
secret value is ever read, so none can reach a screen.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from invoicebot.modules.exports.settings import SERIES_FIELDS, ExportsSettings, IssuingKind

#: The names of the issuer's secrets in the encrypted store (E-D610).
SECRET_NAMES = ("sunat_certificate", "sunat_certificate_password", "sunat_sol_user", "sunat_sol_password")
#: The item that stands for the real issuer.
ISSUER = "issuer"


@dataclass(frozen=True)
class SetupItem:
    """One read-only row of /admin: ``name`` is a series field, a secret name or :data:`ISSUER`."""

    name: str
    put: bool


def put_names(secrets_held: Collection[str], real_issuer: bool) -> frozenset[str]:
    """Return the secret names and the issuer item that are "puesto": the items that are not a series."""
    held = frozenset(name for name in SECRET_NAMES if name in secrets_held)
    return held | {ISSUER} if real_issuer else held


def rows(
    settings: ExportsSettings, secrets_held: Collection[str], real_issuer: bool
) -> tuple[SetupItem, ...]:
    """Return every item with whether it is "puesto" (True) or "falta" (False)."""
    put = put_names(secrets_held, real_issuer)
    series = (SetupItem(field, bool(getattr(settings, field))) for field in SERIES_FIELDS.values())
    return (*series, *(SetupItem(name, name in put) for name in (*SECRET_NAMES, ISSUER)))


def missing(
    settings: ExportsSettings, secrets_held: Collection[str], real_issuer: bool
) -> dict[IssuingKind, tuple[str, ...]]:
    """Return, per kind, the names of what is "falta" for it: its series, the secrets, the issuer."""
    absent = tuple(item.name for item in rows(settings, secrets_held, real_issuer) if not item.put)
    return {
        kind: tuple(name for name in absent if name == field or name not in SERIES_FIELDS.values())
        for kind, field in SERIES_FIELDS.items()
    }
