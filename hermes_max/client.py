"""Bounded serialized MAX API client shared by live and standalone senders."""
import asyncio
import json as jsonlib
import logging
import math
import time
from urllib.parse import urlsplit
from email.utils import parsedate_to_datetime
import httpx
from .tls import api_ssl_context

API_ORIGIN = 'https://platform-api2.max.ru'
logger = logging.getLogger(__name__)
_PHASES = {
    'connection.connect_tcp': 'tcp_connect', 'connection.start_tls': 'tls_handshake',
    **{protocol + '.' + stage: label for protocol in ('http11', 'http2')
       for stage, label in [('send_request_headers', 'send_headers'),
                            ('send_request_body', 'send_body'),
                            ('receive_response_headers', 'response_headers'),
                            ('receive_response_body', 'response_body')]},
}


def _network_kind(error):
    for cls, kind in ((httpx.ConnectTimeout, 'connect_timeout'), (httpx.ReadTimeout, 'read_timeout'),
                      (httpx.WriteTimeout, 'write_timeout'), (httpx.PoolTimeout, 'pool_timeout'),
                      (httpx.ConnectError, 'connect_error'), (httpx.ReadError, 'read_error'),
                      (httpx.WriteError, 'write_error'), (httpx.ProtocolError, 'protocol_error')):
        if isinstance(error, cls):
            return kind
    return 'transport_error'


def _operation(method, path):
    if path == '/messages':
        return {'POST': 'message_send', 'GET': 'message_read', 'PUT': 'message_edit',
                'DELETE': 'message_delete'}.get(method, 'other')
    if path.startswith('/chats/') and path.endswith('/actions'):
        return 'chat_action'
    return 'other'


class APIError(RuntimeError):
    """Safe error: neither response bodies nor signed URLs enter messages."""
    def __init__(self, status=0, code='request.failed', *, network_kind=None,
                 network_phase=None, request_ms=None, queue_ms=None):
        self.status = status
        self.code = code
        self.network_kind = network_kind
        self.network_phase = network_phase
        self.request_ms = request_ms
        self.queue_ms = queue_ms
        super().__init__(f'MAX request failed ({status}, {code})')


