"""Requests to join through the real webhooks of both channels (R-K30 to R-K33)."""

import asyncio
import hashlib
import hmac
import itertools
import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from code_key import CODE_KEY
from fastapi import FastAPI
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.test_erp_receipt_users import _no_expenses
from invoicebot.api.intake_route import IntakeDeps
from invoicebot.api.telegram_webhook import WEBHOOK_HEADER
from invoicebot.channels.telegram.client import TELEGRAM_SECRETS
from invoicebot.channels.whatsapp.client import WHATSAPP_SECRETS
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, TelegramChannel
from invoicebot.erp_seams import release_receipt
from invoicebot.kernel import join_requests, store
from invoicebot.kernel.people import INVITE_PATTERN
from invoicebot.kernel.wiring import ErpWiring, ModuleDeps, ModuleFactory, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin.handler import PICK_PREFIX, tag_of
from invoicebot.pipeline.intake_config import intake_settings
from invoicebot.queue.held import HoldPolicy
from invoicebot.queue.outbox import OutboxSender
from invoicebot.secrets import SecretStore
from invoicebot.store.whatsapp_ids import Binding, bind
from invoicebot.wiring import receipts
from invoicebot.wiring.channels import CHANNEL_SECRETS, ChannelWiring
from invoicebot.wiring.telegram import TelegramBuilder
from invoicebot.wiring.whatsapp import WhatsAppBuilder

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER = "yo"
OWNER_TELEGRAM = 100000001
STRANGER = 100000077
STRANGER_NUMBER = "51900000076"
SECRET = "synthetic-value-0123456789abcdef0123456789"  # noqa: S105 - a made-up value for every fake secret
MESSAGE = "mensaje privado que no se guarda"
_IDS = itertools.count(8_000_000)


def _config(prefers: str = "telegram") -> Config:
    cfg = load_config(EXAMPLE_CONFIG)
    owner = cfg.profiles[OWNER].model_copy(
        update={"telegram_user_id": OWNER_TELEGRAM, "preferred_channel": prefers}
    )
    channels = [
        channel.model_copy(update={"enabled": True}) if isinstance(channel, TelegramChannel) else channel
        for channel in cfg.channels
    ]
    return cfg.model_copy(update={"profiles": {**cfg.profiles, OWNER: owner}, "channels": channels})


@dataclass
class _Bot:
    """Both webhooks of one wired bot, what it sends directly and what it queues."""

    pool: Pool
    erp: ErpWiring
    web: httpx.AsyncClient
    sent: list[dict[str, Any]] = field(default_factory=list)
    wirings: list[ChannelWiring] = field(default_factory=list)

    async def deliver(self) -> None:
        """Run the outbox once over the wired transports, as the app does."""
        policy = HoldPolicy(reachable={w.name: w.anytime for w in self.wirings if w.anytime is not None})
        transports = {w.name: w.transport for w in self.wirings}
        await OutboxSender(self.pool, transports, policy=policy).send_pending()

    async def telegram(
        self, sender: int = STRANGER, *, text: str = MESSAGE, photo: bool = False, **who: Any
    ) -> None:
        """Deliver one private Telegram message, a photo of no text when ``photo``."""
        number = next(_IDS)
        person = {"id": sender, "is_bot": False, "first_name": "Eva", "username": "eva_ejemplo", **who}
        message = {
            "message_id": number,
            "date": int(datetime.now(UTC).timestamp()),
            "chat": {"id": sender, "type": "private"},
            "from": person,
            **({"photo": [{"file_id": "synthetic_photo", "file_size": 1024}]} if photo else {"text": text}),
        }
        await self._telegram_update({"update_id": number, "message": message})

    async def press(self, button_id: str, sender: int = OWNER_TELEGRAM) -> None:
        """The owner, or ``sender``, presses a button on Telegram."""
        number = next(_IDS)
        chat = {"id": sender, "type": "private"}
        query = {
            "id": f"q{number}",
            "from": {"id": sender},
            "data": button_id,
            "message": {"message_id": number, "chat": chat},
        }
        await self._telegram_update({"update_id": number, "callback_query": query})

    async def whatsapp(
        self,
        *,
        number: str | None = STRANGER_NUMBER,
        user_id: str | None = None,
        kind: str = "text",
        name: str = "Eva Ejemplo",
        text: str = MESSAGE,
        message_id: str | None = None,
    ) -> None:
        """Deliver one WhatsApp message; the same ``message_id`` twice is a Meta redelivery."""
        sender = {"from": number, "from_user_id": user_id}
        message = {
            "id": message_id or f"wamid.join{next(_IDS)}",
            "timestamp": str(int(datetime.now(UTC).timestamp())),
            "type": kind,
            "text": {"body": text},
            **{key: value for key, value in sender.items() if value is not None},
            **({"image": {"id": f"media{next(_IDS)}", "mime_type": "image/jpeg"}} if kind == "image" else {}),
        }
        contact = {"profile": {"name": name}, "wa_id": number, "user_id": user_id}
        value = {"contacts": [contact], "messages": [message]}
        body = json.dumps({"entry": [{"changes": [{"field": "messages", "value": value}]}]}).encode()
        signature = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        reply = await self.web.post(
            "/webhook/whatsapp", content=body, headers={"x-hub-signature-256": signature}
        )
        assert reply.status_code == 200

    async def _telegram_update(self, update: dict[str, Any]) -> None:
        reply = await self.web.post("/webhook/telegram", json=update, headers={WEBHOOK_HEADER: SECRET})
        assert reply.status_code == 200

    async def rows(self, query: str, *args: object) -> list[Any]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(query, args)
            return await cur.fetchall()

    async def queued(self, to: str = OWNER) -> list[dict[str, Any]]:
        """The payloads queued for ``to``, oldest first."""
        return [
            row[0]
            for row in await self.rows('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', to)
        ]

    def answers(self) -> list[dict[str, Any]]:
        """The messages sent straight to a sender, not through the outbox."""
        return [body for body in self.sent if "text" in body]


