"""Unit tests for the taught host's site rule (D193, D221)."""

from __future__ import annotations

import pytest

from invoicebot.net.site import is_approved_host


@pytest.mark.parametrize(
    ("host", "approved", "expected"),
    [
        ("comprobantes.facturactiva.com", "comprobantes.facturactiva.com", True),
        ("api.terceros.facturactiva.com", "comprobantes.facturactiva.com", True),
        ("facturactiva.com", "comprobantes.facturactiva.com", True),
        ("evil-facturactiva.com", "comprobantes.facturactiva.com", False),
        ("facturactiva.com.evil.pe", "comprobantes.facturactiva.com", False),
        ("otra.com.pe", "tienda.com.pe", False),
        ("pagos.tienda.com.pe", "tienda.com.pe", True),
        ("other.azurewebsites.net", "portal.azurewebsites.net", False),
        ("api.portal.azurewebsites.net", "portal.azurewebsites.net", True),
        ("anything.com.pe", "com.pe", False),
        ("com.pe", "com.pe", True),
        ("10.0.0.2", "10.0.0.1", False),
        ("10.0.0.1", "10.0.0.1", True),
        ("someone.github.io", "me.github.io", False),
        ("", "", False),
        ("a.example.com.", "example.com", False),
        ("x.example.com", "example.com.", True),
        ("::2", "::1", False),
        ("::1", "::1", True),
        ("5.0.0.1", "10.0.0.1", False),
        ("x.example.test", "www.example.test", True),
    ],
)
def test_is_approved_host_allows_only_the_taught_hosts_site(host: str, approved: str, expected: bool) -> None:
    """D193, D221: a host passes only inside the taught host's registrable domain."""
    assert is_approved_host(host, approved) is expected
