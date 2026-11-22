"""Join owned resource cleanup even when the caller is cancelled repeatedly."""
import asyncio


async def join_cleanup(awaitable):
    task=asyncio.ensure_future(awaitable)
    cancelled=False
    while True:
        try:
            return await asyncio.shield(task),cancelled
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled=True


async def complete_cleanup(awaitable):
    result,cancelled=await join_cleanup(awaitable)
    if cancelled:
        raise asyncio.CancelledError()
    return result