async def _forget(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM whatsapp_user_ids WHERE profile_id ~ '^p-[0-9]+$'")
        # The owner's too: a module imported under two names counts update ids twice from one start.
        await conn.execute(
            "DELETE FROM messages WHERE profile_id ~ '^p-[0-9]+$' OR profile_id = %s", (OWNER,)
        )
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s OR recipient ~ '^p-'", (OWNER,))
        # What a photo from an approved person left (the receipts rig): their jobs, files and invoices.
        for table in ("jobs", "files", "events", "fetch_attempts", "pending_actions"):
            await conn.execute(
                f"DELETE FROM {table} WHERE invoice_id IN"  # noqa: S608 - fixed table names
                " (SELECT id FROM invoices WHERE profile_id ~ '^p-[0-9]+$')"
            )
        await conn.execute("DELETE FROM invoices WHERE profile_id ~ '^p-[0-9]+$'")
        for table in (
            "k_held_messages",
            "outbox",
            "k_join_requests",
            "k_join_approved",
            "k_answered_presses",
            "k_grants",
            "k_audit",
            "k_focus",
            "k_people",
        ):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names


@pytest.fixture
def erp_yaml(request: pytest.FixtureRequest) -> str:
    return str(getattr(request, "param", "enabled: [admin]\n"))


@pytest.fixture
def owner_prefers(request: pytest.FixtureRequest) -> str:
    return str(getattr(request, "param", "telegram"))


async def build_bot(
    db_pool: Pool,
    tmp_path: Path,
    erp_yaml: str,
    owner_prefers: str,
    *,
    deps: ModuleDeps | None = None,
    available: Mapping[str, ModuleFactory] | None = None,
) -> AsyncIterator[_Bot]:
    """Yield the wired bot for ``erp_yaml``, with clean kernel tables before and after."""
    await _forget(db_pool)
    cfg = _config(owner_prefers)
    (tmp_path / "erp.yaml").write_text(erp_yaml, encoding="utf-8")
    # ``receipts`` needs ``expenses`` listed (R-U2): an empty stand-in, and capture's receipt intake.
    with_receipts = "receipts" in erp_yaml
    if deps is None:
        deps = ModuleDeps(
            catalog_fake_sunat(),
            COMPANY_RUC,
            data_dir=tmp_path if with_receipts else None,
            receipt_release=release_receipt if with_receipts else None,
            receipt_intake=partial(receipts.intake, cfg) if with_receipts else None,
        )
    if available is None:
        available = {**AVAILABLE, "expenses": _no_expenses} if with_receipts else AVAILABLE
    erp = await erp_wiring(db_pool, tmp_path, cfg, available, code_key=CODE_KEY, deps=deps)
    assert erp is not None
    sent: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content or b"{}"))
        return httpx.Response(200, json={"ok": True, "result": True, "messages": [{"id": "wamid.out"}]})

    secrets = SecretStore(dict.fromkeys(TELEGRAM_SECRETS | WHATSAPP_SECRETS | CHANNEL_SECRETS, SECRET))
    intake_deps = IntakeDeps(pool=db_pool, intake=intake_settings(cfg), front_door=erp.front_door)
    senders = erp.services.db_senders
    app = FastAPI()
    wirings: list[ChannelWiring] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as out:
        for builder in (
            TelegramBuilder(
                tmp_path,
                sender_fallback=senders.resolve,
                invite_pattern=INVITE_PATTERN,
                extra_addresses=senders.telegram_ids,  # as app.py: the outbox reaches a person let in
                erp=erp,
            ),
            WhatsAppBuilder(
                tmp_path,
                sender_fallback=senders.resolve,
                extra_addresses=senders.whatsapp_numbers,
                person_exists=senders.is_db,
                erp=erp,
            ),
        ):
            wiring = builder(cfg, secrets, out, intake_deps)
            assert wiring is not None
            app.include_router(wiring.router)
            wirings.append(wiring)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bot") as web:
            yield _Bot(db_pool, erp, web, sent, wirings)
    await _forget(db_pool)


