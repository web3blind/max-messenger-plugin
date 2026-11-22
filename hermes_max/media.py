"""Streamed MAX media with isolated credentials, pinned DNS and shared budgets."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
import os
from pathlib import Path
import shutil
import stat

from urllib.parse import quote, unquote
import uuid
import aiohttp
import httpx
from .media_security import MediaBudget, MediaSecurityError, PinnedResolver, resolve_destination
from .tls import media_ssl_context


class MediaError(RuntimeError):
    pass


# Exact destinations documented by MAX's sending-messages/media guide.
# No suffix wildcard, API credentials, or API-specific CA trust is inherited.
UPLOAD_HOSTS = frozenset({'iu.oneme.ru', 'fu.oneme.ru', 'omu.okcdn.ru', 'omub.okcdn.ru'})

# Fixed suffixes from validated MIME/signatures, never a remote filename or URL.
AUDIO_SUFFIXES = {'audio/ogg':'.ogg','application/ogg':'.ogg','audio/opus':'.ogg',
    'audio/wav':'.wav','audio/wave':'.wav','audio/x-wav':'.wav',
    'audio/mpeg':'.mp3','audio/mp3':'.mp3','audio/aac':'.aac',
    'audio/mp4':'.m4a','audio/x-m4a':'.m4a','audio/m4a':'.m4a',
    'audio/flac':'.flac','audio/x-flac':'.flac','audio/webm':'.webm'}


def validate_attachments(attachments):
    """Reject unsupported combinations before any part is sent (never truncate)."""
    if not isinstance(attachments, list) or len(attachments) > 12:
        raise MediaError('invalid attachment list')
    kinds = []
    for item in attachments:
        if not isinstance(item, dict) or item.get('type') not in {'image','video','audio','file','inline_keyboard','sticker','contact','location','share'}:
            raise MediaError('unsupported outbound attachment')
        kinds.append(item['type'])
        if item['type'] == 'location':
            from .location import Location
            try:
                Location.from_attachment(item)
            except ValueError:
                raise MediaError('invalid location attachment') from None
    if kinds.count('inline_keyboard') > 1:
        raise MediaError('only one keyboard is supported')
    media = [kind for kind in kinds if kind != 'inline_keyboard']
    if ('file' in media and len(media) != 1) or media.count('video') > 12:
        raise MediaError('unsupported media combination')
    if any(kind in {'audio','sticker','contact','location','share'} for kind in media) and len(media) > 1:
        raise MediaError('standalone attachment cannot be mixed')


class _Response:
    def __init__(self, response, mock=False):
        self.response, self.mock = response, mock
        self.status = response.status_code if mock else response.status
        self.headers = response.headers

    async def chunks(self):
        iterator = self.response.aiter_bytes(65536) if self.mock else self.response.content.iter_chunked(65536)
        async for chunk in iterator:
            yield chunk


class Media:
    def __init__(self, client, cache_dir, *, transport=None, resolver=None,
                 upload_hosts=None, download_hosts=None, max_upload_bytes=32*1024*1024,
                 timeout=60, video_preferences=('mp4_480','mp4_360','mp4_240','mp4_144','mp4_720','mp4_1080')):
        self.client = client
        self.cache_dir = Path(cache_dir).absolute()
        self._transport = transport  # explicit injected HTTP boundary, never production DNS
        self._resolver = resolver
        self.upload_hosts = frozenset(upload_hosts) if upload_hosts is not None else UPLOAD_HOSTS
        self.download_hosts = None if download_hosts is None else frozenset(download_hosts)
        self.max_upload_bytes = max_upload_bytes
        self.timeout = timeout
        self.video_preferences = tuple(video_preferences)
        if max_upload_bytes <= 0 or timeout <= 0 or not self.video_preferences or any(k not in {'mp4_480','mp4_360','mp4_240','mp4_144','mp4_720','mp4_1080'} for k in self.video_preferences):
            raise ValueError('invalid media settings')
        self.cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.cache_dir.is_symlink() or not self.cache_dir.is_dir():
            raise MediaSecurityError('unsafe media cache')
        with self._directory() as fd:
            os.fchmod(fd, 0o700)

    @contextmanager
    def _directory(self):
        fd = os.open(self.cache_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            yield fd
        finally:
            os.close(fd)

    @asynccontextmanager
    async def _open(self, url, method='GET', *, headers=None, body=None, upload=False):
        token = getattr(self.client, '_token', None)
        if token and token in unquote(url):
            raise MediaSecurityError('bot credential in media URL rejected')
        destination = await resolve_destination(url, resolver=self._resolver,
            allowed_hosts=self.upload_hosts if upload else self.download_hosts)
        # Never use API credentials, API CA, proxies, persistent cookies or redirects.
        try:
            if self._transport is not None:
                async with httpx.AsyncClient(transport=self._transport, trust_env=False, follow_redirects=False,
                                             timeout=self.timeout) as session:
                    async with session.stream(method, url, headers=headers, content=body) as response:
                        yield _Response(response, True)
            else:
                connector = aiohttp.TCPConnector(resolver=PinnedResolver(destination), use_dns_cache=False,
                                                 ssl=media_ssl_context(), limit=1)
                async with aiohttp.ClientSession(connector=connector, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
                                                 auto_decompress=False, timeout=aiohttp.ClientTimeout(total=self.timeout)) as session:
                    async with session.request(method, url, headers=headers, data=body, allow_redirects=False) as response:
                        yield _Response(response)
        except (aiohttp.ClientError, httpx.HTTPError, OSError):
            raise MediaError('media transfer failed') from None

    async def _attachment_url(self, attachment):
        kind = attachment.get('type')
        payload = attachment.get('payload')
        if kind not in {'image', 'video', 'audio', 'file'}:
            raise MediaError('unsupported attachment type')
        if not isinstance(payload, dict):
            raise MediaError('invalid attachment payload')
        if kind == 'video':
            token = payload.get('token')
            if not isinstance(token, str) or not token or len(token) > 4096:
                raise MediaError('video token unavailable')
            details = await self.client.request('GET', '/videos/'+quote(token, safe=''))
            urls = details.get('urls')
            if not isinstance(urls, dict):
                raise MediaError('video unavailable')
            for key in self.video_preferences:
                if isinstance(urls.get(key), str) and urls[key]:
                    return kind, urls[key]
            raise MediaError('video MP4 unavailable; HLS unsupported')
        url = payload.get('url')
        if not isinstance(url, str) or not url:
            raise MediaError('media URL unavailable')
        return kind, url

    @staticmethod
    def _mime(kind, content_type, prefix):
        mime = content_type.split(';', 1)[0].strip().lower()
        if prefix.lstrip().lower().startswith((b'<!doctype html', b'<html', b'<script')) or mime in {'text/html', 'application/xhtml+xml'}:
            raise MediaError('HTML is not downloadable media')
        if kind == 'video':
            if mime != 'video/mp4' or len(prefix) < 12 or prefix[4:8] != b'ftyp':
                raise MediaError('video MIME or signature mismatch')
        elif kind == 'image':
            valid = ((mime == 'image/jpeg' and prefix.startswith(b'\xff\xd8\xff')) or
                     (mime == 'image/png' and prefix.startswith(b'\x89PNG\r\n\x1a\n')) or
                     (mime == 'image/gif' and prefix.startswith((b'GIF87a', b'GIF89a'))) or
                     (mime == 'image/webp' and prefix.startswith(b'RIFF') and prefix[8:12] == b'WEBP') or
                     (mime in {'image/heic','image/heif'} and prefix[4:8] == b'ftyp') or
                     (mime == 'image/tiff' and prefix.startswith((b'II*\x00', b'MM\x00*'))) or
                     (mime == 'image/bmp' and prefix.startswith(b'BM')))
            if not valid:
                raise MediaError('image MIME or signature mismatch')
        elif kind == 'audio':
            valid = ((mime in {'audio/ogg','application/ogg','audio/opus'} and prefix.startswith(b'OggS')) or
                     (mime in {'audio/wav','audio/wave','audio/x-wav'} and prefix.startswith(b'RIFF') and prefix[8:12] == b'WAVE') or
                     (mime in {'audio/mpeg','audio/mp3','audio/aac'} and (prefix.startswith(b'ID3') or (len(prefix) >= 2 and prefix[0] == 255 and prefix[1] & 0xe0 == 0xe0))) or
                     (mime in {'audio/mp4','audio/x-m4a','audio/m4a'} and prefix[4:8] == b'ftyp') or
                     (mime in {'audio/flac','audio/x-flac'} and prefix.startswith(b'fLaC')) or
                     (mime == 'audio/webm' and prefix.startswith(b'\x1aE\xdf\xa3')))
            if not valid:
                raise MediaError('audio MIME or signature mismatch')
        elif not mime:
            mime = 'application/octet-stream'
        return mime

    async def upload(self, path, kind):
        """One regular file per multipart request; no redirect or silent type fallback.

        CDN hosts must be operator-approved exact names (upload_hosts). No
        speculative suffix allowlist is inferred from an API-returned URL.
        """
        if kind not in {'image', 'video', 'audio', 'file'}:
            raise MediaError('unsupported upload type')
        fd = None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            info = os.fstat(fd)
            api_cap = {'image':50*1024*1024, 'video':250*1024*1024,
                       'audio':256*1024*1024, 'file':4*1024*1024*1024}[kind]
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= min(api_cap, self.max_upload_bytes):
                raise MediaError('upload file exceeds local or API limit')
            async with asyncio.timeout(self.timeout):
                await self._validate_upload(fd, kind, Path(path).suffix.lower())
                endpoint = await self.client.request('POST', '/uploads', params={'type':kind})
                url = endpoint.get('url')
                if not isinstance(url, str):
                    raise MediaError('upload URL unavailable')
                boundary = 'hermesmax'+uuid.uuid4().hex
                # A fixed safe wire filename avoids local path disclosure/header injection.
                suffix = Path(path).suffix.lower()
                suffix = suffix if suffix in {'.pdf','.txt','.png','.jpg','.jpeg','.gif','.mp4','.mov','.mkv','.webm','.mp3','.wav','.m4a','.ogg'} else '.bin'
                head = ('--'+boundary+'\r\nContent-Disposition: form-data; name="data"; filename="attachment'+suffix+'"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
                tail = ('\r\n--'+boundary+'--\r\n').encode()
                async def chunks():
                    yield head
                    os.lseek(fd, 0, os.SEEK_SET)
                    remaining = info.st_size
                    while remaining:
                        chunk = os.read(fd, min(65536, remaining))
                        if not chunk:
                            raise MediaError('upload file changed or truncated')
                        remaining -= len(chunk)
                        yield chunk
                        await asyncio.sleep(0)
                    if os.read(fd, 1) or os.fstat(fd).st_mtime_ns != info.st_mtime_ns:
                        raise MediaError('upload file changed')
                    yield tail
                headers = {'Accept-Encoding':'identity', 'Content-Type':'multipart/form-data; boundary='+boundary,
                           'Content-Length':str(len(head)+info.st_size+len(tail))}
                async with self._open(url, 'POST', headers=headers, body=chunks(), upload=True) as response:
                    if not 200 <= response.status < 300:
                        raise MediaError('upload failed or redirect rejected')
                    data = bytearray()
                    async for chunk in response.chunks():
                        if len(data)+len(chunk) > 1048576:
                            raise MediaError('upload response exceeds limit')
                        data.extend(chunk)
                    try:
                        # MAX audio/video CDN also returns this exact XML success marker.
                        # Keep all other non-JSON responses fail-closed.
                        result = ({} if kind in {'audio', 'video'} and bytes(data).strip() == b'<retval>1</retval>'
                                  else json.loads(data) if data else {})
                    except (ValueError, UnicodeError):
                        raise MediaError('invalid upload response') from None
                    # Official audio/video CDN success body is the JSON scalar 1;
                    # its reusable media token comes from POST /uploads instead.
                    if kind in {'audio','video'} and type(result) is int and result == 1:
                        result = {}
                    if not isinstance(result, dict):
                        raise MediaError('invalid upload response')
                    if kind == 'image':
                        photos = result.get('photos')
                        if isinstance(photos, dict) and photos and all(isinstance(v, dict) and isinstance(v.get('token'), str) and v['token'] for v in photos.values()):
                            return {'type':'image', 'payload':{'photos':photos}}
                    token = result.get('token') or (endpoint.get('token') if kind in {'video','audio'} else None)
                    if not isinstance(token, str) or not token or len(token) > 16384:
                        raise MediaError('upload token unavailable')
                    return {'type':kind, 'payload':{'token':token}}
        except TimeoutError:
            raise MediaError('upload deadline exceeded') from None
        except OSError:
            raise MediaError('upload requires an accessible regular non-symlink file') from None
        finally:
            if fd is not None:
                os.close(fd)

    async def _validate_upload(self, fd, kind, suffix):
        if kind == 'file':
            return
        prefix = os.pread(fd, 512, 0)
        if kind == 'video':
            if suffix not in {'.mp4', '.mov', '.mkv', '.webm'} or not (prefix[4:8] == b'ftyp' or prefix.startswith(b'\x1aE\xdf\xa3')):
                raise MediaError('unsupported video container; send as file instead')
            return
        # ffprobe only sees an already-open local descriptor. Protocol + format
        # allowlists exclude network/playlist demuxers; output and time are capped.
        executable = shutil.which('ffprobe')
        if executable is None:
            raise MediaError('media metadata inspection unavailable; send as file instead')
        # GIF probing may seek past its probe buffer; keep the fixed open FD,
        # but use the seekable file protocol and only the GIF demuxer for it.
        seekable = kind == 'audio' or (kind == 'image' and suffix == '.gif')
        protocol = 'file' if seekable else 'pipe'
        source = '/proc/self/fd/'+str(fd) if seekable else 'pipe:'+str(fd)
        formats = ('gif' if kind == 'image' and suffix == '.gif' else
                   'wav,mp3,mov,ogg,flac,aac,matroska,webm' if kind == 'audio' else 'png_pipe,jpeg_pipe,gif,tiff_pipe,bmp_pipe,webp_pipe,mov')
        process = await asyncio.create_subprocess_exec(executable, '-v', 'error', '-protocol_whitelist', protocol,
            '-format_whitelist', formats, '-i', source, '-show_entries', 'format=duration:stream=width,height', '-of', 'json',
            pass_fds=(fd,), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        async def bounded_output():
            assert process.stdout is not None  # PIPE is explicitly configured.
            output = bytearray()
            while True:
                chunk = await process.stdout.read(min(8192, 65537-len(output)))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > 65536:
                    raise MediaError('media metadata exceeds limit')
            await process.wait()
            return bytes(output)
        try:
            output = await asyncio.wait_for(bounded_output(), timeout=min(5, self.timeout))
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
        try:
            metadata = json.loads(output)
            if process.returncode != 0 or len(output) > 65536:
                raise ValueError()
            if kind == 'audio':
                duration = float(metadata['format']['duration'])
                if not 0 < duration <= 3600:
                    raise ValueError()
            else:
                streams = metadata['streams']
                if not streams or any(not (0 < s['width'] <= 7680 and 0 < s['height'] <= 7680) for s in streams):
                    raise ValueError()
        except (ValueError, KeyError, TypeError, OverflowError):
            raise MediaError('media dimensions/duration unavailable or exceed API limit; send as file instead') from None

    async def download_attachment(self, attachment, budget):
        budget.start_file()
        part = uuid.uuid4().hex + '.part'
        name = uuid.uuid4().hex
        fd = None
        with self._directory() as directory:
            try:
                async with asyncio.timeout(budget.remaining_time()):
                    kind, url = await self._attachment_url(attachment)
                    async with self._open(url) as response:
                        if response.status != 200:
                            raise MediaError('media unavailable or redirect rejected')
                        if response.headers.get('Content-Encoding', 'identity').lower() not in {'identity', ''}:
                            raise MediaError('encoded media rejected')
                        remaining = min(budget.max_file_bytes, budget.max_bytes-budget.used_bytes)
                        if remaining <= 0:
                            raise MediaSecurityError('media total bytes exceeded')
                        length = response.headers.get('Content-Length')
                        if length is not None:
                            try:
                                length = int(length)
                                if length < 0 or length > remaining:
                                    raise ValueError()
                            except ValueError:
                                raise MediaSecurityError('media content length exceeds budget') from None
                        if shutil.disk_usage(self.cache_dir).free < (length if length is not None else remaining)+1048576:
                            raise MediaError('insufficient media cache space')
                        fd = os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=directory)
                        size, prefix = 0, bytearray()
                        async for chunk in response.chunks():
                            budget.consume(len(chunk))
                            size += len(chunk)
                            if size > budget.max_file_bytes:
                                raise MediaSecurityError('media file bytes exceeded')
                            if len(prefix) < 512:
                                prefix.extend(chunk[:512-len(prefix)])
                            # Bounded writes; no detached writer can race cancellation cleanup.
                            view = memoryview(chunk)
                            while view:
                                written = os.write(fd, view)
                                view = view[written:]
                        if size == 0 or (length is not None and size != length):
                            raise MediaError('media empty or truncated')
                        mime = self._mime(kind, response.headers.get('Content-Type',''), bytes(prefix))
                        if kind == 'audio':
                            name += AUDIO_SUFFIXES[mime]
                        os.close(fd); fd = None
                        os.rename(part, name, src_dir_fd=directory, dst_dir_fd=directory)
                        return str(self.cache_dir/name), mime
            except TimeoutError:
                raise MediaError('media deadline exceeded') from None
            except OSError:
                raise MediaError('media cache write failed') from None
            finally:
                if fd is not None:
                    os.close(fd)
                try:
                    os.unlink(part, dir_fd=directory)
                except FileNotFoundError:
                    pass


def refresh_live_media(adapter):
    """Refresh this plugin's stateless downloader after an authorized hot cutover."""
    old = getattr(adapter, 'media', None)
    if old is None or type(old) is Media:
        return
    if old.client is not adapter.client or old.cache_dir.resolve() != (adapter.state_dir/'media').resolve():
        raise MediaError('media does not belong to this MAX adapter')
    adapter.media = Media(old.client, old.cache_dir, transport=old._transport, resolver=old._resolver,
        upload_hosts=old.upload_hosts, download_hosts=old.download_hosts,
        max_upload_bytes=old.max_upload_bytes, timeout=old.timeout, video_preferences=old.video_preferences)