class Client:
    def __init__(self, token, *, transport=None, ca_file=None, rate_limit=20,
                 retries=2, retry_delay=0.5, timeout=100, max_response_bytes=1048576):
        if not isinstance(token, str) or not token or any(c in token for c in '\r\n'):
            raise ValueError('invalid MAX token')
        if not math.isfinite(rate_limit) or rate_limit <= 0 or retries not in range(6):
            raise ValueError('invalid request limits')
        if not math.isfinite(timeout) or timeout <= 0 or retry_delay < 0 or not math.isfinite(retry_delay) or max_response_bytes <= 0:
            raise ValueError('invalid request limits')
        from .http_cleanup import protect_response_cleanup
        self._http = httpx.AsyncClient(transport=transport, verify=api_ssl_context(ca_file),
                                       trust_env=False, follow_redirects=False,
                                       event_hooks={'response': [protect_response_cleanup]},
                                       timeout=httpx.Timeout(timeout),
                                       limits=httpx.Limits(max_connections=2, max_keepalive_connections=2))
        self._token = token
        self._lock = asyncio.Lock()
        self._poll_lock = asyncio.Lock()
        self._rate_lock = asyncio.Lock()
        self._interval = 1 / min(30, rate_limit)
        self._next = 0
        self._retries = retries
        self._delay = retry_delay
        self._cap = max_response_bytes
        self._closed = False

    async def close(self):
        self._closed = True
        await self._http.aclose()

    async def request(self, method, path, params=None, json=None):
        # HTTPX/AnyIO shields do not block repeated native Task.cancel().
        # Give the request one cancellation, then join its response cleanup before
        # releasing the lane; otherwise HTTP/1.1 connections can remain ACTIVE.
        from .runtime_cleanup import join_cleanup
        task = asyncio.create_task(self._request(method, path, params=params, json=json))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            task.cancel()
            # Observe any terminal request error without replacing the caller's
            # cancellation, including an error raised by response cleanup.
            await join_cleanup(asyncio.gather(task, return_exceptions=True))
            raise

    async def _request(self, method, path, params=None, json=None):
        parsed = urlsplit(path)
        if (not path.startswith('/') or path.startswith('//') or parsed.scheme or parsed.netloc
                or parsed.query or parsed.fragment or '\\' in path or any(ord(c) < 32 for c in path)):
            raise ValueError('API path must be an origin-relative path without query')
        if params and any(str(k).lower() in {'token', 'access_token', 'authorization'} for k in params):
            raise ValueError('credentials are forbidden in query parameters')
        method = method.upper()
        if method not in {'GET', 'POST', 'PUT', 'PATCH', 'DELETE'}:
            raise ValueError('unsupported HTTP method')
        # A long poll can occupy one connection, never the outgoing delivery lane.
        lane = self._poll_lock if method == 'GET' and path == '/updates' else self._lock
        queued_at = time.monotonic()
        async with lane:
            queue_ms = round((time.monotonic() - queued_at) * 1000)
            if self._closed:
                raise APIError(code='client.closed')
            for attempt in range(self._retries + 1):
                async with self._rate_lock:
                    await asyncio.sleep(max(0, self._next - time.monotonic()))
                    self._next = time.monotonic() + self._interval
                retry_after = 0
                started = time.monotonic()
                phase = 'request_start'
                async def trace(event, _info):
                    nonlocal phase
                    # No headers, bodies, URLs, exception strings or arbitrary
                    # trace values may enter diagnostics, even on failure.
                    label = _PHASES.get(event.removesuffix('.started')) if event.endswith('.started') else None
                    if label is not None:
                        phase = label
                try:
                    async with self._http.stream(method, API_ORIGIN + path, params=params, json=json,
                                                 headers={'Authorization': self._token},
                                                 extensions={'trace': trace}) as response:
                        status = response.status_code
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(body) + len(chunk) > self._cap:
                                raise APIError(status, 'response.too.large')
                            body.extend(chunk)
                        try:
                            data = jsonlib.loads(body)
                        except (ValueError, UnicodeError):
                            data = None
                        code = data.get('code') if isinstance(data, dict) else None
                        code = code if code in {'attachment.not.ready'} else 'request.failed'
                        if 200 <= status < 300:
                            if not isinstance(data, dict):
                                raise APIError(status, 'response.invalid')
                            return data
                        retry = status == 429 or code == 'attachment.not.ready' or (method == 'GET' and status in {500, 502, 503, 504})
                        value = response.headers.get('Retry-After', '0')
                        try:
                            retry_after = float(value)
                        except ValueError:
                            try:
                                retry_after = parsedate_to_datetime(value).timestamp() - time.time()
                            except (ValueError, TypeError, OverflowError):
                                retry_after = 0
                        retry_after = min(30, max(0, retry_after)) if math.isfinite(retry_after) else 0
                        error = APIError(status, code)
                except httpx.TransportError as exc:
                    retry = method == 'GET'
                    kind = _network_kind(exc)
                    request_ms = round((time.monotonic() - started) * 1000)
                    logger.warning('MAX transport failure (method=%s operation=%s kind=%s phase=%s queue_ms=%d request_ms=%d attempt=%d)',
                                   method, _operation(method, path), kind, phase, queue_ms, request_ms, attempt + 1)
                    error = APIError(code='network.failed', network_kind=kind, network_phase=phase,
                                     request_ms=request_ms, queue_ms=queue_ms)
                if not retry or attempt == self._retries:
                    raise error from None
                await asyncio.sleep(max(retry_after, min(30, self._delay * 2 ** attempt)))
        raise APIError()
