"""The exports module as the kernel registers it (R-E1)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from functools import partial
from operator import contains
from pathlib import Path

from invoicebot.kernel import guides
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import Media, SlowSlots
from invoicebot.kernel.live_settings import (
    EXPORTS,
    PACKING_DESIGN,
    ActionKind,
    ChoiceKind,
    LiveSection,
    NumberKind,
    Setting,
    StatusKind,
    TextKind,
    TimeKind,
)
from invoicebot.kernel.notices import admins
from invoicebot.kernel.registry import (
    AREA_TITLES,
    FileSteps,
    MenuEntry,
    Module,
    ModuleOff,
    PeriodicTask,
)
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import (
    brand,
    gate,
    handler,
    ids,
    images,
    issue_off,
    issue_setup,
    issue_task,
    mail_files,
    mail_in,
    reminders,
    sample,
    screens,
    screens_files,
)
from invoicebot.modules.exports.settings import (
    FORWARDERS_MAX_CHARS,
    SERIES_FIELDS,
    ExportsSettings,
    IssuingKind,
    exports_section,
)
from invoicebot.modules.exports.texts_es import EXPORTS as CATALOG
from invoicebot.modules.exports.way import WAY_BACK

NAME = ids.NAME


_MAIL_FILES_EVERY = timedelta(minutes=1)
#: The text id of each series setting's name (E-D610).
_SERIES_LABELS: dict[IssuingKind, str] = {"guide": "EM-556", "invoice": "EM-557", "credit_note": "EM-558"}
#: The text id of the name of each read-only row: the issuer's secrets and the issuer itself (E-D610). EM-099
#: names a missing one with the same words.
_STATUS_LABELS = {
    "sunat_certificate": "EM-560",
    "sunat_certificate_password": "EM-561",  # nosec B105 - a secret name mapped to its label id, not a password
    "sunat_sol_user": "EM-562",
    "sunat_sol_password": "EM-563",  # nosec B105 - a secret name mapped to its label id, not a password
    issue_setup.ISSUER: "EM-564",
}
#: Only the fake issuer exists until the adapter of plan step 14 (E-D610).
_REAL_ISSUER = False


def _collected_choices(words: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    return (("admin", words["EM-526"]), (ids.AREA, words["EM-527"]))


#: Each setting of the packing list's look (R-E49): field, name, and the text of each value.
_DESIGN: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "packing_font",
        "EM-570",
        (("mixed", "EM-576"), ("carlito", "EM-577"), ("arial", "EM-578"), ("times", "EM-579")),
    ),
    ("packing_text_size", "EM-571", (("small", "EM-580"), ("normal", "EM-581"), ("large", "EM-582"))),
    ("packing_logo_size", "EM-572", (("small", "EM-583"), ("medium", "EM-584"), ("normal", "EM-581"))),
    ("packing_logo_side", "EM-573", (("left", "EM-585"), ("right", "EM-586"))),
    ("packing_signature_size", "EM-574", (("small", "EM-580"), ("normal", "EM-581"), ("large", "EM-582"))),
    (
        "packing_signature_place",
        "EM-575",
        (("same", "EM-587"), ("left", "EM-585"), ("right", "EM-586"), ("up", "EM-588"), ("down", "EM-589")),
    ),
    ("packing_accent", "EM-601", (("teal", "EM-603"), ("blue", "EM-604"), ("black", "EM-605"))),
    ("packing_link", "EM-602", (("teal", "EM-603"), ("blue", "EM-604"), ("black", "EM-605"))),
    ("packing_margin", "EM-615", (("narrow", "EM-616"), ("normal", "EM-581"), ("wide", "EM-617"))),
)


def _titled(values: tuple[tuple[str, str], ...], words: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple((value, words[text_id]) for value, text_id in values)


def _design_settings(media: Media, slots: SlowSlots, data_dir: Path | None) -> tuple[Setting, ...]:
    """The group "Diseño del packing": the three pictures, their load from a folder, then the choices.

    Each picture and choice card shows a sample.
    """
    shown = None if data_dir is None else sample.of(data_dir)
    pictures = (("logo", "EM-530"), ("header", "EM-531"), ("signature", "EM-532"))
    loading = (
        ()
        if data_dir is None
        else (
            Setting(
                "exports.brand_files",
                PACKING_DESIGN,
                "EM-591",
                ActionKind("EM-599", partial(brand.load, data_dir / brand.BRAND_DIR, slots)),
            ),
        )
    )
    return (
        *(
            Setting(f"exports.{slot}", PACKING_DESIGN, label, images.kind(slot, media, slots), sample=shown)
            for slot, label in pictures
        ),
        *loading,
        *(
            Setting(
                f"exports.{field}",
                PACKING_DESIGN,
                label,
                ChoiceKind(partial(_titled, values)),
                sample=shown,
            )
            for field, label, values in _DESIGN
        ),
    )


def _live(
    erp: ErpConfig, media: Media, slots: SlowSlots, secrets_held: frozenset[str], data_dir: Path | None
) -> LiveSection[ExportsSettings]:
    time, word = TimeKind(), TextKind()
    series = TextKind(falta_if_empty=True)
    put = issue_setup.put_names(secrets_held, _REAL_ISSUER)
    items = (
        Setting("exports.load_hour", EXPORTS, "EM-184", time),
        Setting("exports.guide_gross_kg", EXPORTS, "EM-185", NumberKind(), "EM-036"),
        Setting("exports.guide_from", EXPORTS, "EM-186", time, "EM-618"),
        Setting("exports.guide_until", EXPORTS, "EM-187", time, "EM-618"),
        Setting("exports.payment_terms", EXPORTS, "EM-188", word),
        Setting("exports.incoterm", EXPORTS, "EM-189", word),
        Setting("exports.loading_port", EXPORTS, "EM-190", word),
        Setting("exports.documents_at", EXPORTS, "EM-191", time),
        Setting("exports.bl_from", EXPORTS, "EM-192", time, "EM-618"),
        Setting("exports.bl_until", EXPORTS, "EM-193", time, "EM-618"),
        Setting("exports.collected_visible_to", EXPORTS, "EM-525", ChoiceKind(_collected_choices)),
        *_design_settings(media, slots, data_dir),
        Setting("exports.forwarder_emails", EXPORTS, "EM-540", TextKind(FORWARDERS_MAX_CHARS), "EM-541"),
        Setting("exports.unverified_offers_per_day", EXPORTS, "EM-612", NumberKind(), "EM-613"),
        *(
            Setting(f"exports.{SERIES_FIELDS[kind]}", EXPORTS, label, series, "EM-559")
            for kind, label in _SERIES_LABELS.items()
        ),
        *(
            Setting(f"exports.{name}", EXPORTS, label, StatusKind(partial(contains, put, name)))
            for name, label in _STATUS_LABELS.items()
        ),
    )
    follows = catalog_api.ANEXOS_KEY
    return LiveSection(exports_section(erp), ExportsSettings.model_validate, items, follows=follows)


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the exports module.

    ``deps.issuer`` is the SUNAT doorway, None when the host builds none (R-E40); ``deps.issuing_off``
    is told to the admins once.

    Raises:
        ModuleOff: Drive or ``sales`` is missing; the others still start.
        ValueError: ``modules.exports`` holds a bad value or an unknown key.
    """
    if "sales" not in erp.enabled:
        raise ModuleOff("sales is not enabled", "needs", ("sales",))
    if deps is None or deps.folders is None or erp.operations_folder_id is None:
        raise ModuleOff("Drive is not wired")
    if deps.sheets is None:
        raise ModuleOff("Sheets is not wired")
    if deps.media is None:
        raise ModuleOff("the channels' files are not wired")
    settings = _live(erp, deps.media, deps.slots, deps.secrets_held, deps.data_dir)
    issuer = deps.issuer
    seams = screens.Seams(
        roles,
        settings,
        deps.folders,
        deps.sheets,
        erp.operations_folder_id,
        deps.media,
        deps.slots,
        deps.reader,
        deps.company_mail,
        deps.mail_sender,
        deps.company_address,
        issuer,
    )
    return Module(
        name=NAME,
        reads_date_format=True,
        area=ids.AREA,
        title=AREA_TITLES[ids.AREA],
        commands=(MenuEntry(ids.COMMAND, "EM-194"), guides.entry(guides.EXPORTS)),
        button_prefix=ids.PREFIX,
        text_steps=frozenset(screens.TABLE.steps),
        files=FileSteps(frozenset({screens_files.FILE_STEP}), lambda _focus: None, screens_files.FILE_STEP),
        handle=guides.WithGuide(handler.ExportsHandler(seams), guides.EXPORTS),
        catalog=CATALOG,
        way_back=WAY_BACK,
        settings=settings,
        guest=gate.GUEST,
        mail=mail_in.ExportsMail(settings),
        periodic=(
            PeriodicTask("gate", gate.EVERY, gate.ask),
            PeriodicTask("mail_files", _MAIL_FILES_EVERY, partial(mail_files.run, seams=seams)),
            PeriodicTask("reminders", reminders.EVERY, partial(reminders.run, settings=settings)),
            PeriodicTask(
                "issue",
                issue_task.EVERY,
                partial(issue_task.run, settings=settings, issuer=issuer, seams=seams),
            ),
            *_off_notice(roles, deps.issuing_off),
        ),
    )


def _off_notice(roles: Roles, reasons: tuple[str, ...]) -> tuple[PeriodicTask, ...]:
    if not reasons:
        return ()
    notice = issue_off.OffNotice(admins(roles.owner_profile, roles.admin_profiles), reasons, _STATUS_LABELS)
    return (PeriodicTask("issue_off", issue_task.EVERY, notice.tell),)
