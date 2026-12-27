"""Tests for the config consistency rules and ``check_config.py`` (R-11.6)."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from pydantic import ValidationError

from invoicebot.config.checks import BUTTON_TITLE_MAX, Problem, flow_problems, label_problems, run_checks
from invoicebot.config.loader import load_config, load_directory
from invoicebot.config.models import (
    ExcelTemplateSink,
    Flow,
    OneDriveFolderSink,
    Portal,
    PortalCaptcha,
    Store,
    StoreDirectory,
)
from invoicebot.sinks.drive_files import DRIVE_LINK_NAMES
from invoicebot.sinks.expr import field_names

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "example.yaml"
SCRIPT = ROOT / "scripts" / "check_config.py"
FIXTURE_DIRECTORY = ROOT / "tests" / "fixtures" / "directory"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_config", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_config = _load_script()


def _portal(**overrides: object) -> Portal:
    values: dict[str, object] = {
        "key": "nubefact",
        "adapter": "generic_form",
        "status": "active",
        "url": "https://portal.example/consulta",
        "submit": "button[type=submit]",
        "downloads": {"pdf": "button.pdf", "xml": "button.xml"},
        "not_found": ".not-found",
    }
    values.update(overrides)
    return Portal.model_validate(values)


def _store(**overrides: object) -> Store:
    values: dict[str, object] = {
        "ruc": "20000000001",
        "razon_social": "COMERCIO DE PRUEBA S.A.C.",
        "tipo": "restaurante",
        "brands": [{"comercio": "Principal"}],
        "portal": None,
    }
    values.update(overrides)
    return Store.model_validate(values)


def _directory(*portals: Portal, stores: dict[str, Store] | None = None) -> StoreDirectory:
    return StoreDirectory(
        stores=stores or {},
        portals={portal.key: portal for portal in portals},
    )


def _config_dir(tmp_path: Path, *, portals: list[dict[str, object]] | None = None) -> Path:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "stores").mkdir()
    config_path = config_dir / "example.yaml"
    shutil.copy(EXAMPLE, config_path)
    if portals is not None:
        portals_dir = config_dir / "portals"
        portals_dir.mkdir()
        for portal in portals:
            document = {key: value for key, value in portal.items() if key != "key"}
            (portals_dir / f"{portal['key']}.yaml").write_text(
                yaml.safe_dump(document, sort_keys=False), encoding="utf-8"
            )
    return config_path


def _codes(problems: list[Problem]) -> list[str]:
    return [problem.code for problem in problems]


def _sol_config_dir(
    tmp_path: Path,
    *,
    status: str,
    login_url: str = "https://api-seguridad.sunat.gob.pe/v1/clientesextranet/login",
    query: dict[str, object] | None = None,
) -> Path:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    query_document: dict[str, object] = {
        "key": "sunat_sol",
        "adapter": "generic_form",
        "url": "https://e-menu.sunat.gob.pe/consulta-comprobantes",
        "submit": "#btnBuscar",
        "downloads": {"xml": "a:has-text('XML')"},
        "not_found": ".not-found",
    }
    query_document.update(query or {})
    document = {
        "status": status,
        "login": {
            "url": login_url,
            "ruc": "#ruc",
            "user": "#usuario",
            "password": "#clave",
            "submit": "#btnAceptar",
        },
        "query": query_document,
    }
    (config_dir / "sunat_sol.yaml").write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return config_dir


def test_example_config_has_no_problems() -> None:
    """R-9.6: the shipped example config passes every check."""
    cfg = load_config(EXAMPLE)
    empty_directory = StoreDirectory(stores={}, portals={})

    assert run_checks(cfg, empty_directory, changed_portals=frozenset()) == []
    assert check_config.main([str(EXAMPLE)]) == 0


def test_example_config_dni_flow_has_no_blocking_problem() -> None:
    """D142: the shipped personal_dni flow and its BR-R10 rule pass every blocking check."""
    cfg = load_config(EXAMPLE)
    directory = load_directory(FIXTURE_DIRECTORY, sol_dir=ROOT / "config")

    problems = run_checks(cfg, directory, changed_portals=frozenset())

    assert "personal_dni" in cfg.flows
    assert [problem for problem in problems if problem.blocking] == []


def test_repo_config_has_no_blocking_problems() -> None:
    """R-5.8: the shipped config with the fixture store directory passes every blocking check.

    The live cards are covered by the ``check_config.py`` step of CI, not by this test.
    """
    cfg = load_config(Path("config/example.yaml"))
    directory = load_directory(FIXTURE_DIRECTORY, sol_dir=Path("config"))

    problems = run_checks(cfg, directory, changed_portals=frozenset())

    assert [problem for problem in problems if problem.blocking] == []
    assert "CAPTCHA_OUTLIVED" not in _codes(problems)


def test_repo_sunat_sol_stays_todo_without_a_problem() -> None:
    """R-5.2: the shipped config/ folder loads its todo SOL site and reports no problem for it."""
    cfg = load_config(EXAMPLE)
    directory = load_directory(FIXTURE_DIRECTORY, sol_dir=ROOT / "config")

    assert directory.sunat_sol is not None
    assert directory.sunat_sol.status == "todo"
    assert [
        problem
        for problem in run_checks(cfg, directory, changed_portals=frozenset())
        if "sunat_sol" in problem.path
    ] == []


def test_sol_login_outside_sunat_is_refused_at_load(tmp_path: Path) -> None:
    """R-9.10: a login.url outside the hard-coded SUNAT origins fails load_directory."""
    config_dir = _sol_config_dir(tmp_path, status="todo", login_url="https://evil.test/login")

    with pytest.raises(ValueError, match="not a hard-coded SUNAT origin"):
        load_directory(config_dir)


def test_active_sol_query_gets_the_portal_checks(tmp_path: Path) -> None:
    """R-5.8: an active SOL query with a URL template is blocking and names its file."""
    cfg = load_config(EXAMPLE)
    directory = load_directory(
        _sol_config_dir(
            tmp_path,
            status="active",
            query={"url": "https://e-menu.sunat.gob.pe/{ruc_emisor}"},
        )
    )

    problems = run_checks(cfg, directory, changed_portals=frozenset())

    assert [(problem.code, problem.path, problem.blocking) for problem in problems] == [
        ("PORTAL_URL_TEMPLATE", "sunat_sol.yaml:query.url", True)
    ]


def test_flow_listing_sunat_sol_with_sol_disabled_warns() -> None:
    """R-5.8: a flow that lists sunat_sol while SOL is off gets a non-blocking warning."""
    cfg = load_config(EXAMPLE)
    cfg.sunat.sol.enabled = False
    # The example leaves sunat_sol out of every flow until S0.4 (D153), so the test lists it.
    cfg.flows["personal_google"].fetchers.insert(1, "sunat_sol")

    problems = run_checks(cfg, _directory(), changed_portals=frozenset())

    assert [(problem.code, problem.path, problem.blocking) for problem in problems] == [
        ("SOL_DISABLED", "flows.personal_google.fetchers", False)
    ]


def test_invalid_config_exits_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.6: a config that fails validation exits 1 and prints the error."""
    config_path = _config_dir(tmp_path)
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    document["bogus"] = True
    config_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")

    assert check_config.main([str(config_path)]) == 1
    assert "bogus" in capsys.readouterr().err


