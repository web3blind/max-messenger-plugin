"""One-use committed-ingress authorization for a native TurnRunner source.

The authority deliberately reconstructs input and skips ingress hooks on execution.
Capture the original identity at ingress, bind it after the exact SQLite commit,
and consume that binding only from the registered TurnRunner prompt consumer.
No original event/source is reused for executing message content.
"""
from collections import OrderedDict
from dataclasses import dataclass, replace
import json
import logging

from .native_prompts import fingerprint

logger = logging.getLogger(__name__)


def encoded(source):
    return {**source.to_dict(), 'is_bot': source.is_bot}


@dataclass(frozen=True)
class Binding:
    event: object
    prompts: object
    origin: object
    authority: object
    epoch: object
    route_epoch: int
    source: dict
    provenance: dict
    route: str
    request: str
    admission: str = ''
    session: str = ''


class NativePromptAdmission:
    def __init__(self):
        self.live = True
        self.pending = OrderedDict()

    def close(self):
        self.live = False
        self.pending.clear()

    def current(self, gateway, binding):
        from gateway.session_authorities import active_authority
        a = binding.prompts.adapter
        origin = binding.origin
        authority = binding.authority
        return (self.live and active_authority(gateway) is authority
                and not authority.retiring and not authority.retired
                and authority.epoch == binding.epoch
                and authority.route_epoch(binding.route) == binding.route_epoch
                and getattr(a, '_native_prompts', None) is binding.prompts
                and binding.prompts.origins.get(id(origin.source)) is origin
                and fingerprint(origin.source) == origin.fields
                and encoded(origin.source) == binding.source
                and origin.client is a.client and origin.dispatcher is a.interactions
                and origin.profile == getattr(a, '_owner_profile', None)
                and a.gateway_runner is gateway
                and gateway._transport_owner(origin.source) is not None
                and gateway._delivery_adapter_for(origin.source) is a
                and a._source_session_key(origin.source) == binding.route)

    async def pre_dispatch(self, *, event, gateway, **kwargs):
        if not self.live or event.internal or event.source.platform.value != 'max':
            return
        try:
            self.capture(gateway, event)
        except Exception:
            # Optional button authorization must never reject a canonical input.
            logger.warning('MAX native prompt fallback: ingress binding unavailable')

    def capture(self, gateway, event):
        from gateway.session_authorities import active_authority
        from gateway.session_ingress_context import capture_provenance
        from gateway.session_ingress import executing_admission
        if executing_admission.get() or event.get_command() or not event.message_id or id(event) in self.pending:
            return
        a = gateway._delivery_adapter_for(event.source)
        prompts = getattr(a, '_native_prompts', None)
        origin = prompts.origins.get(id(event.source)) if prompts else None
        authority = active_authority(gateway)
        if (prompts is None or origin is None or origin.source is not event.source or authority is None
                or origin.message != event.message_id):
            return
        provenance = capture_provenance(gateway, event)
        if provenance is None:
            return
        request = event.message_id
        if event.edit_revision:
            request += ':edit:' + event.edit_revision
        binding = Binding(event, prompts, origin, authority, authority.epoch,
            authority.route_epoch(origin.session), encoded(event.source), provenance,
            origin.session, request)
        if not self.current(gateway, binding):
            return
        self.pending[id(event)] = binding
        prompts._admission_bridge = self
        while len(self.pending) > 512:
            self.pending.popitem(last=False)
        previous = getattr(event, '_on_commit', None)

        def committed():
            if previous is not None:
                previous()
            try:
                self.commit(gateway, binding)
            except Exception:
                self.pending.pop(id(event), None)
                logger.warning('MAX native prompt fallback: commit binding unavailable')
        event._on_commit = committed

    def commit(self, gateway, binding):
        from hermes_state_runtime import find_session_admission
        if self.pending.get(id(binding.event)) is not binding or not self.current(gateway, binding):
            return
        authority = binding.authority
        entry = gateway.session_store.lookup_by_session_key(binding.route)
        if entry is None:
            return
        sid = authority.logical_owner(entry.session_id)
        source = binding.origin.source
        principal = 'messaging:' + json.dumps([source.profile, source.platform.value,
            source.chat_id, source.thread_id, source.user_id], separators=(',', ':'))
        row = find_session_admission(authority.db, principal_id=principal,
            session_id=sid, request_id=binding.request)
        if row is None or row['status'] != 'queued':
            return
        native = row['payload'].get('native_text_v1', {})
        if (native.get('source') != binding.source or native.get('route') != binding.route
                or native.get('provenance') != binding.provenance):
            return
        self.pending[id(binding.event)] = replace(binding, admission=row['admission_id'], session=sid)

    def restore_turn(self, prompts, turn):
        """Called only after owner() verifies the exact registered native callback.

        This is not an execution hook (core intentionally does not fire those).
        The real running authority admission, live ingress lease and current
        TurnRunner jointly authorize the new source; matching fields alone cannot.
        """
        ctx = turn._ctx
        gateway = prompts.adapter.gateway_runner
        for key, binding in list(self.pending.items()):
            if binding.prompts is not prompts or not binding.admission or ctx.session_key != binding.route:
                continue
            authority = binding.authority
            live = authority.sessions.get(binding.session)
            generation = authority.executing.get(binding.session)
            stamp = live.event_stream.execution if live is not None else None
            if (live is None or generation is None or live.task is None or live.task.done()
                    or stamp != {'admission_id': binding.admission, 'authority_epoch': binding.epoch,
                                 'execution_generation': generation}):
                continue
            self.pending.pop(key)
            if (not self.current(gateway, binding) or turn._runner is not gateway
                    or ctx._status_adapter is not prompts.adapter
                    or ctx._status_chat_id != binding.origin.source.chat_id
                    or ctx.inbound_message_id != binding.origin.message
                    or not callable(ctx._run_still_current) or not ctx._run_still_current()
                    or encoded(ctx.source) != binding.source
                    or fingerprint(ctx.source) != binding.origin.fields
                    or gateway._delivery_adapter_for(ctx.source) is not prompts.adapter
                    or gateway._transport_owner(ctx.source) is None):
                return
            prompts.origins[id(ctx.source)] = replace(binding.origin,
                source=ctx.source, fields=fingerprint(ctx.source))
            while len(prompts.origins) > 512:
                prompts.origins.popitem(last=False)
            return
