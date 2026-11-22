"""Offline example of an injected mail extension; no credentials or network.

A separate mail plugin may call register_mail_extension(ctx, service). The MAX
adapter exposes interactions, wires native factories at connect(), and routes
admitted callback payloads to that dispatcher. Send render_mail() using the
adapter's HTML long-text sender; it must split without truncating anchor URLs.
Attach delete_button only after the sent message's exact mid is known.
"""
from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import Protocol
from urllib.parse import urlsplit

from hermes_max.interactive import Binding, Interaction, InteractionDispatcher


@dataclass(frozen=True)
class MailMessage:
    id: str
    owner_id: str
    subject: str
    body: str
    url: str


class MailService(Protocol):
    async def read(self, owner_id: str, mail_id: str) -> MailMessage | None: ...
    async def delete(self, owner_id: str, mail_id: str) -> None: ...


class FakeMailService:
    """Synthetic data only. Owner is part of the exact resource key."""
    def __init__(self, messages):
        self._messages = {(message.owner_id, message.id): message for message in messages}
        self.calls = []

    async def read(self, owner_id: str, mail_id: str) -> MailMessage | None:
        self.calls.append(('read', owner_id, mail_id))
        return self._messages.get((owner_id, mail_id))

    async def delete(self, owner_id: str, mail_id: str) -> None:
        self.calls.append(('delete', owner_id, mail_id))
        self._messages.pop((owner_id, mail_id), None)


def render_mail(message: MailMessage) -> str:
    """Return all content as escaped HTML; never truncate a body or a long link."""
    url = urlsplit(message.url)
    if url.scheme != 'https' or not url.hostname or url.username or url.password:
        raise ValueError('Mail link must be an HTTPS URL without credentials')
    return (f'<b>{escape(message.subject)}</b>\n\n{escape(message.body)}\n\n'
            f'<a href="{escape(message.url, quote=True)}">Open this email</a>')


def delete_button(dispatcher: InteractionDispatcher, binding: Binding, mail_id: str) -> dict:
    if not isinstance(mail_id, str) or not mail_id:
        raise ValueError('Missing mail ID')
    return {'type': 'callback', 'text': 'Delete this email',
            'payload': dispatcher.issue('example.mail', 'delete', binding, data={'mail_id': mail_id})}


def register_mail_extension(ctx, service: MailService):
    """Real host factory signature is factory(native, adapter), returning None.

    ctx.register_platform_handler itself returns None; retain dispatcher cleanup
    through ctx.on_unload instead of treating host registration as a handle.
    """
    async def handle(interaction: Interaction):
        if interaction.action != 'delete':
            raise ValueError('Unknown mail action')
        owner = interaction.binding.actor_id
        mail_id = interaction.data['mail_id']
        message = await service.read(owner, mail_id)
        if message is None or message.id != mail_id or message.owner_id != owner:
            raise ValueError('Email unavailable for this owner')
        await service.delete(owner, mail_id)
        if await service.read(owner, mail_id) is not None:
            raise RuntimeError('Email deletion could not be verified')
        return 'Email deleted (verified).'

    def factory(native, adapter):
        cleanup = adapter.interactions.register('example.mail', handle)
        ctx.on_unload(cleanup)

    ctx.register_platform_handler('max', factory)