def test_routing_rule_id_outside_catalog_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-11.1: every routing rule id must exist in the business-rule catalog."""
    config_path = _config_dir(tmp_path)
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    document["routing"]["rules"][0]["id"] = "BR-R99"
    config_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")

    assert check_config.main([str(config_path)]) == 1
    output = capsys.readouterr().out
    assert "ROUTING_RULE_UNKNOWN" in output
    assert "BR-R99" in output


def test_todo_and_broken_portals_block_only_when_the_pr_changes_them() -> None:
    """R-11.6: a todo/broken portal blocks only the pull request that changes it; others are reported."""
    cfg = load_config(EXAMPLE)
    directory = _directory(
        _portal(key="pending", status="todo"),
        _portal(key="down", status="broken"),
    )

    on_main = run_checks(cfg, directory, changed_portals=frozenset())
    on_pr = run_checks(cfg, directory, changed_portals=frozenset({"pending"}))

    assert _codes(on_main) == ["PORTAL_NOT_ACTIVE", "PORTAL_NOT_ACTIVE"]
    assert not any(problem.blocking for problem in on_main)
    assert {problem.path: problem.blocking for problem in on_pr} == {
        "portals/pending.yaml:status": True,
        "portals/down.yaml:status": False,
    }


def test_todo_portal_exit_code_depends_on_pr_changed_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-11.6: a todo portal exits 1 only when --pr lists its file; otherwise it is reported."""
    config_path = _config_dir(
        tmp_path, portals=[{"key": "pending", "status": "todo", "adapter": "generic_form"}]
    )

    assert check_config.main([str(config_path), "--pr", "config/portals/pending.yaml"]) == 1
    assert "PORTAL_NOT_ACTIVE" in capsys.readouterr().out
    assert check_config.main([str(config_path), "--pr", "config/stores/20000000001.yaml", "src/x.py"]) == 0
    assert "PORTAL_NOT_ACTIVE" in capsys.readouterr().out
    assert check_config.main([str(config_path), "--pr"]) == 0
    assert check_config.main([str(config_path)]) == 0