@pytest_asyncio.fixture(loop_scope="session")
async def bot(db_pool: Pool, tmp_path: Path, erp_yaml: str, owner_prefers: str) -> AsyncIterator[_Bot]:
    async for built in build_bot(db_pool, tmp_path, erp_yaml, owner_prefers):
        yield built


async def test_a_telegram_stranger_gets_one_answer_and_the_owner_one_notice(bot: _Bot) -> None:
    """R-K30, R-K31: one K-017, one AD-140 with three buttons, nothing of the message kept."""
    await bot.telegram()
    await bot.telegram()

    [answer] = bot.answers()
    assert answer["chat_id"] == STRANGER
    assert answer["text"] == bot.erp.services.registry.texts["K-017"]
    [notice] = await bot.queued()
    assert notice["rule_id"] == "AD-140"
    assert "Eva quiere usar el bot por Telegram (@eva_ejemplo)" in notice["text"]
    assert [b["title"] for b in notice["buttons"]] == ["Aprobar", "Rechazar", "Después"]
    [(stored,)] = await bot.rows("SELECT row_to_json(r)::text FROM k_join_requests r")
    assert MESSAGE not in stored
    assert await bot.rows("SELECT 1 FROM messages WHERE payload_json::text LIKE %s", f"%{MESSAGE}%") == []


@pytest.mark.parametrize(
    ("number", "user_id", "to", "contact"),
    [
        (STRANGER_NUMBER, None, ("to", STRANGER_NUMBER), f"+{STRANGER_NUMBER}"),
        (None, "PE.stranger77", ("recipient", "PE.stranger77"), "sin número ni usuario"),
    ],
    ids=["number", "user-id-only"],
)
async def test_a_whatsapp_stranger_is_answered_and_the_owner_told(
    bot: _Bot, number: str | None, user_id: str | None, to: tuple[str, str], contact: str
) -> None:
    """R-K30, E-D224: the answer goes to the number, or to the user id when there is none."""
    await bot.whatsapp(number=number, user_id=user_id)
    await bot.whatsapp(number=number, user_id=user_id)

    [answer] = [body for body in bot.sent if body.get("type") == "text"]
    assert answer[to[0]] == to[1]
    [notice] = await bot.queued()
    assert f"Eva Ejemplo quiere usar el bot por WhatsApp ({contact})" in notice["text"]


async def test_reactions_and_bots_are_not_requests(bot: _Bot) -> None:
    """R-K30: only a person writing asks to join."""
    await bot.whatsapp(kind="reaction")
    await bot.telegram(is_bot=True)

    assert await bot.rows("SELECT 1 FROM k_join_requests") == []
    assert bot.sent == []


