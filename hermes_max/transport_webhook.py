"""Bounded aiohttp webhook admission, independent of host/LLM completion.

Webhook(queue, secret, max_body=1048576); await handle(aiohttp_request) returns
Response: 200 ONLY for a durable admit/duplicate, 401 before reading unauthorized
bodies, 400 invalid JSON/event, 413 oversized body, 503 overload/storage failure.
Request streaming is size bounded and has a 10s total deadline. Authenticated
compression is rejected (415) to avoid decompression amplification in the listener.
No shared auth flood bucket can starve legitimate deliveries.

await start(host='127.0.0.1', port=0, path='/max') binds numeric loopback ONLY
and returns actual port; await stop() is idempotent. Production TLS/reverse proxy
and subscription provisioning are operator responsibilities. This class NEVER
reads, creates or deletes MAX subscriptions, and does not own queue.close().
Caller must separately drive await queue.deliver(process), where process returns
accepted bool; HTTP ACK does not claim the host has finished processing.
"""
import asyncio
import hmac
import hashlib
import os
import stat
import ipaddress
import json
import re
import ssl
from dataclasses import replace
from pathlib import Path
from aiohttp import web
from .ingress import IngressError


class Webhook:
    def __init__(self, queue, secret, max_body=1048576):
        if not isinstance(secret, str) or not re.fullmatch(r'[A-Za-z0-9_-]{5,256}', secret):
            raise ValueError('invalid webhook secret')
        if type(max_body) is not int or max_body < 1:
            raise ValueError('invalid webhook body limit')
        self.queue = queue
        self._secret = secret.encode('ascii')
        self.max_body = max_body
        self._runner = None
        self._port = None
        self._max_prepared = False
        self._lifecycle = asyncio.Lock()

    async def handle(self, request):
        supplied = request.headers.get('X-Max-Bot-Api-Secret', '')
        # Bytes allow malformed non-ASCII headers to fail closed without TypeError.
        if not hmac.compare_digest(supplied.encode('utf-8'), self._secret):
            return web.Response(status=401, text='unauthorized')
        if request.headers.get('Content-Encoding', 'identity').lower() != 'identity':
            return web.Response(status=415, text='unsupported encoding')
        if request.content_length is not None and request.content_length > self.max_body:
            return web.Response(status=413, text='body too large')
        body = bytearray()
        try:
            async with asyncio.timeout(10):
                async for chunk in request.content.iter_chunked(min(65536, self.max_body + 1)):
                    if len(body) + len(chunk) > self.max_body:
                        return web.Response(status=413, text='body too large')
                    body.extend(chunk)
            update = json.loads(body)
            if not isinstance(update, dict):
                raise ValueError('invalid event')
            accepted = self.queue.admit(update)
            if accepted is not True:
                return web.Response(status=503, text='not admitted', headers={'Retry-After': '1'})
        except TimeoutError:
            return web.Response(status=408, text='body timeout')
        except (ValueError, UnicodeError, RecursionError):
            return web.Response(status=400, text='invalid event')
        except IngressError:
            return web.Response(status=503, text='ingress unavailable', headers={'Retry-After': '1'})
        return web.Response(status=200, text='ok')

    async def start(self, host='127.0.0.1', port=0, path='/max', *, ssl_context=None):
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            raise ValueError('webhook bind must be numeric loopback') from None
        if not address.is_loopback:
            raise ValueError('webhook bind must be loopback')
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError('invalid webhook port')
        if not isinstance(path, str) or not path.startswith('/') or any(c in path for c in '?#{\r\n'):
            raise ValueError('invalid webhook path')
        async with self._lifecycle:
            if self._runner is not None:
                raise RuntimeError('webhook already started')
            app = web.Application(client_max_size=self.max_body)
            app.router.add_post(path, self.handle)
            runner = web.AppRunner(app, access_log=None, auto_decompress=False, shutdown_timeout=2)
            try:
                await runner.setup()
                site = web.TCPSite(runner, str(address), port, ssl_context=ssl_context)
                await site.start()
                bound_port = runner.addresses[0][1]
            except BaseException:
                await runner.cleanup()
                raise
            self._runner = runner
            self._port = bound_port
            self._path = path
            return bound_port

    async def stop(self):
        async with self._lifecycle:
            if self._runner is not None:
                await self._runner.cleanup()
                self._runner = None
                self._port = None


