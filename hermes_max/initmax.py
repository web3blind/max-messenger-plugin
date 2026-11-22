"""Off-turn, owner-only, durable webhook initialization. No token/URL logging."""
import asyncio
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx
from .connectmax import ConnectMax
from .connect_store import ConnectDenied

from .comment_watch import BASE_EVENTS, subscription_events
EVENTS = list(BASE_EVENTS)


async def post_subscription(adapter, payload):
    """Dedicated no-retry client: the shared sender retries 429 even for POST."""
    from .client import Client
    client = Client(adapter.client._token, ca_file=adapter.config.extra.get('ca_file'), retries=0, timeout=10)
    try:
        return await client.request('POST', '/subscriptions', json=payload)
    finally:
        await client.close()


async def activate_webhook(adapter, secret, path, **kwargs):
    from .transport_webhook import activate_webhook as activate
    return await activate(adapter, secret, path, **kwargs)


async def replace_runtime(gateway, expected, check, published):
    from .runtime_reload import replace_runtime as replace
    return await replace(gateway, expected, check, published)


@contextmanager
def owner_scope(home):
    """Bind both paths and credentials; a home override alone is insufficient."""
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from agent.secret_scope import build_profile_secret_scope, set_secret_scope, reset_secret_scope
    home = Path(home)
    path_token = set_hermes_home_override(home)
    secret_token = None
    try:
        secret_token = set_secret_scope(build_profile_secret_scope(home), profile_home=str(home))
        yield
    finally:
        if secret_token is not None:
            reset_secret_scope(secret_token)
        reset_hermes_home_override(path_token)


def public_origin(value):
    if not isinstance(value, str) or any(ord(c) <= 32 for c in value) or '\\' in value:
        raise ConnectDenied('Invalid public origin')
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None or
            parsed.password is not None or parsed.port not in (None, 443) or
            parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise ConnectDenied('Public HTTPS origin on port 443 required')
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        if parsed.hostname.lower() == 'localhost' or '.' not in parsed.hostname:
            raise ConnectDenied('Public host required')
    else:
        if not address.is_global:
            raise ConnectDenied('Public address required')
    return value.rstrip('/')


async def probe_endpoint(url):
    host = urlsplit(url).hostname
    loop = asyncio.get_running_loop()
    addresses = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
        raise ConnectDenied('Public address required')
    # Pin the validated address; retain original TLS SNI and Host, preventing DNS rebinding.
    ip = addresses[0][4][0]
    target = urlsplit(url)
    netloc = '[' + ip + ']' if ':' in ip else ip
    pinned = 'https://' + netloc + target.path
    async with httpx.AsyncClient(trust_env=False, verify=True, follow_redirects=False, timeout=10) as client:
        response = await client.post(pinned, json={}, headers={'Host': target.netloc},
                                     extensions={'sni_hostname': host})
    if response.status_code != 401:
        raise ConnectDenied('Endpoint must reject unauthenticated POST')


def private_write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise ConnectDenied('Unsafe setup state')
    temporary = path.with_name('.initmax-' + secrets.token_hex(12))
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary.exists():
            temporary.unlink()