@pytest.mark.parametrize("erp_yaml", ["enabled: [admin]\njoin_requests: {max_pending: 1}\n"], indirect=True)
async def test_over_the_pending_limit_a_stranger_is_ignored_until_one_expires(bot: _Bot) -> None:
    """R-K32: no answer and no notice over the limit; an expired request makes room."""
    await bot.telegram()
    await bot.telegram(STRANGER + 1)
    assert (len(bot.answers()), len(await bot.queued())) == (1, 1)

    async with bot.pool.connection() as conn:
        await conn.execute(
            "UPDATE k_join_requests SET created_at = now() - interval '8 days', expires_at = now()"
        )
    await bot.telegram(STRANGER + 1)

    assert (len(bot.answers()), len(await bot.queued())) == (2, 2)
    assert len(await bot.rows("SELECT 1 FROM k_join_requests")) == 1


@pytest.mark.parametrize("erp_yaml", ["enabled: [admin]\njoin_requests: {max_per_day: 1}\n"], indirect=True)
async def test_over_the_daily_limit_a_stranger_is_ignored(bot: _Bot) -> None:
    """R-K32."""
    await bot.telegram()
    await bot.telegram(STRANGER + 1)

    assert len(bot.answers()) == 1


@pytest.mark.parametrize("erp_yaml", ["enabled: [admin]\njoin_requests: {max_per_day: 1}\n"], indirect=True)
async def test_an_approved_request_stays_in_the_daily_limit_for_24_hours(bot: _Bot) -> None:
    """R-K32: approving does not make room; a day later it does, and the time is erased."""
    await bot.telegram()
    await _let_in(bot)
    assert await bot.rows("SELECT 1 FROM k_join_requests") == []

    await bot.telegram(STRANGER + 1)

    assert await bot.rows("SELECT 1 FROM k_join_requests") == []
    assert len(await bot.rows("SELECT 1 FROM k_join_approved")) == 1

    async with bot.pool.connection() as conn:
        await conn.execute("UPDATE k_join_approved SET created_at = now() - interval '25 hours'")
    await bot.telegram(STRANGER + 1)

    assert len(await bot.rows("SELECT 1 FROM k_join_requests")) == 1
    assert await bot.rows("SELECT 1 FROM k_join_approved") == []


@pytest.mark.parametrize("erp_yaml", ["enabled: [catalog]\n"], indirect=True)
async def test_without_the_admin_module_a_stranger_is_ignored(bot: _Bot) -> None:
    """R-K30: nobody could decide, so nothing is answered or stored."""
    await bot.telegram()
    await bot.whatsapp()

    assert bot.sent == []
    assert await bot.rows("SELECT 1 FROM k_join_requests") == []


async def _buttons(bot: _Bot) -> dict[str, str]:
    """The owner notice's button ids by title."""
    [notice] = [p for p in await bot.queued() if p["rule_id"] == "AD-140"]
    return {button["title"]: button["id"] for button in notice["buttons"]}


async def _let_in(bot: _Bot) -> None:
    """The owner approves, picks Ventas and finishes."""
    await bot.press((await _buttons(bot))["Aprobar"])
    await bot.press("ad_choose_ventas")
    await bot.press("ad_done")


async def test_approving_asks_the_areas_then_adds_and_welcomes_the_person(bot: _Bot) -> None:
    """R-K33: the person exists with the chosen area, is welcomed, and the request is gone."""
    await bot.telegram()

    await _let_in(bot)

    [(profile_id, name)] = await bot.rows(
        "SELECT profile_id, display_name FROM k_people WHERE telegram_user_id = %s", STRANGER
    )
    assert name == "Eva"
    assert await bot.rows("SELECT area FROM k_grants WHERE profile_id = %s", profile_id) == [("ventas",)]
    assert [p["rule_id"] for p in await bot.queued(profile_id)] == ["K-008"]
    assert (await bot.queued())[-1]["rule_id"] == "AD-017"
    assert await bot.rows("SELECT 1 FROM k_join_requests") == []
    assert bot.erp.services.db_senders.resolve("telegram", str(STRANGER)) == profile_id


