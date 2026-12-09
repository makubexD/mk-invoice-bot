"""The seam through which an ERP module checks untrusted text (R-12.8); the rule lives in ``text``."""

from invoicebot.text import has_unsafe_char, replace_unsafe_chars

__all__ = ["has_unsafe_char", "replace_unsafe_chars"]