def test_python_adapter_outside_portals_package_is_blocking() -> None:
    """R-5.8: a python: adapter outside invoicebot.fetchers.portals.* is rejected."""
    cfg = load_config(EXAMPLE)
    directory = _directory(_portal(adapter="python:invoicebot.fetchers.sites:Adapter"))

    problems = run_checks(cfg, directory, changed_portals=frozenset())

    assert _codes(problems) == ["PORTAL_ADAPTER_OUTSIDE_PACKAGE"]
    assert problems[0].blocking


@pytest.mark.parametrize(
    "adapter",
    [
        "generic_form",
        "python:invoicebot.fetchers.portals.nubefact:Adapter",
        "python: invoicebot.fetchers.portals.sunat:Adapter",
    ],
)
def test_accepted_portal_adapters(adapter: str) -> None:
    """R-5.8: generic_form and python: adapters inside the portals package are accepted."""
    cfg = load_config(EXAMPLE)

    problems = run_checks(cfg, _directory(_portal(adapter=adapter)), changed_portals=frozenset({"nubefact"}))

    expected = [] if adapter == "generic_form" else ["PORTAL_ADAPTER_UNUSED"]
    assert _codes(problems) == expected
    assert not any(problem.blocking for problem in problems)


def test_python_adapter_on_an_active_portal_is_reported_as_unused() -> None:
    """R-5.8: a python: adapter is accepted and does nothing, and the check says so."""
    cfg = load_config(EXAMPLE)
    directory = _directory(_portal(adapter="python:invoicebot.fetchers.portals.nubefact:Adapter"))

    [problem] = run_checks(cfg, directory, changed_portals=frozenset())

    assert (problem.code, problem.path, problem.blocking) == (
        "PORTAL_ADAPTER_UNUSED",
        "portals/nubefact.yaml:adapter",
        False,
    )


@pytest.mark.parametrize("changed", [False, True])
def test_active_python_portal_lacking_form_fields_is_reported(changed: bool) -> None:
    """R-5.8: the generic form runs for a python: portal too, so it needs the same fields."""
    cfg = load_config(EXAMPLE)
    portal = _portal(adapter="python:invoicebot.fetchers.portals.nubefact:Adapter", url=None, submit=None)
    changed_portals = frozenset({"nubefact"} if changed else set())

    problems = run_checks(cfg, _directory(portal), changed_portals=changed_portals)

    assert [(p.code, p.blocking) for p in problems] == [
        ("PORTAL_ADAPTER_UNUSED", False),
        ("PORTAL_FORM_INCOMPLETE", changed),
    ]
    assert "lacks url, submit" in problems[1].message


def test_todo_python_portal_lacking_form_fields_is_not_reported() -> None:
    """R-5.8: only an active portal is fetched from, so only it must be complete."""
    cfg = load_config(EXAMPLE)
    portal = _portal(adapter="python:invoicebot.fetchers.portals.nubefact:Adapter", url=None, status="todo")

    problems = run_checks(cfg, _directory(portal), changed_portals=frozenset())

    assert _codes(problems) == ["PORTAL_NOT_ACTIVE"]


