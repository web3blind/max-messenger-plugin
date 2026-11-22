"""Fail-closed destination checks and budgets shared across linked media."""
import asyncio
from dataclasses import dataclass, field
import ipaddress
import math
import socket
import time
from urllib.parse import urlsplit
from aiohttp.abc import AbstractResolver


class MediaSecurityError(RuntimeError):
    pass


@dataclass(frozen=True)
class Destination:
    url: str
    host: str
    port: int
    addresses: tuple[str, ...]


async def _resolve(host, port):
    rows = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(row[4][0]) for row in rows]


async def resolve_destination(url, *, resolver=None, allowed_hosts=None):
    try:
        if not isinstance(url, str) or len(url) > 16384 or any(ord(c) <= 32 for c in url) or '\\' in url:
            raise ValueError()
        parsed = urlsplit(url)
        host = parsed.hostname
        if (parsed.scheme != 'https' or not host or parsed.username is not None or parsed.password is not None
                or parsed.fragment or parsed.port not in (None, 443) or host.endswith('.') or '%' in parsed.netloc):
            raise ValueError()
        host = host.encode('idna').decode('ascii').lower()
        if allowed_hosts is not None and host not in allowed_hosts:
            raise ValueError()
    except (ValueError, UnicodeError):
        raise MediaSecurityError('media destination rejected') from None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    try:
        addresses = [str(literal)] if literal else await (resolver or _resolve)(host, 443)
        addresses = tuple(dict.fromkeys(addresses))
        if not addresses or len(addresses) > 32:
            raise ValueError()
        for address in addresses:
            ip = ipaddress.ip_address(address)
            if (not ip.is_global or ip.is_multicast or ip.is_unspecified
                    or (isinstance(ip, ipaddress.IPv6Address) and (ip.ipv4_mapped is not None or ip.sixtofour is not None or ip.teredo is not None
                        or ip in ipaddress.ip_network('64:ff9b::/96') or ip in ipaddress.ip_network('64:ff9b:1::/48')))):
                raise ValueError()
    except (ValueError, OSError):
        raise MediaSecurityError('media DNS destination rejected') from None
    return Destination(url, host, 443, addresses)


class PinnedResolver(AbstractResolver):
    """aiohttp connector sees ONLY the validated answers; no second DNS lookup.

    URL host is retained for SNI/certificate hostname verification.
    """
    def __init__(self, destination):
        self.destination = destination

    async def resolve(self, host, port=443, family=socket.AF_UNSPEC):
        d = self.destination
        if host != d.host or port != d.port:
            raise MediaSecurityError('unpinned destination')
        rows = []
        for address in d.addresses:
            af = socket.AF_INET6 if ':' in address else socket.AF_INET
            if family not in (socket.AF_UNSPEC, af):
                continue
            rows.append({'hostname': host, 'host': address, 'port': port, 'family': af,
                         'proto': socket.IPPROTO_TCP, 'flags': socket.AI_NUMERICHOST})
        return rows

    async def close(self):
        pass


@dataclass
class MediaBudget:
    max_files: int = 16
    max_bytes: int = 64 * 1024 * 1024
    max_file_bytes: int = 32 * 1024 * 1024
    max_depth: int = 3
    timeout: float = 60
    used_files: int = field(default=0, init=False)
    used_bytes: int = field(default=0, init=False)
    deadline: float = field(init=False)

    def __post_init__(self):
        if any(type(v) is not int or v < 1 for v in (self.max_files, self.max_bytes, self.max_file_bytes)) or type(self.max_depth) is not int or self.max_depth < 0 or not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError('invalid media budget')
        self.deadline = time.monotonic() + self.timeout

    def remaining_time(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise MediaSecurityError('media deadline exceeded')
        return remaining

    def start_file(self):
        self.remaining_time()
        if self.used_files >= self.max_files:
            raise MediaSecurityError('media count exceeded')
        self.used_files += 1

    def consume(self, count):
        self.remaining_time()
        if type(count) is not int or count < 0:
            raise ValueError('invalid byte count')
        self.used_bytes += count
        if self.used_bytes > self.max_bytes:
            raise MediaSecurityError('media total bytes exceeded')


def iter_attachments(message, budget):
    """Only documented main body / linked message body paths, not arbitrary URLs."""
    count = 0
    initially_used = budget.used_files
    seen = set()
    def walk(current, depth):
        nonlocal count
        budget.remaining_time()
        if depth > budget.max_depth or id(current) in seen:
            raise MediaSecurityError('linked media depth exceeded')
        if not isinstance(current, dict):
            return
        seen.add(id(current))
        body = current.get('body') if 'body' in current else current
        if isinstance(body, dict):
            attachments = body.get('attachments') or []
            if not isinstance(attachments, list):
                raise MediaSecurityError('invalid attachments')
            for attachment in attachments:
                count += 1
                if count + initially_used > budget.max_files:
                    raise MediaSecurityError('media count exceeded')
                if not isinstance(attachment, dict):
                    raise MediaSecurityError('invalid attachment')
                yield attachment
        link = current.get('link')
        if isinstance(link, dict) and isinstance(link.get('message'), dict):
            yield from walk(link['message'], depth+1)
    return walk(message, 0)
