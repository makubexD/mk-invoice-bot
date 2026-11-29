"""Integration tests for the required-field flag and the invoice values the probe types (D193)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
import pytest_asyncio
from playwright.async_api import Browser, Page, Route, async_playwright

from invoicebot.fetchers.base import FetchInvoice
from invoicebot.fetchers.browser.probe_controls import read_page
from invoicebot.fetchers.browser.probe_form import read_form
from invoicebot.fetchers.browser.probe_protocol import (
    CALENDAR_CELL_TEMPLATE,
    CALENDAR_PREV_SELECTOR,
    DOC_ADQ_ITEM_OPTION_TEMPLATE,
    DOC_ADQ_OPTION_TEMPLATE,
    MAX_REPORT_FIELDS,
    TIPO_ITEM_OPTION_TEMPLATE,
    TIPO_OPTION_TEMPLATE,
    ProbedField,
)
from invoicebot.fetchers.browser.probe_values import Fill, apply_fills, plan_fills

_CORE = """
  <label for="serie">Serie</label><input id="serie" name="serie" />
  <label for="numero">N° Correlativo</label><input id="numero" name="numero" />
"""
_TIPO = """
  <label for="tipo">Tipo de Documento</label>
  <select id="tipo" name="tipo">
    <option>Seleccione</option><option>FACTURA ELECTRONICA</option><option>BOLETA DE VENTA</option>
  </select>
"""
_FULL = f"""<form>{_TIPO}{_CORE}
  <label for="fecha">Fecha de Emisión</label><input id="fecha" name="fecha" type="date" />
  <label for="total">Monto Total</label><input id="total" name="total" />
</form>"""


def _page(extra: str) -> str:
    """A form with two matched fields plus *extra* controls."""
    return f"<!doctype html><html><body><form>{_CORE}{extra}</form></body></html>"


def _invoice() -> FetchInvoice:
    return FetchInvoice(
        ruc_emisor="20123456789",
        tipo="01",
        serie="F001",
        numero="123",
        fecha=date(2026, 11, 5),
        total=Decimal("118.5"),
    )


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def browser() -> AsyncIterator[Browser]:
    """A headless Chromium for this module's tests."""
    async with async_playwright() as playwright:
        launched = await playwright.chromium.launch()
        yield launched
        await launched.close()


@pytest_asyncio.fixture(loop_scope="session")
async def page(browser: Browser) -> AsyncIterator[Page]:
    """A fresh page with a short timeout."""
    fresh = await browser.new_page()
    fresh.set_default_timeout(3000)
    yield fresh
    await fresh.close()


async def _flag(page: Page, extra: str) -> bool:
    await page.set_content(_page(extra))
    return (await read_page(page)).required_unmatched


async def _fields(page: Page, html: str) -> tuple[ProbedField, ...]:
    await page.set_content(html)
    return (await read_page(page)).fields


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(
    "extra",
    [
        '<textarea name="obs" required></textarea>',
        '<input type="radio" name="opt" value="a" required />',
        '<input type="checkbox" name="ok" required />',
        '<input name="extra" aria-required="true" />',
        '<input name="extra" required />',
        '<select name="s" required><option>Seleccione</option><option>A</option><option>B</option></select>',
    ],
)
async def test_required_unmatched_control_sets_the_flag(page: Page, extra: str) -> None:
    """D193: a required control the probe cannot fill sets required_unmatched."""
    assert await _flag(page, extra) is True


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(
    "extra",
    [
        '<input name="extra" />',
        '<textarea name="obs"></textarea>',
        '<input name="extra" required disabled />',
        '<input name="extra" required style="display:none" />',
        (
            '<select name="s" required><option value="">Seleccione</option>'
            '<option value="1">Unica</option></select>'
        ),
    ],
)
async def test_other_controls_leave_the_flag_down(page: Page, extra: str) -> None:
    """D193: non-required, hidden, disabled and one-real-option controls do not count."""
    assert await _flag(page, extra) is False


@pytest.mark.asyncio(loop_scope="session")
async def test_required_matched_field_is_fine(page: Page) -> None:
    """D193: a required control that maps to an invoice value does not set the flag."""
    await page.set_content(
        '<form><label>Serie<input name="serie" required /></label><input name="numero" required /></form>'
    )

    assert (await read_page(page)).required_unmatched is False


