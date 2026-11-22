"""Generic callback capability dispatch, deliberately independent of MAX I/O.

Adapter integration: expose one InteractionDispatcher as ``adapter.interactions``;
call ``await interactions.dispatch(payload, Binding(...))`` only after admission
ACL and canonical source routing. Extensions register from
``ctx.register_platform_handler('max', factory)`` where factory(native, adapter)
uses adapter.interactions.register(namespace, handler), and retains its cleanup.

Capture the immutable initiator before awaiting send. Issue capabilities only
when the exact sent message ID is known (send text, then attach keyboard via
edit). Never derive owner from a mutable last-sender map. Missing callback
message or host initiator means reject/native text fallback, not weaker checks.
Nonces are intentionally not persisted: after restart old buttons fail closed.
"""
from __future__ import annotations

import inspect
import math
import secrets
import threading
import time
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Mapping


class InteractionRejected(ValueError):
    """Stale, unbound or unauthorized callback; safe generic user-facing reason."""


def _required(value, field):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ValueError('Missing or invalid ' + field)
    return value


@dataclass(frozen=True)
class Binding:
    actor_id: str
    session_key: str
    chat_id: str
    message_id: str

    def __post_init__(self):
        for field in ('actor_id', 'session_key', 'chat_id', 'message_id'):
            _required(getattr(self, field), field)


def _freeze(value) -> Any:
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError('Interaction data keys must be strings')
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise ValueError('Interaction data must be plain serializable values')


@dataclass(frozen=True)
class Interaction:
    namespace: str
    action: str
    binding: Binding
    data: Mapping
    # Receipt supplied only by admitted canonical adapter callback dispatch.
    source: Any = None


class InteractionDispatcher:
    def __init__(self, *, clock=time.monotonic, max_pending: int = 1000):
        if type(max_pending) is not int or max_pending < 1:
            raise ValueError('Invalid pending interaction limit')
        self._clock = clock
        self._max_pending = max_pending
        self._handlers = {}
        self._registrations = {}
        self._pending = {}
        self._lock = threading.Lock()

    def register(self, namespace: str, handler):
        _required(namespace, 'namespace')
        if not callable(handler):
            raise ValueError('Handler must be callable')
        with self._lock:
            if namespace in self._handlers:
                raise ValueError('Namespace already registered')
            self._handlers[namespace] = handler
            registration = object()
            self._registrations[namespace] = registration
        active = True
        def unregister():
            nonlocal active
            with self._lock:
                if active and self._registrations.get(namespace) is registration:
                    self._handlers.pop(namespace)
                    self._registrations.pop(namespace)
                    self._pending = {token: entry for token, entry in self._pending.items()
                                     if entry[0].namespace != namespace}
                active = False
        return unregister

    def _prune(self):
        now = self._clock()
        self._pending = {token: entry for token, entry in self._pending.items() if entry[1] > now}

    def registration(self, namespace):
        """Lease the exact registration, even when the same callable re-registers."""
        with self._lock:
            if namespace not in self._handlers:
                raise ValueError('Unknown handler namespace')
            return self._registrations[namespace]

    def revoke(self, tokens):
        with self._lock:
            for token in tokens:
                self._pending.pop(token, None)

    def revoke_binding(self, namespace, binding):
        """Retire a card's old choices without replacing its registration lease."""
        with self._lock:
            self._pending = {token: entry for token, entry in self._pending.items()
                             if entry[0].namespace != namespace or entry[0].binding != binding}

    def issue(self, namespace: str, action: str, binding: Binding, *, data: dict | None = None, ttl: float = 300, registration=None) -> str:
        if type(ttl) not in (int, float) or not math.isfinite(ttl) or not 0 < ttl <= 3600:
            raise ValueError('TTL must be between zero and one hour')
        if not isinstance(binding, Binding):
            raise ValueError('An immutable Binding is required')
        if data is not None and not isinstance(data, dict):
            raise ValueError('Interaction data must be a dict')
        _required(action, 'action')
        interaction = Interaction(namespace, action, binding, _freeze(data if data is not None else {}))
        with self._lock:
            self._prune()
            if namespace not in self._handlers:
                raise ValueError('Unknown handler namespace')
            if len(self._pending) >= self._max_pending:
                raise ValueError('Too many pending interactions')
            if registration is not None and self._registrations[namespace] is not registration:
                raise ValueError('Handler registration replaced')
            token = 'mx:' + secrets.token_urlsafe(24)
            while token in self._pending:
                token = 'mx:' + secrets.token_urlsafe(24)
            self._pending[token] = (interaction, self._clock() + ttl)
        return token

    async def dispatch(self, payload: str, binding: Binding, *, source=None):
        with self._lock:
            self._prune()
            entry = self._pending.get(payload) if isinstance(payload, str) else None
            interaction = entry[0] if entry else None
            if interaction is None or not isinstance(binding, Binding) or interaction.binding != binding:
                raise InteractionRejected('Interaction unavailable or unauthorized')
            handler = self._handlers.get(interaction.namespace)
            if handler is None:
                raise InteractionRejected('Interaction unavailable or unauthorized')
            # Consume atomically before awaiting: races, cancellation and handler errors
            # cannot replay a side effect. A failed action needs a newly issued button.
            del self._pending[payload]
        result = handler(replace(interaction, source=source))
        return await result if inspect.isawaitable(result) else result
