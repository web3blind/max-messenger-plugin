"""Owner-command MAX-only replacement. No subscription writes or background turn cancellation."""
import asyncio
import json
from pathlib import Path

from gateway.config import Platform, load_gateway_config
from gateway.platform_registry import platform_registry
from gateway.platforms.helpers import carry_inbound_dedup
from .connect_store import ConnectDenied
from .initmax import owner_scope, probe_endpoint
from .comment_watch import subscription_events
from .runtime_cleanup import join_cleanup, complete_cleanup


class RuntimeBusy(ConnectDenied):
    pass


class RuntimeReplacementFailed(ConnectDenied):
    pass


def _quiet(adapter):
    for name in ('_active_sessions','_pending_messages','_pending_text_batches',
                 '_pending_text_batch_tasks','_text_debounce','_media_readers'):
        if getattr(adapter,name,None):
            raise RuntimeBusy('MAX has active or queued work')
    for name in ('_session_tasks','_background_tasks'):
        tasks=getattr(adapter,name,())
        if isinstance(tasks,dict):tasks=tasks.values()
        if any(not task.done() for task in tasks):
            raise RuntimeBusy('MAX has active tasks')
    queue=getattr(adapter,'queue',None)
    if queue is not None and queue.counts.get('started',0):
        raise RuntimeBusy('MAX receipt is executing')


def _guard(gateway, origin, old, entry, check):
    check()
    if getattr(gateway,'_draining',False) or getattr(gateway,'_running',True) is False:
        raise ConnectDenied('Gateway is stopping')
    if platform_registry.get('max') is not entry:
        raise ConnectDenied('MAX registration changed')
    pending=getattr(gateway,'_failed_platforms',None) or {}
    secondary=(getattr(gateway,'_profile_failed_platforms',None) or {}).get(origin.profile,{})
    if Platform('max') in pending or Platform('max') in secondary:
        raise RuntimeBusy('MAX recovery already in progress')
    if gateway._adapters_for_profile(origin.profile).get(Platform('max')) is not old:
        raise ConnectDenied('MAX predecessor changed')


def _wire(gateway, origin, mapping, candidate):
    if mapping is gateway.adapters:
        gateway._wire_adapter_handlers(candidate)
    else:
        gateway._configure_profile_adapter(candidate,origin.profile,Platform('max'))
    gateway._sync_voice_mode_state_to_adapter(candidate)
    gateway._bind_voice_input_callback(candidate)


def _check_comment_policy(old, candidate):
    from .comment_threads import comment_authorized
    for post in getattr(candidate.settings, 'comment_chats', ()):
        # The candidate has not been published. Only the current live adapter's
        # real callback can establish unchanged native access before teardown.
        try:
            authorized = any(comment_authorized(old,post,actor) for actor in post.allowed_users)
        except Exception:
            raise ConnectDenied('MAX comment owner verification unavailable') from None
        if not authorized:
            raise ConnectDenied('MAX comment post has no independently authorized owner')


async def _prepare(gateway, origin, old, mapping, guard):
    state_path=Path(origin.home)/'max-platform/initmax.json'
    if state_path.is_symlink():raise ConnectDenied('Unsafe setup state')
    state=json.loads(state_path.read_text())
    config=load_gateway_config().platforms[Platform('max')]
    if not config.enabled:raise ConnectDenied('MAX is disabled')
    candidate=gateway._create_adapter(Platform('max'),config)
    if candidate is None:raise ConnectDenied('MAX factory unavailable')
    try:
        if (candidate is old or candidate.state_dir.resolve()!=old.state_dir.resolve() or
                candidate.settings.token!=old.settings.token or candidate.settings.transport!='webhook' or
                candidate.settings.webhook_secret!=state['secret'] or config.extra.get('webhook_path')!=state['path'] or
                config.extra.get('webhook_public_url')!=state['public'] or state.get('phase')!='confirmed'):
            raise ConnectDenied('MAX replacement ownership/configuration changed')
        _wire(gateway,origin,mapping,candidate)
        prepared=await asyncio.wait_for(candidate._prepare_connection(),15)
        guard()
        if prepared[0].get('user_id')!=state['bot']:
            raise ConnectDenied('MAX bot changed')
        rows=(await candidate.client.request('GET','/subscriptions')).get('subscriptions',[])
        guard()
        url=state['public']+state['path']
        if len(rows)!=1 or rows[0].get('url')!=url or set(rows[0].get('update_types',[]))!=set(subscription_events(candidate.settings)):
            raise ConnectDenied('Existing MAX subscription not confirmed')
        if old._running and old.webhook is not None:
            await probe_endpoint(url)
            guard()
        _check_comment_policy(old,candidate)
        return candidate,prepared
    except BaseException:
        await complete_cleanup(candidate.disconnect())
        raise


