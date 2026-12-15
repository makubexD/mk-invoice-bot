# Plan: contact cards and Telegram for WhatsApp people (R-K36 to R-K40)

Brief: `backlog/claimed/1214-2105-bank-1214-2058-coordinator-people-channels.md`. Branch
`erp/people-channels-1214`. Design: `docs/mockups-people-channels.md`, with the owner's change of 2026-12-14
(E-D700): a number with a country code is used as is; a 9-digit number starting with 9 without one is proposed
as `+51` and confirmed before any access; any other card number asks for the number with its code. Typed
numbers keep R-K22 apart from that 9-digit case.

## Step 1: cards reach the module `[inline: personal data boundary]`
`SharedCard` (at most 4 phones, `+digits` or bare digits; count of cards) on `InboundMessage`, excluded from
dumps and `repr`. WhatsApp `messages[].contacts[]` (not `value.contacts[]`); Telegram `message.contact`.

## Step 2: the number step `[inline: access]`
One usable number: today's `_take_number` path. 2 or 3: AD-758 buttons, numbers kept in the focus, an index in
the button. Bare 9xxxxxxxx: confirm with the full `+51` number or "Otro país". More cards: AD-763; else AD-757.

## Step 3: link codes by channel `[inline: access]`
Migration 0058: `k_link_codes.channel` NOT NULL DEFAULT `'whatsapp'`. Take and end filter by channel. A used
`telegram` row marks a code-bound Telegram. "Vincular Telegram" needs the bot username and `roles.may_link`
only (E-D684). Redeem after a missed invite; a held Telegram answers AD-755 and keeps the code (E-D687); the
maker must still hold `admin`; senders cache last, Menú after commit.

## Step 4: the person card `[inline: user-facing]`
AD-759 channel line as its own text, link and unlink buttons (unlink only while a WhatsApp stays, and drop the
cache address), [Vincular Telegram] on AD-016, audit actions named in Historial, 10-row limit.

## Step 5: texts and docs `[inline: user-facing]`
AD-750 to AD-763 and the confirm text, AD-013 reworded, editable. Spec (R-K38, E-D700), owner question 1
decided, spec-gaps rows removed.

Tests: every flow on a Telegram and a WhatsApp payload (E-D686). Review: py-code-reviewer and
py-security-auditor (Opus).