def test_unknown_portal_adapter_is_blocking() -> None:
    """R-5.8: any adapter other than generic_form or python: is rejected."""
    cfg = load_config(EXAMPLE)

    problems = run_checks(cfg, _directory(_portal(adapter="selenium")), changed_portals=frozenset())

    assert _codes(problems) == ["PORTAL_ADAPTER_UNKNOWN"]
    assert problems[0].blocking


def test_store_portal_naming_unknown_portal_is_blocking() -> None:
    """R-5.8: a store portal that is neither manual, null nor a portal file is rejected."""
    cfg = load_config(EXAMPLE)
    stores = {"20000000001": _store(portal="ghost")}

    problems = run_checks(cfg, _directory(stores=stores), changed_portals=frozenset())

    assert _codes(problems) == ["STORE_PORTAL_UNKNOWN"]
    assert problems[0].blocking
    assert problems[0].path == "stores/20000000001.yaml:portal"
    assert "ghost" in problems[0].message


@pytest.mark.parametrize("portal", [None, "manual"])
def test_store_portal_manual_or_null_is_accepted(portal: str | None) -> None:
    """R-5.8: 'manual' and null name no portal file and are not errors."""
    cfg = load_config(EXAMPLE)
    stores = {"20000000001": _store(portal=portal)}

    assert run_checks(cfg, _directory(stores=stores), changed_portals=frozenset()) == []


@pytest.mark.parametrize(
    ("first_prefix", "second_prefix"),
    [
        ("F01", "F01"),
        ("F01", "F014"),
        ("F014", "F01"),
    ],
)
def test_overlapping_serie_prefixes_across_brands_is_blocking(first_prefix: str, second_prefix: str) -> None:
    """R-5.8: series match by prefix, so two brands may not share overlapping prefixes."""
    cfg = load_config(EXAMPLE)
    store = _store(
        brands=[
            {"comercio": "Uno", "serie_prefix": [first_prefix]},
            {"comercio": "Dos", "serie_prefix": [second_prefix]},
        ]
    )

    problems = run_checks(cfg, _directory(stores={"20000000001": store}), changed_portals=frozenset())

    assert _codes(problems) == ["STORE_SERIE_PREFIX_OVERLAP"]
    assert problems[0].blocking
    assert problems[0].path == "stores/20000000001.yaml:serie_prefix"
    assert "Uno" in problems[0].message
    assert "Dos" in problems[0].message
    assert f"'{first_prefix}'" in problems[0].message
    assert f"'{second_prefix}'" in problems[0].message


def test_same_brand_or_disjoint_serie_prefixes_is_accepted() -> None:
    """R-5.8: prefixes within one brand, or disjoint across brands, never collide."""
    cfg = load_config(EXAMPLE)
    store = _store(
        brands=[
            {"comercio": "Uno", "serie_prefix": ["F01", "F014"]},
            {"comercio": "Dos", "serie_prefix": ["B01"]},
        ]
    )

    assert run_checks(cfg, _directory(stores={"20000000001": store}), changed_portals=frozenset()) == []


@pytest.mark.parametrize("missing", ["url", "submit", "downloads", "not_found"])
def test_active_generic_form_missing_a_field_is_blocking(missing: str) -> None:
    """R-5.8: an active generic_form portal must carry every field of its form."""
    cfg = load_config(EXAMPLE)
    portal = _portal(**{missing: None})

    problems = run_checks(cfg, _directory(portal), changed_portals=frozenset())

    assert _codes(problems) == ["PORTAL_FORM_INCOMPLETE"]
    assert problems[0].blocking
    assert problems[0].path == "portals/nubefact.yaml"
    assert missing in problems[0].message


def test_todo_generic_form_missing_fields_has_no_form_problem() -> None:
    """R-5.8: only active generic_form portals must be complete; todo ones are filled later."""
    cfg = load_config(EXAMPLE)
    portal = _portal(status="todo", url=None, submit=None, downloads=None, not_found=None)

    problems = run_checks(cfg, _directory(portal), changed_portals=frozenset())

    assert "PORTAL_FORM_INCOMPLETE" not in _codes(problems)


