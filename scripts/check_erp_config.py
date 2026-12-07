#!/usr/bin/env python3
"""Validate the ERP module config file (R-K17).

Usage: ``check_erp_config.py [path]``. Prints ``ok`` and exits 0, or prints the
validation message and exits 1. The section of an enabled catalog or bank and a present
``modules.expenses`` are checked too, on one line that names the section.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

import yaml
from pydantic import ValidationError

from invoicebot.kernel.config import ErpConfig, read_erp_config
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.catalog.normalize import load_dictionary
from invoicebot.modules.catalog.settings import CatalogSettings
from invoicebot.modules.expenses.settings import ExpenseSettings

DEFAULT_CONFIG_PATH = "config/erp.example.yaml"


def _check_catalog(erp: ErpConfig) -> None:
    """Load what the catalog reads at startup.

    Raises:
        ValueError: a bad ``modules.catalog`` section or dictionary content.
        yaml.YAMLError: the dictionary is not YAML.
        OSError: the dictionary cannot be read.
    """
    settings = CatalogSettings.from_erp(erp)
    if settings.dictionary is not None:
        load_dictionary(settings.dictionary)


#: Per module, what loads the part of ``erp.yaml`` it reads at startup.
_SECTION_CHECKS: Mapping[str, Callable[[ErpConfig], object]] = {
    "catalog": _check_catalog,
    "bank": BankSettings.from_erp,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the ERP module configuration.")
    parser.add_argument(
        "path",
        nargs="?",
        default=DEFAULT_CONFIG_PATH,
        help=f"config file to validate (default: {DEFAULT_CONFIG_PATH})",
    )
    args = parser.parse_args(argv)
    try:
        erp = read_erp_config(Path(args.path))
    except (ValidationError, yaml.YAMLError, OSError) as exc:
        print(exc)
        return 1
    for name, check in _SECTION_CHECKS.items():
        if name not in erp.enabled:
            continue
        try:
            check(erp)
        except (ValueError, yaml.YAMLError, OSError) as exc:
            print(f"modules.{name}:", " ".join(str(exc).split()))
            return 1
    if "expenses" in erp.modules:
        try:
            ExpenseSettings.from_erp(erp)
        except ValueError as exc:
            print("modules.expenses:", " ".join(str(exc).split()))
            return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
