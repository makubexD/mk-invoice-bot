"""ERP areas; each is a package with one public `api.py` (R-K2)."""

from collections.abc import Mapping

from invoicebot.kernel.wiring import ModuleFactory

#: Every module the bot can enable, by name; ``erp.yaml`` picks from these (R-K17).
AVAILABLE: Mapping[str, ModuleFactory] = {}