@pytest.mark.asyncio(loop_scope="session")
async def test_required_control_without_selector_sets_the_flag(page: Page) -> None:
    """D193: a required control with no id or name was dropped, so it counts."""
    assert await _flag(page, "<input required />") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_required_control_past_the_field_cap_sets_the_flag(page: Page) -> None:
    """D193: a required control after MAX_REPORT_FIELDS members counts."""
    filler = "".join(f'<input name="f{n}" />' for n in range(MAX_REPORT_FIELDS))

    assert await _flag(page, filler + '<input name="late" required />') is True
    assert await _flag(page, filler + '<input name="late" />') is False


@pytest.mark.asyncio(loop_scope="session")
async def test_unread_types_are_not_fields(page: Page) -> None:
    """D193: textarea, radio and checkbox never show up as report fields."""
    fields = await _fields(page, _page('<textarea name="obs"></textarea><input type="checkbox" name="ok" />'))

    assert [field.selector for field in fields] == ["#serie", "#numero"]


@pytest.mark.asyncio(loop_scope="session")
async def test_read_form_carries_the_flag(page: Page) -> None:
    """D193: read_form copies required_unmatched from the form it ends on."""

    async def handle(route: Route) -> None:
        body = _page('<textarea name="obs" required></textarea>')
        await route.fulfill(body=body.encode(), content_type="text/html; charset=utf-8")

    await page.route("**/*", handle)

    found = await read_form(page, "https://portal.example.test/consulta")

    assert found.outcome is None
    assert found.required_unmatched is True


@pytest.mark.asyncio(loop_scope="session")
async def test_read_form_without_a_form_has_no_flag(page: Page) -> None:
    """D193: a non-form outcome leaves required_unmatched False."""

    async def handle(route: Route) -> None:
        await route.fulfill(body=b"<html><body>nada</body></html>", content_type="text/html")

    await page.route("**/*", handle)

    found = await read_form(page, "https://portal.example.test/consulta")

    assert found.outcome is not None
    assert found.required_unmatched is False


