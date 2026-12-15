"""The kernel's door to ``error_where`` for ERP modules, which may not import ``invoicebot.logging``."""

from invoicebot.logging import error_where

__all__ = ["error_where"]