class InitMax:
    def __init__(self):
        self.manager = self.handle = self.entry = None
        self.closed = False
        self.locks = {}

    def bind(self, ctx, handle):
        self.manager = getattr(ctx, '_manager', None)
        self.handle = handle
        self.entry = self.manager._plugin_commands.get('initmax') if self.manager is not None else None
        unload = getattr(ctx, 'on_unload', None)
        if unload is not None:
            unload(self.close)

    def close(self):
        self.closed = True

    def active(self):
        return (not self.closed and self.handle is not None and self.handle.active and
                self.entry is not None and self.manager._plugin_commands.get('initmax') is self.entry)

    def command_fallback(self, raw_args='', **kwargs):
        return 'Инициализация MAX доступна только управляющему в проверенной личной home.'

    def authority(self, gateway, source, expected=None):
        from gateway.platforms.base import BasePlatformAdapter
        from gateway.config import Platform
        if not self.active() or source.chat_type != 'dm':
            raise ConnectDenied('Private live command required')
        origin = ConnectMax._origin(gateway, source)
        from hermes_constants import hermes_home_key
        if self.manager.scope_key != hermes_home_key(Path(origin.home)):
            raise ConnectDenied('Registration belongs to another runtime home')
        adapter = gateway._adapters_for_profile(origin.profile).get(Platform('max'))
        if (not isinstance(adapter, BasePlatformAdapter) or adapter.platform != Platform('max') or
                adapter.state_dir.resolve() != Path(origin.home) / 'max-platform' or
                not adapter.connect_grants_enabled() or adapter._authorization_check is None):
            raise ConnectDenied('Explicit profile MAX management required')
        if expected is not None and (origin != expected[0] or adapter is not expected[1]):
            raise ConnectDenied('Authority changed')
        return origin, adapter

    async def pre_dispatch(self, *, event, gateway, **kwargs):
        text = str(event.text or '')
        if not re.match(r'^\s*/initmax(?:\b|@)', text, re.I):
            return None
        event.text = ''
        event.raw_message = event.reply_to_text = event.channel_context = None
        event.metadata = {}
        result = {'action': 'skip', 'reason': 'MAX initialization control consumed'}
        expected = None
        current = None
        stage = 'setup'
        try:
            if event.internal or not event.allow_gateway_control or text.strip() != '/initmax':
                return result
            expected = self.authority(gateway, event.source)
            lock = self.locks.setdefault(expected[0].home, asyncio.Lock())
            async with lock:
                current = [expected]
                check = lambda: self.authority(gateway, event.source, current[0])
                def published(adapter):
                    current[0] = (current[0][0], adapter)
                check()
                state_path = Path(expected[0].home)/'max-platform/initmax.json'
                if state_path.is_symlink():
                    raise ConnectDenied('Unsafe setup state')
                confirmed = state_path.exists() and json.loads(state_path.read_text()).get('phase') == 'confirmed'
                if confirmed:
                    stage = 'runtime'
                    await replace_runtime(gateway, current[0], check, published)
                    stage = 'setup'
                url = await self.initialize(current[0], check)
                check()
                if not confirmed:
                    stage = 'runtime'
                    await replace_runtime(gateway, current[0], check, published)
                check()
                await ConnectMax._send(gateway, event.source, 'MAX webhook подтверждён. Подключение MAX обновлено: `' + url + '`')
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Errors may carry URLs or credentials. Do not log exception strings.
            if expected is not None:
                try:
                    self.authority(gateway, event.source, current[0] if current else expected)
                    from .runtime_reload import RuntimeBusy
                    if isinstance(error, RuntimeBusy):
                        notice = ('Для обновления MAX выполните /initmax из доверенной личной home другого мессенджера.'
                                  if expected[0].platform == 'max' else
                                  'MAX сейчас занят. Дождитесь завершения обработки и повторите /initmax. Текущая работа не прерывалась.')
                    elif stage == 'runtime':
                        notice = 'Подключение MAX не удалось обновить. Адрес, секрет и подписка не менялись. Повторите /initmax из этой доверенной home для восстановления.'
                    else:
                        notice = ('Webhook MAX не подтверждён. Проверьте HTTPS-вход и состояние подписки. '
                                  'Повторный /initmax проверит сохранённое состояние без смены адреса. '
                                  'Чужие подписки не изменяются.')
                    await ConnectMax._send(gateway, event.source, notice)
                except Exception:
                    pass
        return result

    async def initialize(self, expected, check):
        origin, adapter = expected
        self.refresh_operator_settings(origin, adapter)
        public = public_origin(adapter.config.extra.get('webhook_public_url'))
        me = await adapter.client.request('GET', '/me')
        check()
        bot = me.get('user_id')
        if type(bot) is not int or bot <= 0:
            raise ConnectDenied('Missing bot identity')
        state_path = Path(origin.home) / 'max-platform' / 'initmax.json'
        if state_path.is_symlink():
            raise ConnectDenied('Unsafe setup state')
        state = json.loads(state_path.read_text()) if state_path.exists() else None
        if state is not None:
            if (state.get('bot') != bot or state.get('public') != public or
                    re.fullmatch(r'/webhook/max/[A-Za-z0-9_-]{43}', state.get('path', '')) is None or
                    re.fullmatch(r'[A-Za-z0-9_-]{43}', state.get('secret', '')) is None):
                raise ConnectDenied('Setup identity changed')
        subscriptions = await adapter.client.request('GET', '/subscriptions')
        check()
        rows = subscriptions.get('subscriptions')
        if not isinstance(rows, list):
            raise ConnectDenied('Invalid subscriptions')
        url = public + state['path'] if state else None
        if any(not isinstance(row, dict) or row.get('url') != url for row in rows):
            raise ConnectDenied('Foreign subscriptions must be handled by operator')
        if state is None:
            state = {'bot': bot, 'public': public, 'path': '/webhook/max/' + secrets.token_urlsafe(32),
                     'secret': secrets.token_urlsafe(32), 'phase': 'prepared'}
            private_write(state_path, state)
        url = public + state['path']
        self.persist_settings(origin, adapter, state, activate=False)
        check()
        receiver = None
        try:
            receiver = await activate_webhook(adapter, state['secret'], state['path'], check=check, prepare_only=True)
            check()
            await probe_endpoint(url)
            check()
        except BaseException:
            if receiver is not None:
                from .transport_webhook import discard_prepared_webhook
                await discard_prepared_webhook(adapter, receiver)
            raise
        expected_events = subscription_events(adapter.settings)
        matches = lambda items: (len(items) == 1 and items[0].get('url') == url and
                                set(items[0].get('update_types', [])) == set(expected_events))
        if not matches(rows):
            if rows or state['phase'] != 'prepared':
                raise ConnectDenied('Uncertain setup; read-only retry, operator reconciliation required')
        self.persist_settings(origin, adapter, state)
        await activate_webhook(adapter, state['secret'], state['path'], check=check)
        check()
        if not matches(rows):
            state['phase'] = 'uncertain'
            private_write(state_path, state)
            try:
                await post_subscription(adapter, {
                    'url': url, 'secret': state['secret'], 'update_types': expected_events})
            except Exception:
                # POST can have succeeded server-side. Only readback can resolve it.
                pass
            check()
            response = await adapter.client.request('GET', '/subscriptions')
            check()
            if not matches(response.get('subscriptions', [])):
                raise ConnectDenied('Subscription not confirmed')
        state['phase'] = 'confirmed'
        private_write(state_path, state)
        return url

    @staticmethod
    def refresh_operator_settings(origin, adapter):
        from hermes_cli.config import read_user_config_raw
        from gateway.config import load_gateway_config, Platform
        with owner_scope(origin.home):
            raw = read_user_config_raw(Path(origin.home) / 'config.yaml')
            values = raw.get('platforms', {}).get('max', {}).get('extra', {})
            effective = load_gateway_config().platforms[Platform('max')].extra
            for key in ('webhook_public_url', 'webhook_tls_cert', 'webhook_tls_key', 'webhook_port'):
                if key in values:
                    if effective.get(key) != values[key]:
                        raise ConnectDenied('Operator setting differs from effective configuration')
                    adapter.config.extra[key] = values[key]

    @staticmethod
    def persist_settings(origin, adapter, state, *, activate=True):
        from hermes_cli.config import read_user_config_raw, atomic_config_write, save_env_value
        with owner_scope(origin.home):
            path = Path(origin.home) / 'config.yaml'
            raw = read_user_config_raw(path)
            extra = raw.setdefault('platforms', {}).setdefault('max', {}).setdefault('extra', {})
            for key in ('webhook_public_url', 'webhook_path', 'transport'):
                current = extra.get(key)
                desired = {'webhook_public_url': state['public'], 'webhook_path': state['path'], 'transport': 'webhook'}[key]
                baseline = adapter.config.extra.get(key)
                if key == 'transport' and baseline is None:
                    baseline = adapter.settings.transport
                if current is not None and current not in (baseline, desired):
                    raise ConnectDenied('Concurrent operator configuration change')
            from dotenv import dotenv_values
            env_path = Path(origin.home) / '.env'
            if env_path.is_symlink() or (env_path.exists() and env_path.stat().st_mode & 0o077):
                raise ConnectDenied('Unsafe secret file')
            existing = dotenv_values(env_path).get('MAX_WEBHOOK_SECRET', '') if env_path.exists() else ''
            if existing and existing != state['secret']:
                raise ConnectDenied('Existing webhook secret conflict')
            save_env_value('MAX_WEBHOOK_SECRET', state['secret'])
            if dotenv_values(env_path).get('MAX_WEBHOOK_SECRET', '') != state['secret']:
                raise ConnectDenied('Secret persistence unavailable')
            extra.update(webhook_path=state['path'])
            if activate:
                extra['transport'] = 'webhook'
            atomic_config_write(path, raw)
            adapter.config.extra.update(webhook_path=state['path'])
            if activate:
                adapter.config.extra['transport'] = 'webhook'
