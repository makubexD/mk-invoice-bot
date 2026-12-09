"""The ERP config in use: ``erp.yaml`` with the admin's module choices on top (admin spec E-D520).

A choice is a row of ``k_settings``: ``switch/<module>`` (a boolean) turns a module on or off, and
``setup/<path>`` replaces the value at that dotted path of the file;
``setup/modules.bank.accounts.<code>`` adds the account with that code, or replaces it. Every reader of
``erp.yaml`` that decides what runs takes it through :func:`apply`, so they all agree.

The one other row kept here is ``sunat/lookups``, the owner's switch of the real SUNAT lookups: it is over
``config.yaml``, not ``erp.yaml``, and is read through :func:`sunat_lookups` (R-A37).
"""

import logging
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from invoicebot.kernel.config import ErpConfig, load_usable_erp_config
from invoicebot.kernel.setting_store import StoredSetting

logger = logging.getLogger(__name__)

SWITCH = "switch/"
SETUP = "setup/"
#: The owner's switch of the real SUNAT lookups, a boolean (R-A37). It is over ``config.yaml``,
#: not ``erp.yaml``, so :func:`apply` does not read it.
SUNAT_LOOKUPS = "sunat/lookups"
#: The one list of the file whose items a choice names, by their ``code``.
_ACCOUNTS = ["modules", "bank", "accounts"]


def is_choice(key: str) -> bool:
    """Whether ``key`` is a row read here, not a module's own setting."""
    return key.startswith((SWITCH, SETUP))


def sunat_lookups(rows: Iterable[StoredSetting]) -> bool | None:
    """The owner's choice for the SUNAT lookups, None when ``config.yaml`` decides (R-A37)."""
    return next((row.value for row in rows if row.key == SUNAT_LOOKUPS and isinstance(row.value, bool)), None)


def apply(erp: ErpConfig, rows: Iterable[StoredSetting]) -> ErpConfig:
    """Return ``erp`` with the choices among ``rows`` on top, the oldest change first.

    A setup value the config refuses is left out and the file's stays: a stored row never
    stops the ERP (R-K17). Inside ``modules.*`` only the module's own model can refuse, and it
    then stays off.
    """
    choices = sorted((row for row in rows if is_choice(row.key)), key=lambda r: (r.changed_at, r.key))
    if not choices:
        return erp
    document = erp.model_dump()
    replaced: set[str] = set()
    for row in choices:
        if row.key.startswith(SWITCH):
            document["enabled"] = _switched(document["enabled"], row.key.removeprefix(SWITCH), row.value)
            continue
        path = row.key.removeprefix(SETUP).split(".")
        if path[:-1] == _ACCOUNTS:
            tried = _put(document, _ACCOUNTS, _with_item(document, path[-1], row.value))
        else:
            tried = _put(document, path, row.value)
        try:
            ErpConfig.model_validate(tried)
        except ValidationError:
            # The key only: the message can echo the value.
            logger.warning("ERP setting %s is stored but not in use", row.key)
            continue
        document = tried
        replaced.add(".".join(path[:2]) if path[0] == "modules" else path[0])
    effective = ErpConfig.model_validate(document)
    # A top-level key the file got wrong is answered by the value chosen for it.
    left_out = tuple(key for key in erp.rejected if key not in replaced)
    effective._rejected = left_out  # noqa: SLF001 -- the model's own attribute, kept across validation
    return effective


def effective_erp_config(config_dir: Path, rows: Iterable[StoredSetting]) -> ErpConfig:
    """Return the ERP config in use: the file in ``config_dir`` with ``rows`` applied.

    Raises:
        ValueError, yaml.YAMLError, OSError: the file cannot be used.
    """
    return apply(load_usable_erp_config(config_dir), rows)


def _switched(enabled: Sequence[str], module: str, on: object) -> tuple[str, ...]:
    if on is True and module not in enabled:
        return (*enabled, module)
    if on is False:
        return tuple(name for name in enabled if name != module)
    return tuple(enabled)


def _with_item(document: Mapping[str, Any], code: str, item: Any) -> list[Any]:  # JSON
    """Return the accounts with ``item`` in place of the one with ``code``, or after the last."""
    node: Any = document
    for part in _ACCOUNTS:
        node = node.get(part) if isinstance(node, Mapping) else None
    items = list(node) if isinstance(node, list | tuple) else []
    for number, old in enumerate(items):
        if isinstance(old, Mapping) and old.get("code") == code:
            items[number] = item
            return items
    return [*items, item]


def _put(node: Mapping[str, Any], path: Sequence[str], value: Any) -> dict[str, Any]:  # JSON
    """Return a copy of ``node`` with ``value`` at ``path``, making the sections on the way."""
    head, *rest = path
    if rest:
        old = node.get(head)
        value = _put(old if isinstance(old, Mapping) else {}, rest, value)
    return {**node, head: value}