async def _connect_candidate(candidate, prepared, guard):
    success=await asyncio.wait_for(candidate.connect(is_reconnect=True,prepared=prepared,
        start_drain=False,check=guard),20)
    guard()
    if not success or not candidate._running or candidate.client is None or candidate.webhook is None:
        raise RuntimeReplacementFailed('MAX candidate not ready')
    await probe_endpoint(candidate.config.extra['webhook_public_url']+candidate.config.extra['webhook_path'])
    guard()


def _publish(gateway, mapping, candidate, published):
    carry_inbound_dedup(mapping[Platform('max')],candidate)
    mapping[Platform('max')]=candidate
    published(candidate)
    # Intake was durable but paused until the gateway could route to the new owner.
    candidate._tasks.append(asyncio.create_task(candidate._drain()))
    key=getattr(candidate,'_runtime_status_platform_key','max')
    gateway._update_platform_runtime_status(key,platform_state='connected',error_code=None,
        error_message=None,needs_attention=False,retrying_since=None)


async def _switch(gateway, origin, old, mapping, candidate, prepared, guard, published):
    held=[]
    stopped=False
    try:
        async with old._lifecycle_lock:
            guard()
            _quiet(old)
            # Queue admission remains live; only dispatch/outgoing requests are gated.
            locks=[getattr(old.queue,'_lock',None),getattr(old.client,'_lock',None)]
            for lock in locks:
                if lock is None:
                    continue
                if lock.locked() or getattr(lock,'_waiters',None):
                    raise RuntimeBusy('MAX transport is busy')
                await lock.acquire()
                held.append(lock)
            guard()
            _quiet(old)
            _check_comment_policy(old,candidate)
            # Once teardown starts it must finish; never detach cleanup then connect a competitor.
            _,cancelled=await join_cleanup(old._disconnect_locked())
            stopped=True
            if cancelled:
                raise asyncio.CancelledError()
            guard()
            await _connect_candidate(candidate,prepared,guard)
            _publish(gateway,mapping,candidate,published)
            return candidate
    except BaseException as original:
        if stopped and mapping.get(Platform('max')) is old:
            # A guarded restorative connect uses current code/TLS, never legacy plaintext startup.
            try:
                guard()
                await complete_cleanup(candidate.disconnect())
                await _connect_candidate(candidate,prepared,guard)
                _publish(gateway,mapping,candidate,published)
                if not isinstance(original,asyncio.CancelledError):return candidate
            except BaseException as recovery:
                if isinstance(recovery,asyncio.CancelledError):
                    raise
                raise RuntimeReplacementFailed('MAX replacement and recovery failed') from None
        raise
    finally:
        try:
            if mapping.get(Platform('max')) is not candidate:
                await complete_cleanup(candidate.disconnect())
        finally:
            for lock in reversed(held):lock.release()


async def replace_runtime(gateway, expected, check, published):
    origin,old=expected
    # A command carried by MAX must finish its own receipt/turn before teardown.
    if origin.platform=='max':
        raise RuntimeBusy('Use another trusted private home to reconnect MAX')
    with owner_scope(origin.home):
        entry=platform_registry.get('max')
        guard=lambda:_guard(gateway,origin,old,entry,check)
        guard()
        _quiet(old)
        mapping=gateway._adapters_for_profile(origin.profile)
        candidate,prepared=await _prepare(gateway,origin,old,mapping,guard)
        return await _switch(gateway,origin,old,mapping,candidate,prepared,guard,published)