def test_active_portal_with_url_template_is_refused() -> None:
    """R-5.8: an active portal whose url is still a template is refused at startup."""
    cfg = load_config(EXAMPLE)
    portal = _portal(url="https://portal.example/{ruc_emisor}")

    problems = run_checks(cfg, _directory(portal), changed_portals=frozenset())

    assert _codes(problems) == ["PORTAL_URL_TEMPLATE"]
    assert problems[0].blocking
    assert problems[0].path == "portals/nubefact.yaml:url"


def test_work_flow_llm_fallback_with_deepseek_is_blocking() -> None:
    """D43: work_microsoft can never opt into the DeepSeek LLM fallback."""
    cfg = load_config(EXAMPLE)
    cfg.llm_fallback.flows["work_microsoft"] = True

    problems = run_checks(cfg, _directory(), changed_portals=frozenset())

    assert _codes(problems) == ["LLM_WORK_FLOW_DEEPSEEK"]
    assert problems[0].blocking
    assert problems[0].path == "llm_fallback.flows.work_microsoft"


def test_work_flow_llm_fallback_allowed_with_other_provider() -> None:
    """D43: the restriction is specific to the DeepSeek provider."""
    cfg = load_config(EXAMPLE)
    cfg.llm_fallback.flows["work_microsoft"] = True
    cfg.llm_fallback.provider = "openai"

    assert _codes(run_checks(cfg, _directory(), changed_portals=frozenset())) == ["LLM_FALLBACK_NOT_BUILT"]


def test_an_llm_flow_turned_on_is_reported_as_doing_nothing() -> None:
    """BR-E08: the fallback is not built, so a flag that is on is reported and does not block."""
    cfg = load_config(EXAMPLE)
    cfg.llm_fallback.flows["personal_google"] = True

    [problem] = run_checks(cfg, _directory(), changed_portals=frozenset())

    assert (problem.code, problem.path, problem.blocking) == (
        "LLM_FALLBACK_NOT_BUILT",
        "llm_fallback.flows.personal_google",
        False,
    )


