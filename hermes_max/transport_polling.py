"""Explicit polling transport; never inspects/creates/deletes subscriptions.

Poller(client, queue, *, limit=100, timeout=30, interval=0.3).
await poll_once() requests GET /updates using queue.marker (omitted only if None),
then atomically admits the complete response and next cursor. It returns admitted
batch length; errors propagate with no cursor advancement. await run() loops until
cancelled, pacing successes and retrying failures with 0.5..30s capped exponential
backoff. It never owns the client/queue lifecycle or delivery handler: caller must
run queue.deliver(process) separately and cancel/await its owned tasks at shutdown.
"""
import asyncio
import math


class Poller:
    def __init__(self, client, queue, *, limit=100, timeout=30, interval=0.3):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError('invalid polling limit')
        if type(timeout) is not int or not 0 <= timeout <= 90:
            raise ValueError('invalid polling timeout')
        if not isinstance(interval, (int, float)) or not math.isfinite(interval) or interval < 0.3:
            raise ValueError('invalid polling interval')
        self.client = client
        self.queue = queue
        self.limit = limit
        self.timeout = timeout
        self.interval = interval
        self.failures = 0

    async def poll_once(self):
        params = {'limit': self.limit, 'timeout': self.timeout}
        marker = self.queue.marker
        if marker is not None:
            params['marker'] = marker
        data = await self.client.request('GET', '/updates', params=params)
        if not isinstance(data, dict) or 'marker' not in data or not isinstance(data.get('updates'), list):
            raise ValueError('invalid polling response')
        self.queue.admit_batch(data['updates'], data['marker'])
        return len(data['updates'])

    async def run(self):
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                # Counter and delay are bounded; no response/secret text is logged.
                self.failures = min(7, self.failures + 1)
                await asyncio.sleep(min(30, 0.5 * 2 ** (self.failures - 1)))
            else:
                self.failures = 0
                await asyncio.sleep(self.interval)
