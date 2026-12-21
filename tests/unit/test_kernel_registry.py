"""Tests for the ERP module registry."""

from dataclasses import replace

import pytest

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import (
    AREA_TITLES,
    AREAS,
    COVER_AREAS,
    GUEST_AREAS,
    INVITE_AREAS,
    NOTICE_AREAS,
    FileSteps,
    GuestAccess,
    MenuEntry,
    Module,
    ModuleContext,
    Registry,
)
from invoicebot.kernel.texts import Catalog


async def _handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    return None


def _module(
    name: str = "admin",
    *,
    area: str = "admin",
    prefix: str = "ad_",
    commands: tuple[str, ...] = (),
) -> Module:
    return Module(
        name=name,
        area=area,
        title=name.title(),
        commands=tuple(MenuEntry(c, f"desc {c}") for c in commands),
        button_prefix=prefix,
        handle=_handle,
        catalog=Catalog(prefix=name.upper() + "-", entries={}),
    )


def test_duplicate_module_name_is_rejected() -> None:
    """R-K2, E-D008: two modules with the same name fail, naming it."""
    with pytest.raises(ValueError, match="admin"):
        Registry.build([_module(), _module(prefix="ax_")], frozenset())


def test_unknown_area_is_rejected() -> None:
    """R-K11: an area outside the four known ones fails, naming it."""
    with pytest.raises(ValueError, match="finanzas"):
        Registry.build([_module(area="finanzas")], frozenset())


@pytest.mark.parametrize("prefix", ["", "/x_", "1x_", "p", "t1", "x_", "k_"])
def test_bad_button_prefix_is_rejected(prefix: str) -> None:
    """E-D008: a prefix must match [a-z]{2,10}_ and k_ is reserved; the error names it."""
    with pytest.raises(ValueError, match=f"'{prefix}'"):
        Registry.build([_module(prefix=prefix)], frozenset())


def test_overlapping_prefixes_are_rejected() -> None:
    """E-D008: no button prefix may start another."""
    with pytest.raises(ValueError, match="ad_x_"):
        Registry.build([_module(), _module("ventas", area="ventas", prefix="ad_x_")], frozenset())


def test_duplicate_command_is_rejected() -> None:
    """E-D008: a command name belongs to one module."""
    with pytest.raises(ValueError, match="'admin'"):
        Registry.build(
            [
                _module(commands=("admin",)),
                _module("ventas", area="ventas", prefix="ve_", commands=("admin",)),
            ],
            frozenset(),
        )


def test_command_clashing_with_bot_command_is_rejected() -> None:
    """E-D008: a module command may not reuse a capture command."""
    with pytest.raises(ValueError, match="pendientes"):
        Registry.build([_module(commands=("pendientes",))], frozenset({"pendientes"}))


def test_lookups_on_a_valid_registry() -> None:
    """E-D008: commands match the first word without case, slash or bot suffix; buttons by prefix."""
    admin = _module(commands=("admin",))
    registry = Registry.build([admin], frozenset({"pendientes"}))
    assert registry.by_command("/Admin@EjemploBot extra") is admin
    assert registry.by_command("hola") is None
    assert registry.by_command("") is None
    assert registry.by_button("ad_people") is admin
    assert registry.by_button("12:confirm") is None
    assert registry.by_button("p12") is None
    assert registry.by_name("admin") is admin
    assert registry.modules == (admin,)


def test_catalogs_start_with_the_kernel_catalog() -> None:
    """R-K5: the registry offers the kernel catalog plus each module's."""
    admin = _module()
    catalogs = Registry.build([admin], frozenset()).catalogs()
    assert catalogs[0].prefix == "K-"
    assert catalogs[1] is admin.catalog


def test_attach_step_outside_the_file_steps_is_rejected() -> None:
    """R-G26: the attach step must be one of the module's file steps."""
    module = replace(_module(), files=FileSteps(frozenset({"foto"}), lambda _focus: None, "otro"))

    with pytest.raises(ValueError, match="attach step"):
        Registry.build([module], frozenset())


def test_contenedor_is_given_like_receipts_but_never_covered() -> None:
    """R-E5: given at invite and in "Permisos", never passed by a cover, with no notices or summary."""
    assert "contenedor" in INVITE_AREAS
    assert AREA_TITLES["contenedor"] == "Contenedor"
    assert "contenedor" not in COVER_AREAS
    assert "contenedor" not in NOTICE_AREAS


def test_colaborador_is_a_guest_area_never_covered_or_invited() -> None:
    """R-PD1: colaborador is a guest area, never passed by a cover nor offered in an invite."""
    assert "colaborador" in AREAS
    assert "colaborador" in GUEST_AREAS
    assert AREA_TITLES["colaborador"] == "Colaborador"
    assert "colaborador" not in COVER_AREAS
    assert "colaborador" not in INVITE_AREAS


@pytest.mark.parametrize(
    ("area", "buttons", "texts"),
    [
        ("ventas", ("emb_ok_",), "EM-007"),
        ("contenedor", ("ven_ok_",), "EM-007"),
        ("contenedor", (), "VE-001"),
    ],
    ids=["not a guest area", "another module's button", "another module's text"],
)
def test_a_module_opens_only_its_own_ids_to_a_guest_area(
    area: str, buttons: tuple[str, ...], texts: str
) -> None:
    """R-E5: the registry refuses a guest opening that reaches outside the module."""

    async def refused(_conn: object, _profile_id: str, _button_id: str) -> bool:
        return False

    async def handle(_ctx: ModuleContext, _msg: InboundMessage) -> None:
        return None

    guest = GuestAccess(area, buttons, frozenset({texts}), refused)
    module = Module("exports", "embarques", "Embarques", (), "emb_", handle, Catalog("EM-", {}), guest=guest)

    with pytest.raises(ValueError, match="exports"):
        Registry.build((module,), frozenset())
