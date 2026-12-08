"""A person talking to the admin module over the front door, for the Mensajes and Ajustes tests."""

import itertools
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage, OutboundMessage, SenderRole
from invoicebot.channels.fake import FakeChannel
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.queue.outbox import OutboxSender

type Channel = Literal["telegram", "whatsapp"]
type Pool = AsyncConnectionPool[AsyncConnection[Any]]

OWNER = "yo"
_NEXT_ID = itertools.count(1)


@dataclass
class Chat:
    """The owner talking to the admin module on one channel."""

    pool: Pool
    front_door: FrontDoor
    channel: Channel
    person: str = OWNER
    fake: FakeChannel = field(default_factory=FakeChannel)
    #: Overrides the role ``person`` would have.
    role: SenderRole | None = None

    async def send(self, text: str = "", button_id: str | None = None) -> list[OutboundMessage]:
        """Deliver one message and return what it answered, in order."""
        msg = InboundMessage(
            channel=self.channel,
            external_id=f"msgs-{next(_NEXT_ID)}",
            profile_id=self.person,
            sender_role=self.role or ("owner" if self.person == OWNER else "sender"),
            text=text,
            button_id=button_id,
            received_at=datetime.now(UTC),
        )
        before = len(self.fake.sent)
        async with self.pool.connection() as conn:
            assert await self.front_door(conn, msg)
        await OutboxSender(self.pool, {self.channel: self.fake.transport()}).send_pending()
        return self.fake.sent[before:]

    async def settle(self) -> None:
        """Wait for the work the messages left for after their commit."""
        assert self.front_door.after is not None
        await self.front_door.after.settle()

    async def press(self, reply: OutboundMessage, title: str) -> list[OutboundMessage]:
        """Press the button of ``reply`` titled ``title``."""
        [button] = [b for b in reply.buttons if b.title == title]
        return await self.send(button_id=button.id)

    async def mensajes(self) -> OutboundMessage:
        """Open /admin, then Mensajes, and return its home."""
        [menu] = await self.send("/admin")
        [home] = await self.press(menu, "Mensajes")
        assert home.rule_id == "AD-039"
        return home


def titles(reply: OutboundMessage) -> list[str]:
    return [b.title for b in reply.buttons]
