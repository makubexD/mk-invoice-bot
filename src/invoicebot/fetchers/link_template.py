"""Turn a receipt's QR link into a template and into the links to try (D254).

A template is built by code, never from a format string in the link: the link
without its query, plus one entry per query parameter that is either the value
as read or one of the fixed formats of a receipt value.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from invoicebot.fetchers.base import FetchInvoice

#: The most links one receipt is tried with.
MAX_TRIES = 6
#: The most query parameters a template holds.
MAX_PARAMS = 20
MAX_NAME_CHARS = 80
MAX_VALUE_CHARS = 300

_LAST_CONTROL_CHAR = "\x1f"
_DELETE_CHAR = "\x7f"


class LinkFormat(StrEnum):
    """One way a receipt value is written in a link, in the order they are matched."""

    RUC_EMISOR = "ruc_emisor"
    TIPO = "tipo"
    SERIE = "serie"
    NUMERO = "numero"
    NUMERO_8 = "numero_8"
    FECHA_ISO = "fecha_iso"
    FECHA_DMY_SLASH = "fecha_dmy_slash"
    FECHA_DMY_DASH = "fecha_dmy_dash"
    TOTAL_2 = "total_2"
    TOTAL_SHORT = "total_short"
    TOTAL_2_COMMA = "total_2_comma"
    TOTAL_SHORT_COMMA = "total_short_comma"
    NUM_DOC_ADQ = "num_doc_adq"


def _numero(invoice: FetchInvoice) -> str | None:
    numero = invoice.numero
    return str(int(numero)) if numero.isascii() and numero.isdigit() else None


def _numero_8(invoice: FetchInvoice) -> str | None:
    plain = _numero(invoice)
    return None if plain is None or len(plain) > 8 else plain.zfill(8)


def _total_2(invoice: FetchInvoice) -> str:
    return f"{invoice.total:.2f}"


def _total_short(invoice: FetchInvoice) -> str:
    return _total_2(invoice).rstrip("0").rstrip(".")


_WRITERS: dict[LinkFormat, Callable[[FetchInvoice], str | None]] = {
    LinkFormat.RUC_EMISOR: lambda invoice: invoice.ruc_emisor,
    LinkFormat.TIPO: lambda invoice: invoice.tipo,
    LinkFormat.SERIE: lambda invoice: invoice.serie,
    LinkFormat.NUMERO: _numero,
    LinkFormat.NUMERO_8: _numero_8,
    LinkFormat.FECHA_ISO: lambda invoice: invoice.fecha.strftime("%Y-%m-%d"),
    LinkFormat.FECHA_DMY_SLASH: lambda invoice: invoice.fecha.strftime("%d/%m/%Y"),
    LinkFormat.FECHA_DMY_DASH: lambda invoice: invoice.fecha.strftime("%d-%m-%Y"),
    LinkFormat.TOTAL_2: _total_2,
    LinkFormat.TOTAL_SHORT: _total_short,
    LinkFormat.TOTAL_2_COMMA: lambda invoice: _total_2(invoice).replace(".", ","),
    LinkFormat.TOTAL_SHORT_COMMA: lambda invoice: _total_short(invoice).replace(".", ","),
    LinkFormat.NUM_DOC_ADQ: lambda invoice: invoice.num_doc_adq,
}

#: The receipt field each format writes: two formats of one field never share a link.
_FIELD: dict[LinkFormat, str] = {fmt: fmt.value for fmt in LinkFormat} | {
    LinkFormat.NUMERO: "numero",
    LinkFormat.NUMERO_8: "numero",
    LinkFormat.FECHA_ISO: "fecha",
    LinkFormat.FECHA_DMY_SLASH: "fecha",
    LinkFormat.FECHA_DMY_DASH: "fecha",
    LinkFormat.TOTAL_2: "total",
    LinkFormat.TOTAL_SHORT: "total",
    LinkFormat.TOTAL_2_COMMA: "total",
    LinkFormat.TOTAL_SHORT_COMMA: "total",
}
#: The fields whose other formats are tried, in the order they are tried.
_VARIED_FIELDS = ("total", "numero", "fecha")


def written(fmt: LinkFormat, invoice: FetchInvoice) -> str | None:
    """Return the receipt value in that format, ``None`` when the invoice lacks it."""
    return _WRITERS[fmt](invoice) or None


def _has_control_char(text: str) -> bool:
    return any(char <= _LAST_CONTROL_CHAR or char == _DELETE_CHAR for char in text)


class LinkParam(BaseModel):
    """One query parameter: its value as read, or the format of a receipt value."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=MAX_NAME_CHARS)
    literal: str | None = Field(default=None, max_length=MAX_VALUE_CHARS)
    fmt: LinkFormat | None = None

    @field_validator("name", "literal")
    @classmethod
    def _no_control_char(cls, value: str | None) -> str | None:
        # Postgres refuses U+0000 in jsonb, where a learned template is kept.
        if value is not None and _has_control_char(value):
            raise ValueError("control character")
        return value

    @model_validator(mode="after")
    def _literal_or_fmt(self) -> Self:
        if (self.literal is None) == (self.fmt is None):
            raise ValueError("exactly one of literal and fmt")
        return self