@pytest.mark.parametrize("number", [STRANGER_NUMBER, None], ids=["number", "user-id-only"])
async def test_an_approved_whatsapp_sender_is_known_from_then_on(bot: _Bot, number: str | None) -> None:
    """R-K33, E-D214: the next message reaches the bot as that person and asks nothing again."""
    user_id = "PE.stranger78"
    await bot.whatsapp(number=number, user_id=user_id)
    await _let_in(bot)
    [(profile_id,)] = await bot.rows("SELECT profile_id FROM k_people WHERE display_name = 'Eva Ejemplo'")

    await bot.whatsapp(number=number, user_id=user_id)

    assert [p["rule_id"] for p in await bot.queued(profile_id)] == ["K-008", "K-009"]
    assert await bot.rows("SELECT channel FROM channel_windows WHERE recipient = %s", profile_id) == [
        ("whatsapp",)
    ]


async def test_a_sender_without_a_name_is_asked_one(bot: _Bot) -> None:
    """R-K33: the name is asked only when the channel gave none."""
    await bot.telegram(first_name="", username="")
    await bot.press((await _buttons(bot))["Aprobar"])
    assert (await bot.queued())[-1]["rule_id"] == "AD-008"

    await bot.telegram(OWNER_TELEGRAM, text="Eva Nueva", first_name="Dueño")
    await bot.press("ad_choose_ventas")
    await bot.press("ad_done")

    assert await bot.rows("SELECT 1 FROM k_people WHERE display_name = 'Eva Nueva'") != []


async def test_rejecting_erases_the_sender_and_never_asks_again(bot: _Bot) -> None:
    """R-K33: no name or address left, the sender told nothing more, and no second notice."""
    await bot.telegram()
    buttons = await _buttons(bot)

    await bot.press(buttons["Rechazar"])
    await bot.telegram()
    await bot.press(buttons["Aprobar"])

    assert [p["rule_id"] for p in await bot.queued()] == ["AD-140", "AD-141", "AD-142"]
    assert len(bot.answers()) == 1
    stored = await bot.rows("SELECT telegram_user_id, name, contact FROM k_join_requests")
    assert stored == [(None, None, None)]
    assert await bot.rows("SELECT 1 FROM k_people WHERE source = 'db'") == []


async def test_a_removed_person_may_ask_to_join_again(bot: _Bot) -> None:
    """R-K34: removal forgets an old rejection of their address, so writing asks the owner anew."""
    await bot.telegram()
    await bot.press((await _buttons(bot))["Rechazar"])
    async with bot.pool.connection() as conn:
        person = await store.add_db_person(conn, "Eva", telegram_user_id=STRANGER, now=datetime.now(UTC))
    bot.erp.services.db_senders.add(person)
    tag = tag_of(person.profile_id)
    for button_id in (f"{PICK_PREFIX}{tag}", f"ad_rm_{tag}", f"ad_rmok_{tag}"):
        await bot.press(button_id)

    await bot.telegram()

    assert len(bot.answers()) == 2
    assert bot.answers()[-1]["text"] == bot.erp.services.registry.texts["K-017"]
    assert [p["rule_id"] for p in await bot.queued()].count("AD-140") == 2


async def test_an_expired_request_cannot_be_approved(bot: _Bot) -> None:
    """R-K32, R-K33: a late press says so and adds nobody."""
    await bot.telegram()
    async with bot.pool.connection() as conn:
        await conn.execute("UPDATE k_join_requests SET expires_at = now()")

    await bot.press((await _buttons(bot))["Aprobar"])

    assert (await bot.queued())[-1]["rule_id"] == "AD-142"


async def test_a_sender_with_no_usable_address_is_ignored(bot: _Bot) -> None:
    """R-K30: no request, answer or notice when the number is too short and there is no user id."""
    await bot.whatsapp(number="6831234")

    assert await bot.rows("SELECT 1 FROM k_join_requests") == []
    assert await bot.queued() == []
    assert bot.sent == []


@pytest.mark.parametrize("number", [STRANGER_NUMBER, None], ids=["number", "user-id-only"])
async def test_an_address_taken_since_the_request_adds_nobody_else(bot: _Bot, number: str | None) -> None:
    """R-K33: someone invited between the request and "Aprobar" is not added a second time."""
    user_id = "PE.stranger79"
    await bot.whatsapp(number=number, user_id=user_id)
    async with bot.pool.connection() as conn:
        now = await store.db_now(conn)
        person = await store.add_db_person(
            conn, "Eva Invitada", telegram_user_id=None, whatsapp=number or "51900000079", now=now
        )
        await bind(conn, Binding(user_id, person.profile_id, number))

    await _let_in(bot)

    assert await bot.rows("SELECT profile_id FROM k_people WHERE source = 'db'") == [(person.profile_id,)]
    assert await bot.rows("SELECT profile_id FROM whatsapp_user_ids WHERE user_id = %s", user_id) == [
        (person.profile_id,)
    ]
    assert await bot.rows("SELECT 1 FROM k_join_requests") == []