def server_tls_context(extra):
    """Optional TLS behind a TCP-only edge; operator owns certificate renewal.

    Read the current cert/key at each new handshake after either file changes.
    A refresh error refuses the handshake rather than extending a stale cert.
    No process-wide trust or certificate files are changed.
    """
    cert, key = extra.get('webhook_tls_cert'), extra.get('webhook_tls_key')
    if not cert and not key:
        return None
    if not cert or not key:
        raise ValueError('webhook TLS requires certificate and key')
    def snapshot():
        # Pin lineage targets; mtime/size alone miss symlink and preserved-time updates.
        cert_path, key_path = Path(cert), Path(key)
        if cert_path.parent == key_path.parent:
            parent = cert_path.parent.resolve(strict=True)
            paths = ((parent / cert_path.name).resolve(strict=True),
                     (parent / key_path.name).resolve(strict=True))
        else:
            paths = (cert_path.resolve(strict=True), key_path.resolve(strict=True))
        stamps = []
        for path in paths:
            # O_NONBLOCK prevents a mistaken FIFO target from blocking the gateway.
            fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0))
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 65536:
                    raise OSError('webhook TLS requires bounded regular certificate files')
                content = os.read(fd, 65537)
                if len(content) != info.st_size:
                    raise OSError('webhook TLS certificate changed during reading')
            finally:
                os.close(fd)
            stamps.append((info.st_dev, info.st_ino, info.st_size,
                           info.st_mtime_ns, info.st_ctime_ns,
                           hashlib.sha256(content).digest()))
        return paths, tuple(stamps)
    def load(version):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        # truststore injects a client-trust wrapper globally. Its inherited SNI
        # setter only changes the unused outer SSL_CTX, not the serving inner one.
        # Unwrap this server-only instance; never change process-wide client trust.
        if type(context).__module__ == 'truststore._api':
            context = context._ctx
            context.sslobject_class = ssl.SSLObject
            context.sslsocket_class = ssl.SSLSocket
        context.load_cert_chain(certfile=version[0][0], keyfile=version[0][1])
        if snapshot() != version:
            return None
        return context
    for attempt in range(3):
        try:
            version = snapshot()
            current = load(version)
        except (OSError, ssl.SSLError):
            if attempt == 2:
                raise
            continue
        if current is not None:
            break
    else:
        raise OSError('webhook TLS certificate kept changing during loading')
    def refresh(sock, name, initial):
        nonlocal current, version
        try:
            latest = snapshot()
            if latest != version:
                replacement = load(latest)
                if replacement is None:
                    return ssl.ALERT_DESCRIPTION_INTERNAL_ERROR
                replacement.sni_callback = refresh
                current, version = replacement, latest
            sock.context = current
        except (OSError, ssl.SSLError):
            # Refuse this handshake, without leaking filenames or key errors to logs.
            # Do not cache failures: the next handshake retries the repaired pair.
            return ssl.ALERT_DESCRIPTION_INTERNAL_ERROR
    current.sni_callback = refresh
    return current


def _owned_poll_tasks(adapter):
    """Find only this plugin's poller, including adapters predating hot reload."""
    found = []
    explicit = getattr(adapter, '_max_poll_task', None)
    for task in adapter._tasks:
        if task.done():
            continue
        coro = task.get_coro()
        frame = getattr(coro, 'cr_frame', None)
        owner = frame.f_locals.get('self') if frame is not None else None
        if task is explicit or (getattr(coro, '__qualname__', '') == 'Poller.run' and
                getattr(owner, 'client', None) is adapter.client and getattr(owner, 'queue', None) is adapter.queue):
            found.append(task)
    return found


async def activate_webhook(adapter, secret, path, *, check=None, prepare_only=False):
    """Change this MAX adapter only; never touch grants, client or subscriptions.

    The receiver is bound before cancellation so a local bind/TLS failure leaves
    polling intact. Subscription uncertainty is resolved by the caller, not here.
    """
    async with adapter._lifecycle_lock:
        if check is not None:
            check()
        if not adapter._running or adapter.queue is None or adapter.client is None:
            raise RuntimeError('MAX adapter is not connected')
        if adapter.webhook is not None:
            if adapter.webhook._secret != secret.encode('ascii') or getattr(adapter.webhook, '_path', adapter.config.extra.get('webhook_path')) != path:
                raise RuntimeError('MAX receiver already uses a different configuration')
            receiver = adapter.webhook
        else:
            receiver = Webhook(adapter.queue, secret)
            try:
                await receiver.start(port=adapter.config.extra.get('webhook_port',8089), path=path,
                    ssl_context=server_tls_context(adapter.config.extra))
                if check is not None:
                    check()
            except BaseException:
                await receiver.stop()
                raise
            receiver._max_prepared = True
            adapter.webhook = receiver
        if check is not None:
            check()
        if prepare_only:
            return receiver
        from .media import refresh_live_media
        refresh_live_media(adapter)
        receiver._max_prepared = False
        polls = _owned_poll_tasks(adapter)
        for task in polls:
            task.cancel()
        # Publish a consistent, fail-closed state before the first cancellable
        # await. Retry reconciles this same receiver instead of returning early.
        adapter.settings = replace(adapter.settings,transport='webhook',webhook_secret=secret)
        adapter.config.extra.update(transport='webhook',webhook_path=path)
        try:
            if polls:
                await asyncio.gather(*polls,return_exceptions=True)
        finally:
            adapter._tasks[:] = [task for task in adapter._tasks if task not in polls or not task.done()]
        return receiver


async def discard_prepared_webhook(adapter, receiver):
    """A failed reachability probe must not take a working poller offline."""
    async with adapter._lifecycle_lock:
        if adapter.webhook is receiver and getattr(receiver, '_max_prepared', False):
            await receiver.stop()
            adapter.webhook = None
