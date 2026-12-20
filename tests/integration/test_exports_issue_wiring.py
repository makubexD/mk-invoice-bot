"""R-E40, R-E45: the host builds the issuer from ``modules.exports.issuing`` (Postgres and the fake)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from integration.catalog_chat import (
    CatalogChat,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeReader, NewFileSheets
from integration.exports_chat import (
    Issuing,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from integration.test_exports_guide import _one
from integration.test_exports_issue_chat import (
    _SERIES,
    _attempts,
    _ready,
    _section,
    _titles,
    clean_series,  # noqa: F401  autouse once imported
)
from integration.test_exports_issue_task import _waiting
from invoicebot import app as app_module
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.erp_seams import SeamInputs, with_issuer
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.exports.issue_setup import SECRET_NAMES
from invoicebot.secrets import SecretStore
from invoicebot.store.db import Pool
from invoicebot.sunat.fake_issuer import FakeIssuer, Scripted
from invoicebot.sunat.issue_port import IssueUnclear

pytestmark = pytest.mark.asyncio(loop_scope="session")

_EXAMPLE_CONFIG = Path(__file__).parents[2] / "config" / "example.yaml"
#: What the host's store holds when the owner has put every secret (synthetic values).
_HELD = SecretStore(dict.fromkeys(SECRET_NAMES, "synthetic")).names("sunat_")


def _cfg(env: str = "development") -> Config:
    return load_config(_EXAMPLE_CONFIG).model_copy(update={"env": env})


def _bare(tmp_path: Path) -> ModuleDeps:
    """The deps the modules of a sales chat get from the host before the issuer is added."""
    deps = with_data_dir(sales_deps(sheet=NewFileSheets()), tmp_path)
    return replace(deps, reader=FakeReader({}))


def _wired(
    tmp_path: Path, section: dict[str, Any], held: tuple[str, ...] = _HELD, env: str = "development"
) -> ModuleDeps:
    """The host's deps for this ``modules.exports``: what ``with_issuer`` makes of them."""
    erp = ErpConfig(enabled=("sales", "exports"), modules={"exports": section})
    inputs = SeamInputs(_cfg(env), tmp_path, cast(Any, object()), cast(Any, object()), (), override=erp)
    return with_issuer(_bare(tmp_path), inputs, held)


async def _restarted(pool: Pool, tmp_path: Path, deps: ModuleDeps, section: dict[str, Any]) -> CatalogChat:
    """The same ERP started again with the host's ``deps`` and ``section``, and no issuer of the test's."""
    chat = exports_chat(pool, tmp_path, "telegram", deps=deps, issuing=Issuing(None, section))
    await chat.ready()
    return chat


async def _unclear(pool: Pool, tmp_path: Path) -> int:
    """An invoice attempt sent once that came back unclear; the issuer that sent it is gone."""
    issuer = FakeIssuer(send_script=[Scripted(IssueUnclear())])
    chat, operation_id, _ = await _waiting(pool, tmp_path, issuer)
    await run_gate(chat, pool, "issue")
    [attempt] = await _attempts(pool, operation_id)
    assert attempt.state == "unclear"
    return operation_id


async def _state(pool: Pool, operation_id: int) -> str:
    [attempt] = await _attempts(pool, operation_id)
    return attempt.state


async def test_no_issuing_key_builds_no_issuer(tmp_path: Path) -> None:
    """R-E40: a host without the key builds none, and has nothing to tell."""
    deps = _wired(tmp_path, dict(_SERIES))

    assert deps.issuer is None
    assert deps.issuing_off == ()


async def test_the_key_with_no_kinds_still_builds_the_issuer(tmp_path: Path) -> None:
    """R-E45: an issuer exists with every kind stopped, so attempts already sent are asked about."""
    deps = _wired(tmp_path, _section(()))

    assert isinstance(deps.issuer, FakeIssuer)
    assert deps.issuer.environment == "test"
    assert deps.issuing_off == ()


