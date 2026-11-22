"""Protect successful HTTP response cleanup from native task cancellation."""
import httpx
from .runtime_cleanup import complete_cleanup


class CleanupStream(httpx.AsyncByteStream):
    def __init__(self, stream):
        self._stream = stream

    async def __aiter__(self):
        async for chunk in self._stream:
            yield chunk

    async def aclose(self):
        # Response.aclose() marks itself closed before awaiting the stream.
        # Join this first close: a retry after interrupted cleanup is too late.
        await complete_cleanup(self._stream.aclose())


async def protect_response_cleanup(response):
    response.stream = CleanupStream(response.stream)
