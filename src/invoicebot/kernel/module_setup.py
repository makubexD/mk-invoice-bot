"""The ERP config in use: ``erp.yaml`` with the admin's module choices on top (admin spec E-D520).

A choice is a row of ``k_settings``: ``switch/<module>`` (a boolean) turns a module on or off, and
``setup/<path>`` replaces the value at that dotted path of the file. Every reader of ``erp.yaml``
that decides what runs takes it through :func:`apply`, so they all agree.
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


def is_choice(key: str) -> bool:
    """Whether ``key`` is a row read here, not a module's own setting."""
    return key.startswith((SWITCH, SETUP))


def apply(erp: ErpConfig, rows: Iterable[StoredSetting]) -> ErpConfig:
    """Return ``erp`` with the choices among ``rows`` on top, the oldest change first.

    A setup value the config refuses is left out and the file's stays: a stored row never
    stops the ERP (R-K17).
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
        tried = _put(document, path, row.value)
        try:
            ErpConfig.model_validate(tried)
        except ValidationError:
            # The key only: the message can echo the value.
            logger.warning("ERP setting %s is stored but not in use", row.key)
            continue
        document = tried
        replaced.add(path[0])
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


def _put(node: Mapping[str, Any], path: Sequence[str], value: Any) -> dict[str, Any]:  # JSON
    """Return a copy of ``node`` with ``value`` at ``path``, making the sections on the way."""
    head, *rest = path
    if rest:
        old = node.get(head)
        value = _put(old if isinstance(old, Mapping) else {}, rest, value)
    return {**node, head: value}