class LinkTemplate(BaseModel):
    """A link without its query, and how each query parameter is written."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base: str = Field(max_length=MAX_VALUE_CHARS)
    params: tuple[LinkParam, ...] = Field(max_length=MAX_PARAMS)

    @field_validator("base")
    @classmethod
    def _https_without_query(cls, value: str) -> str:
        if "?" in value or "#" in value or _has_control_char(value):
            raise ValueError("query, fragment or control character")
        try:
            parts = urlsplit(value)
        except ValueError as err:
            raise ValueError("not a URL") from err
        if parts.scheme != "https" or not parts.netloc:
            raise ValueError("not an https URL")
        return value


def recognise(url: str, invoice: FetchInvoice) -> LinkTemplate | None:
    """Return the template of ``url``, ``None`` for a link no template can hold.

    Each parameter takes the first format whose value for ``invoice`` equals its
    own and whose field no earlier parameter took; otherwise it stays as read.
    """
    try:
        parts = urlsplit(url)
        pairs = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=MAX_PARAMS)
    except ValueError:
        return None
    if parts.scheme != "https" or not pairs:
        return None
    taken: set[str] = set()
    try:
        params = tuple(_param(name, value, invoice, taken) for name, value in pairs)
        return LinkTemplate(base=urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")), params=params)
    except ValidationError:
        return None


def _param(name: str, value: str, invoice: FetchInvoice, taken: set[str]) -> LinkParam:
    """Return the parameter's entry and mark the field it took in ``taken``."""
    for fmt in LinkFormat:
        if _FIELD[fmt] not in taken and written(fmt, invoice) == value:
            taken.add(_FIELD[fmt])
            return LinkParam(name=name, fmt=fmt)
    return LinkParam(name=name, literal=value)


def is_learnable(template: LinkTemplate) -> bool:
    """Whether the query holds the receipt's serie and number, so the link names one receipt."""
    formats = {param.fmt for param in template.params}
    return LinkFormat.SERIE in formats and bool(formats & {LinkFormat.NUMERO, LinkFormat.NUMERO_8})


def filled(template: LinkTemplate, invoice: FetchInvoice) -> str | None:
    """Return the template's link for ``invoice``, ``None`` when a format has no value."""
    pairs: list[tuple[str, str]] = []
    for param in template.params:
        value = param.literal if param.fmt is None else written(param.fmt, invoice)
        if value is None:
            return None
        pairs.append((param.name, value))
    return template.base + "?" + urlencode(pairs)


@dataclass(frozen=True)
class Candidate:
    """One link to try, and the template to learn when it gets the files."""

    url: str
    template: LinkTemplate | None


def candidates(
    link: str | None, learned: LinkTemplate | None, invoice: FetchInvoice
) -> tuple[Candidate, ...]:
    """Return the links to try for ``invoice``, each once, at most ``MAX_TRIES``.

    In order: the learned template filled, the receipt's link as read, then that
    link with one value written another way (the total, the number, the date).
    A candidate from a link that is not learnable carries no template.
    """
    tries: list[tuple[str | None, LinkTemplate | None]] = []
    if learned is not None:
        tries.append((filled(learned, invoice), learned))
    if link is not None:
        tries.extend(_from_link(link, invoice))
    unique: dict[str, Candidate] = {}
    for url, template in tries:
        if url is not None:
            unique.setdefault(url, Candidate(url, template))
    return tuple(unique.values())[:MAX_TRIES]


def _from_link(link: str, invoice: FetchInvoice) -> list[tuple[str | None, LinkTemplate | None]]:
    """Return the receipt's link as read, then each variant of it, with the template to learn."""
    recognised = recognise(link, invoice)
    if recognised is None:
        return [(link, None)]
    learnable = is_learnable(recognised)
    return [
        (link, recognised if learnable else None),
        *((filled(variant, invoice), variant if learnable else None) for variant in _variants(recognised)),
    ]


def _variants(template: LinkTemplate) -> list[LinkTemplate]:
    """Return ``template`` with one varied field's first parameter in each other format."""
    variants: list[LinkTemplate] = []
    for field in _VARIED_FIELDS:
        index = next(
            (
                i
                for i, param in enumerate(template.params)
                if param.fmt is not None and _FIELD[param.fmt] == field
            ),
            None,
        )
        if index is None:
            continue
        current = template.params[index]
        for fmt in LinkFormat:
            if _FIELD[fmt] == field and fmt is not current.fmt:
                changed = LinkParam(name=current.name, fmt=fmt)
                params = (*template.params[:index], changed, *template.params[index + 1 :])
                variants.append(LinkTemplate(base=template.base, params=params))
    return variants


@dataclass(frozen=True)
class FollowedLink:
    """The receipt's own QR link got the files.

    Its host, how to build it again when that could be learned, and whether the bot wrote
    it: ``written`` says the link that got the files is exactly ``filled(template, invoice)``.
    It is False with no template, and for a link that worked as read but that the bot
    would write another way (D256).
    """

    host: str
    template: LinkTemplate | None
    written: bool