async def test_the_daily_task_erases_an_expired_request(bot: _Bot) -> None:
    """E-D225: the name goes at expiry even when no other stranger writes."""
    await bot.telegram()
    async with bot.pool.connection() as conn:
        await conn.execute("UPDATE k_join_requests SET expires_at = now()")
    [task] = [task for task in bot.erp.daily_tasks if task.key == "erp_admin_join_expiry"]

    await task.run()

    assert await bot.rows("SELECT 1 FROM k_join_requests") == []


@pytest.mark.parametrize(
    ("learned_with", "requests"), [(None, 0), ("51900000080", 1)], ids=["code-linked", "number-gone"]
)
async def test_a_bound_user_id_asks_only_once_its_number_is_nobodys(
    bot: _Bot, learned_with: str | None, requests: int
) -> None:
    """R-K30, E-D214: a code-linked id stays someone's; a learned one lapses with its number."""
    async with bot.pool.connection() as conn:
        await bind(conn, Binding("PE.stranger80", "p-999", learned_with))

    await bot.whatsapp(number=None, user_id="PE.stranger80")

    assert len(await bot.rows("SELECT 1 FROM k_join_requests")) == requests


@pytest.mark.parametrize("owner_prefers", ["whatsapp"], indirect=True)
async def test_the_owner_notice_outside_the_window_moves_to_telegram_unpaid(bot: _Bot) -> None:
    """E-D220, R-K30: AD-140 for a closed WhatsApp window goes to the owner's Telegram."""
    await bot.telegram()

    await bot.deliver()

    assert [body for body in bot.sent if body.get("type") == "template"] == []
    [to_owner] = [body for body in bot.sent if body.get("chat_id") == OWNER_TELEGRAM]
    assert "quiere usar el bot" in to_owner["text"]
    assert await bot.rows('SELECT channel FROM outbox WHERE "to" = %s', OWNER) == [("telegram",)]


async def test_a_late_welcome_on_whatsapp_is_held_unpaid(bot: _Bot) -> None:
    """E-D220, R-K33: approved over 24 hours later, the welcome waits for the person to write."""
    await bot.whatsapp()
    await bot.rows("UPDATE k_join_requests SET created_at = now() - interval '2 days' RETURNING 1")
    await _let_in(bot)

    await bot.deliver()

    assert [body for body in bot.sent if body.get("type") == "template"] == []
    [(person,)] = await bot.rows("SELECT profile_id FROM k_people WHERE whatsapp = %s", STRANGER_NUMBER)
    assert await bot.rows("SELECT profile_id FROM k_held_messages WHERE released_at IS NULL") == [(person,)]


@pytest.mark.parametrize("decision", ["reject", "expire"])
async def test_a_held_notice_goes_with_its_request(bot: _Bot, decision: str) -> None:
    """R-K32, R-K33: the held copy of AD-140, with the sender's name, does not outlive the request."""
    await bot.telegram()
    await bot.rows(
        "INSERT INTO k_held_messages (outbox_id, profile_id, body, buttons, rule_id) "
        "SELECT id, \"to\", payload_json->>'text', payload_json->'buttons', 'AD-140' FROM outbox "
        "RETURNING 1"
    )
    async with bot.pool.connection() as conn:
        [(request_id,)] = await bot.rows("SELECT id FROM k_join_requests")
        await join_requests.purge_expired(conn)
        assert len(await bot.rows("SELECT 1 FROM k_held_messages")) == 1
        if decision == "reject":
            await join_requests.reject(conn, request_id, OWNER)
        else:
            await conn.execute("UPDATE k_join_requests SET expires_at = now()")
            await join_requests.purge_expired(conn)

    assert await bot.rows("SELECT 1 FROM k_held_messages") == []


HELPER = 100000055


