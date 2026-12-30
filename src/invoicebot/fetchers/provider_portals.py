"""Public query pages of an invoice provider that many stores issue through (D267).

A store's own link read from a photo is a guess, so BR-F14 asks before a fetch follows it.
A provider's page is different: its address is a constant of this module, never read text,
and its form answers only when the document type, serie, number, date, total and the issuer's
RUC all match, so the fetch proves itself and needs no question.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from invoicebot.config.models import CalendarField, CalendarSpec, PickField, Portal, PortalDownloads
from invoicebot.fetchers.portal_draft import LEARNED_KEY_PREFIX

#: The Bizlinks page's exact host; the one host a fetch through it may talk to (D267).
BIZLINKS_HOST = "sfe.bizlinks.com.pe"
#: The Bizlinks anonymous query page (D267): one form for every store that issues through it.
BIZLINKS_URL = f"https://{BIZLINKS_HOST}/sfeperu/public/loginAnonimo.jsf"
#: The ``link_version`` of an entry remembered from a provider page: no taught link has it (D267).
PROVIDER_LINK_VERSION = 0
#: The note the entry carries, so a stored copy says where it came from.
_NOTES = "Bizlinks public query form (D267): provider page, no captcha, PDF and XML free."


def _bizlinks(key: str) -> Portal:
    """Return the Bizlinks entry under ``key``."""
    return Portal(
        key=key,
        adapter="generic_form",
        url=BIZLINKS_URL,
        status="active",
        fields={
            "#Documento": PickField(pick='#Documento_panel li:text-is("{tipo_label}")'),
            "#nuSerieNumero": "{serie}-{numero:0>8}",
            "#montoImporteTotal": "{total:.2f}",
            # The date input is read-only behind an old jQuery UI date picker, whose day cell names its
            # month (from zero) and year only in its onclick call: click the day's cell.
            "#fechaEmision_input": CalendarField(
                calendar=CalendarSpec(
                    cell=('#ui-datepicker-div td[onclick*="\',{mes0},{fecha:%Y},"] a:text-is("{fecha:%-d}")'),
                    prev="#ui-datepicker-div .ui-datepicker-prev",
                )
            ),
            "#nuTributarioEmisor": "{ruc_emisor}",
        },
        submit="#loginForm button[type=submit]:has-text('Consultar')",
        downloads=PortalDownloads(pdf="#btnDescargarPdfProveedor", xml="#btnDescargarXML"),
        not_found='#dlgMessageErrors:has-text("no corresponden")',
        tipo_labels={"01": "Factura", "03": "Boleta de Venta"},
        notes=_NOTES,
    )


def is_provider_page(url: str | None) -> bool:
    """Return whether ``url`` is a provider's query page: https, its exact host and its path (D267)."""
    if url is None or url != url.strip() or "\\" in url or any(c.isspace() for c in url):
        return False
    parts = urlsplit(url)
    return (
        parts.scheme == "https"
        and (parts.hostname or "").lower() == BIZLINKS_HOST
        and parts.netloc.lower() == BIZLINKS_HOST
        and parts.path == urlsplit(BIZLINKS_URL).path
    )


def provider_host(url: str | None) -> str | None:
    """Return the exact host of a provider's page, or ``None`` when ``url`` is no provider page (D267)."""
    return BIZLINKS_HOST if is_provider_page(url) else None


def provider_portal_for(url: str | None, ruc_emisor: str) -> Portal | None:
    """Return the provider entry for a receipt whose link is a provider page, else ``None`` (D267).

    The entry is keyed like a learned entry of ``ruc_emisor``, so its attempts, broken-portal
    streak and remembered state all belong to the issuer.
    """
    if not is_provider_page(url):
        return None
    return _bizlinks(f"{LEARNED_KEY_PREFIX}{ruc_emisor}")


def current_entry(portal: Portal, ruc_emisor: str) -> Portal:
    """Return ``portal`` as the code defines it when it is a remembered provider row, else as stored (D267).

    A row saved from a provider's page holds a copy of the code's entry at that time. Everything
    that compares or runs a learned entry goes through here, so a fix to the code reaches every
    remembered issuer, and a gap raised with the old copy is fixed by the code's new one.
    """
    return provider_portal_for(portal.url, ruc_emisor) or portal
