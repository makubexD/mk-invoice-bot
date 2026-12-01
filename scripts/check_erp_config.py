#!/usr/bin/env python3
"""Validate the ERP module config file (R-K17).

Usage: ``check_erp_config.py [path]``. Prints ``ok`` and exits 0, or prints the
validation message and exits 1.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml
from pydantic import ValidationError

from invoicebot.kernel.config import read_erp_config

DEFAULT_CONFIG_PATH = "config/erp.example.yaml"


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
        read_erp_config(Path(args.path))
    except (ValidationError, yaml.YAMLError, OSError) as exc:
        print(exc)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