async def _wait(bot: _Bot, count: int) -> None:
    """``count`` open requests, "Persona 1" the oldest."""
    async with bot.pool.connection() as conn:
        for number in range(1, count + 1):
            await conn.execute(
                "INSERT INTO k_join_requests "
                "(channel, sender_keys, telegram_user_id, name, contact, created_at, expires_at) "
                "VALUES ('telegram', %s, %s, %s, '', now() - make_interval(mins => %s), "
                "now() + interval '1 day')",
                ([f"key-{number}"], STRANGER + number, f"Persona {number}", count - number + 1),
            )


async def _person(bot: _Bot, *areas: str) -> str:
    """A database person on Telegram holding ``areas``."""
    async with bot.pool.connection() as conn:
        person = await store.add_db_person(conn, "Ayuda", telegram_user_id=HELPER, now=datetime.now(UTC))
        for area in areas:
            await store.grant(conn, person.profile_id, area, OWNER, datetime.now(UTC))
    bot.erp.services.db_senders.add(person)
    return person.profile_id


async def _last(bot: _Bot, to: str = OWNER) -> dict[str, Any]:
    return (await bot.queued(to))[-1]


def _titles(message: dict[str, Any]) -> list[str]:
    return [button["title"] for button in message["buttons"]]


async def test_personas_offers_the_requests_only_while_one_waits(bot: _Bot) -> None:
    """R-K33: no button with nobody waiting; with two, it says 2 and lists the oldest first."""
    await bot.press("ad_people")
    assert _titles(await _last(bot)) == ["Invitar", "Volver", "Salir"]

    await _wait(bot, 2)
    await bot.press("ad_people")
    assert _titles(await _last(bot)) == ["Invitar", "Solicitudes (2)", "Volver", "Salir"]

    await bot.press("ad_jlist")
    listed = await _last(bot)
    assert listed["rule_id"] == "AD-169"
    assert _titles(listed) == ["Persona 1", "Persona 2", "Volver"]


async def test_a_listed_request_opens_its_card_and_can_be_approved(bot: _Bot) -> None:
    """R-K33: the row sends the notice's card, and "Aprobar" lets the person in."""
    await bot.telegram()
    await bot.press("ad_jlist")
    row = (await _last(bot))["buttons"][0]

    await bot.press(row["id"])
    card = await _last(bot)
    assert card["rule_id"] == "AD-140"
    assert _titles(card) == ["Aprobar", "Rechazar", "Después"]
    await bot.press(card["buttons"][0]["id"])
    await bot.press("ad_choose_ventas")
    await bot.press("ad_done")

    assert await bot.rows("SELECT 1 FROM k_people WHERE telegram_user_id = %s", STRANGER) != []


async def test_a_row_of_an_answered_request_says_so(bot: _Bot) -> None:
    """R-K33: rejected after the list was shown, so its row answers AD-142."""
    await bot.telegram()
    buttons = await _buttons(bot)
    await bot.press("ad_jlist")
    row = (await _last(bot))["buttons"][0]
    await bot.press(buttons["Rechazar"])

    await bot.press(row["id"])

    assert (await _last(bot))["rule_id"] == "AD-142"


async def test_a_long_list_shows_nine_and_counts_the_rest(bot: _Bot) -> None:
    """R-K16, R-K33, R-K46: 12 requests are 9 rows, "y 3 más" and "Volver" last."""
    await _wait(bot, 12)

    await bot.press("ad_jlist")

    listed = await _last(bot)
    assert _titles(listed) == [f"Persona {number}" for number in range(1, 10)] + ["Volver"]
    assert "y 3 más" in listed["text"]


@pytest.mark.parametrize("areas", [("admin",), ("ventas",)], ids=["admin", "no-admin"])
async def test_only_an_admin_sees_and_decides_the_requests(bot: _Bot, areas: tuple[str, ...]) -> None:
    """R-K33: an admin who is not the owner does both; anyone else gets neither."""
    await bot.telegram()
    request = (await _buttons(bot))["Rechazar"]
    helper = await _person(bot, *areas)

    await bot.press("ad_jlist", HELPER)
    listed = [message["rule_id"] for message in await bot.queued(helper)]
    await bot.press(request, HELPER)

    allowed = "admin" in areas
    assert ("AD-169" in listed) is allowed
    rejected = await bot.rows("SELECT 1 FROM k_join_requests WHERE rejected_at IS NOT NULL")
    assert (rejected != []) is allowed