@pytest.mark.asyncio(loop_scope="session")
async def test_full_form_plan(page: Page) -> None:
    """D193: every value is decided: the tipo option by index, the date for a date input, total with cents."""
    await page.set_content(_FULL)
    fields = (await read_page(page)).fields

    plan = await plan_fills(page, fields, _invoice())

    assert plan.blocked is None
    assert plan.fills == (
        Fill("#tipo", "select", index=1),
        Fill("#serie", "text", "F001"),
        Fill("#numero", "text", "123"),
        Fill("#fecha", "text", "2026-11-05"),
        Fill("#total", "text", "118.50"),
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_tipo_select_records_the_label_of_every_code(page: Page) -> None:
    """D219: a tipo select keeps the boleta label too, so the entry serves the issuer's next boleta."""
    await page.set_content(_FULL)
    plan = await plan_fills(page, (await read_page(page)).fields, _invoice())

    field = next(item for item in plan.fields if item.value_name == "tipo")
    assert field.labels == {"01": "FACTURA ELECTRONICA", "03": "BOLETA DE VENTA"}


@pytest.mark.asyncio(loop_scope="session")
async def test_tipo_option_safe_text_would_change_blocks_the_plan(page: Page) -> None:
    """D219: an option whose text safe_text would change is refused, as the fetch could not select it."""
    await page.set_content(_FULL.replace("FACTURA ELECTRONICA", "FACTURA &amp; ELECTRONICA"))
    plan = await plan_fills(page, (await read_page(page)).fields, _invoice())

    assert plan.blocked is not None
    assert plan.blocked.selector == "#tipo"


@pytest.mark.asyncio(loop_scope="session")
async def test_text_date_follows_its_placeholder(page: Page) -> None:
    """D193: a text fecha takes the placeholder's format, dd/mm/yyyy without one."""
    for attribute, expected in (('placeholder="dd-mm-yyyy"', "05-11-2026"), ("", "05/11/2026")):
        await page.set_content(
            f'<form>{_CORE}<label for="fecha">Fecha de Emisión</label><input id="fecha" {attribute} /></form>'
        )
        fields = (await read_page(page)).fields

        plan = await plan_fills(page, fields, _invoice())

        assert plan.blocked is None
        assert plan.fills[-1] == Fill("#fecha", "text", expected)


@pytest.mark.asyncio(loop_scope="session")
async def test_tipo_text_input_blocks_the_plan(page: Page) -> None:
    """D193: a tipo typed into a text input cannot be decided, so it blocks the plan."""
    await page.set_content(
        f'<form><label for="tipo">Tipo de Documento</label><input id="tipo" name="tipo" />{_CORE}</form>'
    )
    fields = (await read_page(page)).fields

    plan = await plan_fills(page, fields, _invoice())

    assert plan.fills == ()
    assert plan.blocked is not None
    assert plan.blocked.label == "Tipo de Documento"


@pytest.mark.asyncio(loop_scope="session")
async def test_tipo_select_without_a_usable_option_blocks_the_plan(page: Page) -> None:
    """D193: a tipo select with no matching option blocks the plan."""
    body = _TIPO.replace("FACTURA ELECTRONICA", "NOTA DE CREDITO") + _CORE
    await page.set_content(f"<form>{body}</form>")
    fields = (await read_page(page)).fields

    plan = await plan_fills(page, fields, _invoice())

    assert plan.fills == ()
    assert plan.blocked is not None
    assert plan.blocked.selector == "#tipo"


@pytest.mark.asyncio(loop_scope="session")
async def test_other_select_needs_an_equal_option(page: Page) -> None:
    """D193: a serie select picks the option equal to the value (stripped), else no plan."""
    base = f'{_TIPO}<label for="numero">N° Correlativo</label><input id="numero" name="numero" />'
    select = (
        '<label for="serie">Serie</label>'
        '<select id="serie" name="serie"><option>Seleccione</option>{}</select>'
    )
    await page.set_content(
        f"<form>{base}{select.format('<option> F001 </option><option>B001</option>')}</form>"
    )
    fields = (await read_page(page)).fields

    plan = await plan_fills(page, fields, _invoice())

    assert plan.blocked is None
    assert Fill("#serie", "select", index=1) in plan.fills

    await page.set_content(f"<form>{base}{select.format('<option>B001</option>')}</form>")
    fields = (await read_page(page)).fields

    blocked = (await plan_fills(page, fields, _invoice())).blocked

    assert blocked is not None
    assert blocked.selector == "#serie"


@pytest.mark.asyncio(loop_scope="session")
async def test_apply_fills_types_and_plan_does_not(page: Page) -> None:
    """D193: plan_fills leaves the page empty; apply_fills puts the values in."""
    await page.set_content(_FULL)
    fields = (await read_page(page)).fields

    plan = await plan_fills(page, fields, _invoice())

    assert plan.blocked is None
    assert await page.locator("#serie").input_value() == ""
    assert await page.locator("#tipo").evaluate("e => e.selectedIndex") == 0

    await apply_fills(page, plan.fills)

    assert await page.locator("#serie").input_value() == "F001"
    assert await page.locator("#numero").input_value() == "123"
    assert await page.locator("#fecha").input_value() == "2026-11-05"
    assert await page.locator("#total").input_value() == "118.50"
    assert (
        await page.locator("#tipo").evaluate("e => e.options[e.selectedIndex].text") == "FACTURA ELECTRONICA"
    )


def test_fill_repr_hides_the_value() -> None:
    """D193: a Fill never shows its value in a log line or traceback."""
    assert "F001" not in repr(Fill("#serie", "text", "F001"))


def _pick_form(control: str, options: tuple[str, ...]) -> str:
    """A form whose tipo is a custom dropdown: *control* opens a listbox of *options*."""
    items = "".join(f'<div role="option" onclick="pick(this)">{text}</div>' for text in options)
    return f"""<!doctype html><html><body><form>{_CORE}
  <label id="tipo-label" for="tipo">Tipo de Documento</label>
  {control}
  <div id="list" role="listbox" style="display:none">{items}</div>
  <span id="picked"></span>
</form><script>
  const list = document.getElementById("list");
  document.getElementById("tipo").addEventListener("click", () => {{
    list.style.display = list.style.display === "none" ? "block" : "none";
  }});
  function pick(option) {{
    document.getElementById("picked").textContent = option.textContent;
    list.style.display = "none";
  }}
</script></body></html>"""


_RC_CONTROL = '<input id="tipo" role="combobox" readonly />'
_MUI_CONTROL = '<div id="tipo" role="combobox" aria-labelledby="tipo-label" tabindex="0">Elegir</div>'
_PICK_OPTIONS = ("Factura", "Boleta de Venta")


async def _picked(page: Page, html: str, tipo: str) -> tuple[ProbedField, str]:
    """Read the form, plan and apply the fills; return the tipo field as planned and the clicked text."""
    await page.set_content(html)
    fields = (await read_page(page)).fields
    invoice = replace(_invoice(), tipo=tipo)
    plan = await plan_fills(page, fields, invoice)
    assert plan.blocked is None
    await apply_fills(page, plan.fills)
    field = next(item for item in plan.fields if item.value_name == "tipo")
    return field, await page.locator("#picked").text_content() or ""


@pytest.mark.asyncio(loop_scope="session")
async def test_rc_select_like_pick_clicks_the_factura_option(page: Page) -> None:
    """D219: an rc-select-like tipo control is a pick; Factura is clicked and recorded."""
    field, clicked = await _picked(page, _pick_form(_RC_CONTROL, _PICK_OPTIONS), "01")

    assert clicked == "Factura"
    assert field.kind == "pick"
    assert field.labels == {"01": "Factura", "03": "Boleta de Venta"}
    assert field.option == TIPO_OPTION_TEMPLATE
    assert "{tipo_label}" in (field.option or "")
    assert field.options == _PICK_OPTIONS


@pytest.mark.asyncio(loop_scope="session")
async def test_combobox_div_pick_clicks_the_boleta_option(page: Page) -> None:
    """D219: a MUI-like role=combobox div, labelled by aria-labelledby, picks Boleta de Venta for 03."""
    field, clicked = await _picked(page, _pick_form(_MUI_CONTROL, _PICK_OPTIONS), "03")

    assert clicked == "Boleta de Venta"
    assert field.labels == {"01": "Factura", "03": "Boleta de Venta"}


@pytest.mark.asyncio(loop_scope="session")
async def test_pick_without_a_matching_option_blocks_the_plan(page: Page) -> None:
    """D219: a pick whose options match no tipo blocks the plan and names the field."""
    await page.set_content(_pick_form(_RC_CONTROL, ("Nota de Credito", "Guia")))
    fields = (await read_page(page)).fields

    plan = await plan_fills(page, fields, _invoice())

    assert plan.fills == ()
    assert plan.blocked is not None
    assert plan.blocked.label == "Tipo de Documento"


@pytest.mark.asyncio(loop_scope="session")
async def test_select_tipo_fills_its_label(page: Page) -> None:
    """D219: a plain select tipo stays kind select and records the option text it chose."""
    await page.set_content(_FULL)
    fields = (await read_page(page)).fields

    plan = await plan_fills(page, fields, _invoice())

    tipo = next(item for item in plan.fields if item.value_name == "tipo")
    assert tipo.kind == "select"
    assert tipo.labels == {"01": "FACTURA ELECTRONICA", "03": "BOLETA DE VENTA"}
    assert tipo.option is None


_BUYER = """<!doctype html><html><body><form>
  <label id="adq-label" for="adq">Tipo de documento del cliente</label>
  <input id="adq" role="combobox" readonly />
  <div id="list" role="listbox" style="display:none">
    <div role="option" onclick="pick(this)">RUC</div><div role="option" onclick="pick(this)">DNI</div>
  </div>
  <label for="num">N° documento del adquirente</label><input id="num" name="num" />
  <span id="picked"></span>
</form><script>
  const list = document.getElementById("list");
  document.getElementById("adq").addEventListener("click", () => { list.style.display = "block"; });
  function pick(option) {
    document.getElementById("picked").textContent = option.textContent;
    list.style.display = "none";
  }
</script></body></html>"""


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(("code", "text"), [("6", "RUC"), ("1", "DNI")])
async def test_buyer_type_pick_and_number_are_filled(page: Page, code: str, text: str) -> None:
    """D219: a buyer-type pick clicks the option of its SUNAT code; the buyer number is typed."""
    await page.set_content(_BUYER)
    fields = (await read_page(page)).fields
    invoice = replace(_invoice(), tipo_doc_adq=code, num_doc_adq="20987654321")

    plan = await plan_fills(page, fields, invoice)
    assert plan.blocked is None
    await apply_fills(page, plan.fills)

    adq = next(item for item in plan.fields if item.value_name == "doc_adq_label")
    assert adq.kind == "pick"
    assert adq.labels == {"6": "RUC", "1": "DNI"}
    assert adq.labels[code] == text
    assert adq.option == DOC_ADQ_OPTION_TEMPLATE
    assert await page.locator("#picked").text_content() == text
    assert await page.locator("#num").input_value() == "20987654321"


@pytest.mark.asyncio(loop_scope="session")
async def test_buyer_fields_without_a_buyer_block_the_plan(page: Page) -> None:
    """D219: an invoice without a buyer and a form that asks for one blocks on the field."""
    await page.set_content(_BUYER)
    fields = (await read_page(page)).fields

    plan = await plan_fills(page, fields, _invoice())

    assert plan.fills == ()
    assert plan.blocked is not None
    assert plan.blocked.label == "Tipo de documento del cliente"


def _rc_select(control_id: str, placeholder: str, options: tuple[tuple[str, str], ...]) -> str:
    """An rc-select like the live sites' (specs/spikes/portal-generic.md): codes in a hidden
    accessibility list of two options at a time, labels in ``aria-label`` and in the visible
    items' ``title``; ArrowDown moves ``aria-activedescendant``."""
    items = "".join(
        f'<div class="x-select-item x-select-item-option" title="{label}"'
        f" onclick=\"choose('{control_id}', this)\">"
        f'<div class="x-select-item-option-content">{label}</div></div>'
        for _, label in options
    )
    return f"""
  <div class="x-select"><div class="x-select-selector">
    <span class="x-select-selection-search">
      <input id="{control_id}" role="combobox" readonly
        aria-controls="{control_id}_list" aria-expanded="false" />
    </span>
    <span class="x-select-selection-placeholder">{placeholder}</span>
  </div></div>
  <div id="{control_id}_list" role="listbox" style="height:0;width:0;overflow:hidden"></div>
  <div id="{control_id}_popup" style="display:none">{items}</div>
  <script>rcSelect("{control_id}", {[list(option) for option in options]});</script>"""


_RC_SCRIPT = """<script>
  const selects = {};
  function render(id) {
    const s = selects[id];
    const list = document.getElementById(id + "_list");
    list.innerHTML = "";
    for (const i of [s.active, (s.active + 1) % s.options.length]) {
      const option = document.createElement("div");
      option.setAttribute("role", "option");
      option.id = id + "_list_" + i;
      option.setAttribute("aria-label", s.options[i][1]);
      option.textContent = s.options[i][0];
      list.appendChild(option);
    }
    document.getElementById(id).setAttribute("aria-activedescendant", id + "_list_" + s.active);
  }
  function show(id, open) {
    const input = document.getElementById(id);
    input.setAttribute("aria-expanded", String(open));
    document.getElementById(id + "_popup").style.display = open ? "block" : "none";
    if (open) { selects[id].active = 0; render(id); } else { input.removeAttribute("aria-activedescendant"); }
  }
  function rcSelect(id, options) {
    selects[id] = {options: options, active: 0};
    const input = document.getElementById(id);
    input.addEventListener("click", () => show(id, input.getAttribute("aria-expanded") !== "true"));
    input.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown") {
        selects[id].active = (selects[id].active + 1) % options.length;
        render(id);
      }
      if (event.key === "Escape") { show(id, false); }
    });
  }
  function choose(id, item) {
    document.getElementById("picked").textContent += id + "=" + item.title + ";";
    show(id, false);
  }
</script>"""
_RC_TIPOS = (("01", "Factura"), ("03", "Boleta de Venta"), ("07", "Nota de Crédito"))
_RC_BUYER_TYPES = (("-", "SIN DOCUMENTO"), ("1", "DNI"), ("6", "RUC"))


_BUYER_NUMBER = '<label for="num">N° documento del adquirente</label><input id="num" name="num" />'


def _rc_form(*selects: str) -> str:
    """A form with the core fields and the given rc-selects, unlabelled as on apisunat."""
    return (
        f"<!doctype html><html><body>{_RC_SCRIPT}<form>{_CORE}{''.join(selects)}"
        '<span id="picked"></span></form></body></html>'
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_rc_select_reads_labels_from_the_active_option_and_picks_by_title(page: Page) -> None:
    """D219: an rc-select with codes in its role=option list is read by aria-label, picked by title."""
    await page.set_content(_rc_form(_rc_select("buscar_doc_type", "Tipo de documento", _RC_TIPOS)))
    fields = (await read_page(page)).fields

    plan = await plan_fills(page, fields, _invoice())
    assert plan.blocked is None
    await apply_fills(page, plan.fills)

    tipo = next(item for item in plan.fields if item.value_name == "tipo")
    assert tipo.label == "Tipo de documento"
    assert tipo.labels == {"01": "Factura", "03": "Boleta de Venta"}
    assert tipo.options == ("Factura", "Boleta de Venta", "Nota de Crédito")
    assert tipo.option == TIPO_ITEM_OPTION_TEMPLATE
    assert await page.locator("#picked").text_content() == "buscar_doc_type=Factura;"


@pytest.mark.asyncio(loop_scope="session")
async def test_two_rc_selects_each_read_only_their_own_options(page: Page) -> None:
    """D219: a tipo and a buyer-type rc-select on one page; each pick reads its own listbox."""
    html = _rc_form(
        _rc_select("buscar_doc_type", "Tipo de documento", _RC_TIPOS),
        _rc_select("buscar_adquirente_tipo_id", "RUC / DNI / Otros", _RC_BUYER_TYPES),
        _BUYER_NUMBER,
    )
    await page.set_content(html)
    fields = (await read_page(page)).fields
    invoice = replace(_invoice(), tipo_doc_adq="6", num_doc_adq="20987654321")

    plan = await plan_fills(page, fields, invoice)
    assert plan.blocked is None
    await apply_fills(page, plan.fills)

    by_value = {item.value_name: item for item in plan.fields}
    assert by_value["tipo"].labels == {"01": "Factura", "03": "Boleta de Venta"}
    assert by_value["doc_adq_label"].labels == {"6": "RUC", "1": "DNI"}
    assert by_value["doc_adq_label"].option == DOC_ADQ_ITEM_OPTION_TEMPLATE
    picked = await page.locator("#picked").text_content()
    assert picked == "buscar_doc_type=Factura;buscar_adquirente_tipo_id=RUC;"


def _calendar_form(shown_month: int, with_calendar: bool = True) -> str:
    """A form whose fecha is a read-only Ant-like date picker opening on 2026-*shown_month*."""
    picker = (
        """<div id="drop" style="display:none">
    <button type="button" class="ant-picker-header-super-prev-btn">«</button>
    <button type="button" class="ant-picker-header-prev-btn" onclick="step()">‹</button>
    <table><tbody id="days"></tbody></table>
  </div>"""
        if with_calendar
        else ""
    )
    return f"""<!doctype html><html><body><form>{_CORE}
  <label for="fecha">Fecha de Emisión</label>
  <input id="fecha" readonly placeholder="Seleccionar fecha" />
  {picker}
  <span id="steps">0</span>
</form><script>
  let month = {shown_month};
  const drop = document.getElementById("drop");
  function draw() {{
    const days = document.getElementById("days");
    days.innerHTML = "";
    const row = document.createElement("tr");
    for (let day = 1; day <= 28; day++) {{
      const cell = document.createElement("td");
      cell.title = `2026-${{String(month).padStart(2, "0")}}-${{String(day).padStart(2, "0")}}`;
      cell.textContent = day;
      cell.onclick = () => {{
        document.getElementById("fecha").value = cell.title;
        drop.style.display = "none";
      }};
      row.appendChild(cell);
    }}
    days.appendChild(row);
  }}
  let steps = 0;
  function step() {{
    month -= 1;
    steps += 1;
    document.getElementById("steps").textContent = String(steps);
    draw();
  }}
  if (drop) {{
    draw();
    document.getElementById("fecha").addEventListener("click", () => {{ drop.style.display = "block"; }});
    document.addEventListener("keydown", (event) => {{
      if (event.key === "Escape") drop.style.display = "none";
    }});
  }}
</script></body></html>"""


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(("shown_month", "steps"), [(11, "0"), (12, "1")])
async def test_read_only_date_clicks_the_invoice_day_in_its_calendar(
    page: Page, shown_month: int, steps: str
) -> None:
    """D219: a read-only fecha with an Ant-like calendar steps back to the invoice's day and clicks it."""
    await page.set_content(_calendar_form(shown_month))
    fields = (await read_page(page)).fields
    plan = await plan_fills(page, fields, _invoice())

    assert plan.blocked is None
    assert await page.locator("#steps").text_content() == "0"
    await apply_fills(page, plan.fills)

    assert await page.locator("#fecha").input_value() == "2026-11-05"
    assert await page.locator("#steps").text_content() == steps
    field = next(item for item in plan.fields if item.value_name == "fecha")
    assert (field.cell, field.prev) == (CALENDAR_CELL_TEMPLATE, CALENDAR_PREV_SELECTOR)


@pytest.mark.asyncio(loop_scope="session")
async def test_read_only_date_without_a_calendar_blocks_the_plan(page: Page) -> None:
    """D219: a read-only fecha that opens no calendar is the field the plan stops at."""
    await page.set_content(_calendar_form(11, with_calendar=False))
    fields = (await read_page(page)).fields
    plan = await plan_fills(page, fields, _invoice())

    assert plan.blocked is not None
    assert plan.blocked.selector == "#fecha"
    assert plan.fills == ()