async def test_empty_kinds_still_asks_about_an_unresolved_attempt(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: a kind taken out of ``kinds`` leaves the key, so SUNAT is still asked about the attempt."""
    operation_id = await _unclear(db_pool, tmp_path)
    section = _section(())

    chat = await _restarted(db_pool, tmp_path, _wired(tmp_path, section), section)
    await run_gate(chat, db_pool, "issue")

    assert await _state(db_pool, operation_id) == "absent"  # the new fake has no such document
    assert await sent(db_pool, "EM-096") == []  # asked, and not yet 15 minutes since the send


async def test_the_key_removed_leaves_an_unresolved_attempt_unanswerable(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E45: with no issuer built the task still runs and offers EM-096 for what is unresolved."""
    operation_id = await _unclear(db_pool, tmp_path)

    chat = await _restarted(db_pool, tmp_path, _wired(tmp_path, dict(_SERIES)), dict(_SERIES))
    await run_gate(chat, db_pool, "issue")

    assert len(await sent(db_pool, "EM-096")) == 1
    assert await _state(db_pool, operation_id) == "unclear"


async def test_the_environment_moved_leaves_an_unresolved_attempt_unanswerable(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E40, R-E45: an attempt of ``test`` is not asked about through ``production``; EM-096 instead."""
    operation_id = await _unclear(db_pool, tmp_path)
    section = _section(("invoice",), "production")

    chat = await _restarted(db_pool, tmp_path, _wired(tmp_path, section, env="production"), section)
    await run_gate(chat, db_pool, "issue")

    assert len(await sent(db_pool, "EM-096")) == 1
    assert await _state(db_pool, operation_id) == "unclear"


async def test_a_missing_secret_offers_nothing_and_tells_the_admin_once(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E40: a missing secret leaves issuing off and EM-099 names it as Ajustes does; the module runs."""
    section = _section(("invoice",))
    held = tuple(name for name in _HELD if name != "sunat_sol_user")
    deps = _wired(tmp_path, section, held)
    assert deps.issuer is None
    assert deps.issuing_off == ("sunat_sol_user",)

    chat, operation_id = await _restarted_ready(db_pool, tmp_path, deps, section)
    await run_gate(chat, db_pool, "issue_off")
    await run_gate(chat, db_pool, "issue_off")

    [notice] = await sent(db_pool, "EM-099")
    assert notice.text.endswith("Para emitir desde aquí falta:\nUsuario SOL\nEmítela en SOL.")
    assert "sunat_sol_user" not in notice.text
    assert "synthetic" not in notice.text
    invoice = _one(await chat.press(f"emb_invoice_{operation_id}"), "EM-047")
    assert _titles(invoice) == ["Subir factura", "Volver"]


async def _restarted_ready(
    pool: Pool, tmp_path: Path, deps: ModuleDeps, section: dict[str, Any]
) -> tuple[CatalogChat, int]:
    """An operation ready for its invoice, then the ERP started again with the host's ``deps``."""
    _, operation_id, _ = await _ready(pool, tmp_path, section, with_issuer=False)
    return await _restarted(pool, tmp_path, replace(deps, reader=FakeReader({})), section), operation_id


async def test_production_in_development_offers_nothing_and_tells_the_admin(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E40: ``production`` without the host's ``env: production`` leaves issuing off and EM-099 says so."""
    section = _section(("invoice",), "production")
    deps = _wired(tmp_path, section)
    assert deps.issuer is None
    assert deps.issuing_off == ("env: production",)

    chat, operation_id = await _restarted_ready(db_pool, tmp_path, deps, section)
    await run_gate(chat, db_pool, "issue_off")

    [notice] = await sent(db_pool, "EM-099")
    assert "env: production" in notice.text
    invoice = _one(await chat.press(f"emb_invoice_{operation_id}"), "EM-047")
    assert _titles(invoice) == ["Subir factura", "Volver"]


async def test_the_fake_issuer_is_refused_with_env_production(tmp_path: Path) -> None:
    """R-E40, E-D610: only the fake exists, and it is never wired in production."""
    deps = _wired(tmp_path, _section(("invoice",)), env="production")

    assert deps.issuer is None
    assert deps.issuing_off == ("issuer",)


async def test_stopped_kinds_say_nothing_even_when_issuing_is_off(tmp_path: Path) -> None:
    """R-E40: with no kind listed there is nothing to tell the admin, whatever is missing."""
    deps = _wired(tmp_path, _section(()), held=(), env="production")

    assert deps.issuer is None
    assert deps.issuing_off == ()


async def test_the_composition_root_reads_the_store_names_and_the_config_file(tmp_path: Path) -> None:
    """R-E40: ``app._erp_deps`` builds the issuer from the ERP config file and the store's secret names."""
    (tmp_path / "erp.yaml").write_text(
        'enabled: [sales, exports]\nmodules: {"exports": {"issuing": {"kinds": ["invoice"]}}}\n',
        encoding="utf-8",
    )
    inputs = SeamInputs(_cfg(), tmp_path, cast(Any, object()), cast(Any, object()), ())
    bare = _bare(tmp_path)

    whole = app_module._erp_deps(bare, inputs, SecretStore(dict.fromkeys(SECRET_NAMES, "synthetic")))
    short = app_module._erp_deps(bare, inputs, SecretStore({}))

    assert isinstance(whole.issuer, FakeIssuer)
    assert short.issuer is None
    assert short.issuing_off == SECRET_NAMES