async def test_an_unknown_telegram_press_is_alerted_and_files_nothing(bot: _Bot) -> None:
    """R-K35: someone who lost access gets K-020 on the press, and no request to join."""
    await bot.press("ad_view", sender=STRANGER)

    [alert] = bot.sent
    assert alert["text"] == bot.erp.services.registry.texts["K-020"]
    assert alert["show_alert"] is True
    assert await bot.rows("SELECT 1 FROM k_join_requests") == []
    assert await bot.queued() == []


@pytest.mark.parametrize("kind", ["interactive", "button"])
async def test_an_unknown_whatsapp_press_is_answered_and_files_nothing(bot: _Bot, kind: str) -> None:
    """R-K35: one text, and no request to join."""
    await bot.whatsapp(kind=kind)

    [answer] = bot.answers()
    assert answer["text"]["body"] == bot.erp.services.registry.texts["K-020"]
    assert answer["to"] == STRANGER_NUMBER
    assert await bot.rows("SELECT 1 FROM k_join_requests") == []
    assert await bot.queued() == []


async def test_a_redelivered_whatsapp_press_is_answered_once(bot: _Bot) -> None:
    """R-K35: Meta sends the same message id again; the unknown presser gets one text, a new press another."""
    await bot.whatsapp(kind="interactive", message_id="wamid.press1")
    await bot.whatsapp(kind="interactive", message_id="wamid.press1")
    assert len(bot.answers()) == 1

    await bot.whatsapp(kind="interactive", message_id="wamid.press2")
    assert len(bot.answers()) == 2


async def test_an_answered_press_is_forgotten_after_a_day(bot: _Bot) -> None:
    """R-K35: the daily purge erases the ids of presses over 24 hours old, and keeps a fresh one."""
    async with bot.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_answered_presses (press_key, created_at) VALUES"
            " ('old', now() - interval '25 hours'), ('fresh', now())"
        )
        await join_requests.purge_expired(conn)
    assert await bot.rows("SELECT press_key FROM k_answered_presses") == [("fresh",)]


async def test_a_sender_whose_request_expired_may_ask_again_before_the_purge(bot: _Bot) -> None:
    """R-K30: an expired request not yet erased does not silence its sender."""
    await bot.telegram()
    async with bot.pool.connection() as conn:
        await conn.execute("UPDATE k_join_requests SET expires_at = now()")
    await bot.telegram()

    assert len(bot.answers()) == 2
    assert len(await bot.rows("SELECT 1 FROM k_join_requests")) == 1
    assert len(await bot.queued()) == 2


async def test_two_first_messages_of_one_sender_file_one_request(bot: _Bot) -> None:
    """R-K30: the check repeated under the lock keeps one request per sender."""
    async with asyncio.TaskGroup() as group:
        group.create_task(bot.telegram())
        group.create_task(bot.telegram())

    assert len(bot.answers()) == 1
    assert len(await bot.rows("SELECT 1 FROM k_join_requests")) == 1


@pytest.mark.parametrize("erp_yaml", ["enabled: [admin]\njoin_requests: {max_per_day: 1}\n"], indirect=True)
async def test_a_sender_refused_by_a_limit_takes_no_lock(bot: _Bot) -> None:
    """R-K32: past the daily limit a burst never queues behind the global lock."""
    await bot.telegram()
    async with bot.pool.connection() as holder, holder.transaction():
        await holder.execute(join_requests._LOCK_SQL)
        async with asyncio.timeout(5):
            await bot.telegram(STRANGER + 1)
    assert len(bot.answers()) == 1


async def test_a_sender_already_asked_takes_neither_the_lock_nor_the_purge(bot: _Bot) -> None:
    """R-K30: the cheap already-asked check comes first, so a burst never waits on the global lock."""
    await bot.telegram()
    async with bot.pool.connection() as holder, holder.transaction():
        await holder.execute(join_requests._LOCK_SQL)  # another request holds the lock
        async with asyncio.timeout(5):
            await bot.telegram()  # the same sender again: answered at once, never queued behind it
    assert len(bot.answers()) == 1


@pytest.mark.parametrize("erp_yaml", ["enabled: [catalog]\n"], indirect=True)
async def test_with_the_admin_module_off_an_unknown_press_gets_nothing(bot: _Bot) -> None:
    """R-K35: only the admin module answers."""
    await bot.press("ad_view", sender=STRANGER)
    await bot.whatsapp(kind="interactive")

    assert bot.sent == []