def test_script_rejects_outside_adapter_on_main(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-5.8: the CLI exits 1 for an outside-package adapter even without --pr."""
    config_path = _config_dir(
        tmp_path,
        portals=[{"key": "bad", "adapter": "python:invoicebot.fetchers.sites:Adapter"}],
    )

    assert check_config.main([str(config_path)]) == 1
    assert "PORTAL_ADAPTER_OUTSIDE_PACKAGE" in capsys.readouterr().out


def test_config_without_portal_folder_passes(tmp_path: Path) -> None:
    """R-9.6: a config directory without stores/ or portals/ entries still validates."""
    config_path = _config_dir(tmp_path)

    assert check_config.main([str(config_path)]) == 0


def _card(ruc: str, portal: str) -> str:
    return yaml.safe_dump(
        {
            "ruc": ruc,
            "razon_social": "SYNTHETIC SAC",
            "tipo": "restaurante",
            "brands": [{"comercio": "Uno"}],
            "portal": portal,
        }
    )


def _directory_with_card(tmp_path: Path, portal: str) -> Path:
    directory = tmp_path / "ops"
    (directory / "stores").mkdir(parents=True)
    (directory / "stores" / "20000000001.yaml").write_text(_card("20000000001", portal), encoding="utf-8")
    return directory


def test_directory_option_reads_cards_from_another_folder(tmp_path: Path) -> None:
    """R-11.6: --directory reads stores/ from DIR while the config lives elsewhere."""
    config_path = _config_dir(tmp_path)
    (config_path.parent / "stores" / "20000000002.yaml").write_text(
        _card("20000000002", "nowhere"), encoding="utf-8"
    )
    directory = _directory_with_card(tmp_path, "manual")

    assert check_config.main([str(config_path), "--directory", str(directory)]) == 0


def test_directory_option_card_naming_a_missing_portal_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-11.6: a card whose portal key does not exist in DIR fails, naming stores/<ruc>.yaml:portal."""
    config_path = _config_dir(tmp_path)
    directory = _directory_with_card(tmp_path, "nowhere")

    assert check_config.main([str(config_path), "--directory", str(directory)]) == 1
    assert "stores/20000000001.yaml:portal" in capsys.readouterr().out


def test_directory_option_still_checks_the_sol_site_beside_the_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.10: sunat_sol.yaml is read from the config's folder, so a bad login there still fails."""
    sol_dir = _sol_config_dir(tmp_path, status="todo", login_url="https://evil.test/login")
    shutil.copy(EXAMPLE, sol_dir / "example.yaml")
    directory = _directory_with_card(tmp_path, "manual")

    assert check_config.main([str(sol_dir / "example.yaml"), "--directory", str(directory)]) == 1
    assert "hard-coded" in capsys.readouterr().err


def test_directory_option_naming_a_missing_folder_exits_1(tmp_path: Path) -> None:
    """R-5.8: a mistyped --directory fails instead of checking an empty directory."""
    config_path = _config_dir(tmp_path)

    assert check_config.main([str(config_path), "--directory", str(tmp_path / "nowhere")]) == 1


def test_without_directory_option_the_folder_beside_the_config_is_read(tmp_path: Path) -> None:
    """R-11.6: with no --directory the cards beside the config are checked as before."""
    config_path = _config_dir(tmp_path)
    (config_path.parent / "stores" / "20000000001.yaml").write_text(
        _card("20000000001", "nowhere"), encoding="utf-8"
    )

    assert check_config.main([str(config_path)]) == 1


def test_example_flow_templates_have_no_problems() -> None:
    """BR-D02, R-7.1: the shipped flow B templates pass every flow check."""
    cfg = load_config(EXAMPLE)

    assert flow_problems(cfg, field_names=field_names, drive_links=DRIVE_LINK_NAMES) == []


def test_flow_label_at_the_cap_is_accepted() -> None:
    """BR-R03: a flow label that fits a button title is accepted."""
    cfg = load_config(EXAMPLE)
    cfg.flows["work_microsoft"].label = "x" * BUTTON_TITLE_MAX

    assert label_problems(cfg, StoreDirectory(stores={}, portals={})) == []


def test_flow_label_over_the_cap_is_reported() -> None:
    """BR-R03: a flow label longer than a button title is blocking and names the flow."""
    cfg = load_config(EXAMPLE)
    cfg.flows["work_microsoft"].label = "x" * (BUTTON_TITLE_MAX + 1)

    problems = label_problems(cfg, StoreDirectory(stores={}, portals={}))

    assert _codes(problems) == ["FLOW_LABEL_LENGTH"]
    assert problems[0].path == "flows.work_microsoft.label"
    assert "work_microsoft" in problems[0].message
    assert "21" in problems[0].message
    assert "button title over 20 characters" in problems[0].message
    assert problems[0].blocking


def test_flow_label_empty_is_reported() -> None:
    """BR-R03: an empty flow label cannot be a button title and is blocking."""
    cfg = load_config(EXAMPLE)
    cfg.flows["work_microsoft"].label = ""

    problems = label_problems(cfg, StoreDirectory(stores={}, portals={}))

    assert _codes(problems) == ["FLOW_LABEL_LENGTH"]
    assert problems[0].blocking
    assert "empty" in problems[0].message


def test_store_comercio_over_the_cap_is_reported() -> None:
    """BR-R03: a comercio longer than a button title is blocking and names the store file."""
    cfg = load_config(EXAMPLE)
    directory = _directory(
        stores={"20000000001": _store(brands=[{"comercio": "x" * (BUTTON_TITLE_MAX + 1)}])}
    )

    problems = label_problems(cfg, directory)

    assert _codes(problems) == ["STORE_COMERCIO_LENGTH"]
    assert problems[0].path == "stores/20000000001.yaml:brands[0].comercio"
    assert "stores/20000000001.yaml" in problems[0].message
    assert "21" in problems[0].message
    assert "button title over 20 characters" in problems[0].message
    assert problems[0].blocking


def test_flow_cell_with_unknown_name_is_reported() -> None:
    """BR-D02: a cells expression with an unknown name is a problem carrying its path."""
    cfg = load_config(EXAMPLE)
    sink = cfg.flows["work_microsoft"].sinks[1]
    assert isinstance(sink, ExcelTemplateSink)
    sink.cells["C16"] = "{nope}"

    problems = flow_problems(cfg, field_names=field_names, drive_links=DRIVE_LINK_NAMES)

    assert [problem.code for problem in problems] == ["FLOW_TEMPLATE_UNKNOWN_NAME"]
    assert problems[0].path == "flows.work_microsoft.sinks[1].cells.C16"
    assert "nope" in problems[0].message
    assert problems[0].blocking


def test_flow_cell_with_forbidden_form_is_reported() -> None:
    """BR-D02: a forbidden field form in a cell is a problem, not a crash."""
    cfg = load_config(EXAMPLE)
    sink = cfg.flows["work_microsoft"].sinks[1]
    assert isinstance(sink, ExcelTemplateSink)
    sink.cells["C16"] = "{x[0]}"

    problems = flow_problems(cfg, field_names=field_names, drive_links=DRIVE_LINK_NAMES)

    assert [problem.code for problem in problems] == ["FLOW_TEMPLATE_UNKNOWN_NAME"]
    assert problems[0].path == "flows.work_microsoft.sinks[1].cells.C16"
    assert "indexing" in problems[0].message


@pytest.mark.parametrize(
    "folder",
    [
        "{fecha:%Y}-{fecha:%m}-Support_{comercio}",
        "{fecha:%m}-Support_{seq}_{comercio}",
        "{fecha:%Y}-Support_{seq}_{comercio}",
    ],
)
def test_folder_template_missing_part_is_reported(folder: str) -> None:
    """R-7.1: the folder template must use seq and fecha with %Y and %m."""
    cfg = load_config(EXAMPLE)
    flow = cfg.flows["work_microsoft"]
    sink = flow.sinks[0]
    assert isinstance(sink, OneDriveFolderSink)
    flow.sinks[0] = sink.model_copy(update={"folder": folder})

    problems = flow_problems(cfg, field_names=field_names, drive_links=DRIVE_LINK_NAMES)

    assert [problem.code for problem in problems] == ["FLOW_FOLDER_TEMPLATE"]
    assert problems[0].path == "flows.work_microsoft.sinks[0].folder"
    assert problems[0].blocking


@pytest.mark.parametrize("template", ["{motivo}", "{descripcion}"])
def test_description_default_may_not_use_override_names(template: str) -> None:
    """BR-D02: defaults.descripcion may use comercio but not motivo or descripcion."""
    cfg = load_config(EXAMPLE)
    flow = cfg.flows["work_microsoft"]
    sink = flow.sinks[1]
    assert isinstance(sink, ExcelTemplateSink)
    flow.sinks[1] = sink.model_copy(
        update={"defaults": sink.defaults.model_copy(update={"descripcion": template})}
    )

    problems = flow_problems(cfg, field_names=field_names, drive_links=DRIVE_LINK_NAMES)

    assert [problem.code for problem in problems] == ["FLOW_DESCRIPTION_TEMPLATE"]
    assert problems[0].path == "flows.work_microsoft.sinks[1].defaults.descripcion"


def test_mail_attach_without_excel_sink_is_reported() -> None:
    """BR-D02: a mailer may attach excel_template only when the flow has that sink."""
    cfg = load_config(EXAMPLE)
    flow = cfg.flows["work_microsoft"]
    flow.sinks = [sink for sink in flow.sinks if not isinstance(sink, ExcelTemplateSink)]

    problems = flow_problems(cfg, field_names=field_names, drive_links=DRIVE_LINK_NAMES)

    assert [(problem.code, problem.path) for problem in problems] == [
        ("FLOW_MAIL_ATTACH", "flows.work_microsoft.sinks[1].attach")
    ]
    assert problems[0].blocking


_DRIVE_SINK: dict[str, object] = {
    "kind": "google_drive",
    "account": "owner",
    "root_folder_id": "DRIVE_FOLDER_ID",
    "path": "{fecha:%Y}/{fecha:%m}",
    "filename": "{fecha:%Y-%m-%d}_{serie}-{numero}",
    "upload": ["photo"],
}

_SHEETS_SINK: dict[str, object] = {
    "kind": "google_sheets",
    "account": "owner",
    "spreadsheet_id": "SPREADSHEET_ID",
    "tab": "Compras",
    "columns": {"Total": "{total}"},
}


def _flow_with_columns(columns: dict[str, str], *, drive: bool) -> Flow:
    sheets = dict(_SHEETS_SINK, columns=columns)
    sinks = [_DRIVE_SINK, sheets] if drive else [sheets]
    return Flow.model_validate(
        {
            "label": "Boletas",
            "accepted_tipos": ["03"],
            "fetchers": [],
            "required_docs": [],
            "deliver_without_docs": False,
            "sinks": sinks,
        }
    )


def test_sheets_only_flow_column_with_drive_link_is_blocking() -> None:
    """D144: a Sheets-only flow may not use {link_photo} in a column."""
    cfg = load_config(EXAMPLE)
    cfg.flows = {"personal_dni": _flow_with_columns({"Foto": "{link_photo}"}, drive=False)}

    problems = flow_problems(cfg, field_names=field_names, drive_links=DRIVE_LINK_NAMES)

    assert _codes(problems) == ["SHEETS_LINK_WITHOUT_DRIVE"]
    assert problems[0].path == "flows.personal_dni.sinks[0].columns.Foto"
    assert "Foto" in problems[0].message
    assert problems[0].blocking


def test_sheets_column_with_drive_link_and_drive_sink_is_accepted() -> None:
    """D144: the same column is accepted when the flow also has a Drive sink."""
    cfg = load_config(EXAMPLE)
    cfg.flows = {"personal_google": _flow_with_columns({"Foto": "{link_photo}"}, drive=True)}

    assert flow_problems(cfg, field_names=field_names, drive_links=DRIVE_LINK_NAMES) == []


def test_sheets_only_flow_column_without_drive_link_is_accepted() -> None:
    """D144: a Sheets-only flow may use an ordinary name such as {total}."""
    cfg = load_config(EXAMPLE)
    cfg.flows = {"personal_dni": _flow_with_columns({"Total": "{total}"}, drive=False)}

    assert flow_problems(cfg, field_names=field_names, drive_links=DRIVE_LINK_NAMES) == []


def _captcha_portal(**captcha: object) -> Portal:
    return _portal(captcha={"image": "img.c", "input": "#c", "solver": ["user"], **captcha})


def _outlived(life_s: int | None, ask_s: int) -> list[Problem]:
    cfg = load_config(EXAMPLE)
    cfg.retrieval.captcha = cfg.retrieval.captcha.model_copy(update={"ask_user_timeout_s": ask_s})
    extra = {} if life_s is None else {"life_s": life_s}
    problems = run_checks(cfg, _directory(_captcha_portal(**extra)), changed_portals=frozenset())
    return [problem for problem in problems if problem.code == "CAPTCHA_OUTLIVED"]


def test_captcha_shorter_than_ask_timeout_blocks() -> None:
    """D228: a captcha life below the ask timeout is one blocking CAPTCHA_OUTLIVED problem."""
    problems = _outlived(180, 300)

    assert [(p.path, p.blocking) for p in problems] == [("portals/nubefact.yaml:captcha.life_s", True)]
    assert "nubefact" in problems[0].message
    assert "180" in problems[0].message
    assert "300" in problems[0].message


def test_captcha_equal_to_ask_timeout_blocks() -> None:
    """D228: a captcha that lives exactly as long as the ask timeout does not outlive it."""
    assert len(_outlived(300, 300)) == 1


def test_captcha_of_a_todo_portal_is_not_checked() -> None:
    """D228: only active portals are checked, as the field check does."""
    cfg = load_config(EXAMPLE)
    portal = _portal(status="todo", captcha={"image": "i", "input": "n", "solver": ["user"], "life_s": 60})
    problems = run_checks(cfg, _directory(portal), changed_portals=frozenset())

    assert [p for p in problems if p.code == "CAPTCHA_OUTLIVED"] == []


def test_captcha_longer_than_ask_timeout_passes() -> None:
    """D228: a captcha life above the ask timeout gives no problem."""
    assert _outlived(180, 120) == []


def test_captcha_without_life_passes() -> None:
    """D228: a captcha with no life_s is not checked."""
    assert _outlived(None, 300) == []


def test_captcha_life_below_floor_is_refused() -> None:
    """D228: life_s under 30 seconds fails model validation."""
    with pytest.raises(ValidationError, match="greater than or equal to 30"):
        PortalCaptcha.model_validate({"image": "i", "input": "n", "solver": ["user"], "life_s": 10})
