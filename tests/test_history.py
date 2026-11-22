import unittest
import httpx
from hermes_max.client import Client


class HistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_cli_reads_through_scoped_client_and_never_connects(self):
        import argparse
        from types import SimpleNamespace
        from unittest.mock import patch
        from hermes_max.read_cli import setup_parser, run
        from gateway.config import PlatformConfig
        parser = argparse.ArgumentParser()
        setup_parser(parser)
        args = parser.parse_args(['--chat', 'chat:-9', '--count', '2'])
        calls = []
        async def endpoint(request):
            calls.append((request.method, request.url.path))
            return httpx.Response(200, json={'messages': []})
        def factory(token, **kwargs):
            return Client(token, transport=httpx.MockTransport(endpoint))
        config = SimpleNamespace(platforms={'max': PlatformConfig(token='fixture', extra={})})
        with patch('gateway.config.load_gateway_config', return_value=config), patch('hermes_max.read_cli.Client', side_effect=factory):
            result = await run(args)
        self.assertEqual(result['returned_count'], 0)
        self.assertEqual(calls, [('GET', '/messages')])

    async def test_permission_denial_and_wrong_chat_are_not_hidden(self):
        from hermes_max.history import read_history
        from hermes_max.client import APIError
        for response in [
            httpx.Response(403, json={'code': 'access.denied'}),
            httpx.Response(200, json={'messages': [{'recipient': {'chat_id': 999}, 'body': {'mid': 'other'}}]}),
            httpx.Response(200, json={'messages': [{'sender': [1], 'recipient': {}, 'body': {'attachments': 'bad'}}]}),
        ]:
            c = Client('fixture', transport=httpx.MockTransport(lambda request: response), retries=0)
            try:
                with self.assertRaises(APIError):
                    await read_history(c, 'chat:-9')
            finally:
                await c.close()

    async def test_history_is_read_only_bounded_and_reports_partial_scope(self):
        from hermes_max.history import read_history
        calls = []
        async def endpoint(request):
            calls.append(request)
            return httpx.Response(200, json={'messages': [
                {'sender': {'user_id': 7, 'first_name': 'Person'}, 'timestamp': 123,
                 'recipient': {'chat_id': -9}, 'body': {'mid': 'mid.1', 'text': 'hello',
                 'attachments': [{'type': 'share', 'payload': {'url': 'https://example.com/a', 'token': 'secret-not-for-output'}}]}}]})
        c = Client('fixture', transport=httpx.MockTransport(endpoint))
        self.addAsyncCleanup(c.close)
        result = await read_history(c, 'chat:-9', count=10, before_ms=200, after_ms=100)
        self.assertEqual([(r.method, r.url.path) for r in calls], [('GET', '/messages')])
        self.assertEqual(dict(calls[0].url.params), {'chat_id': '-9', 'count': '10', 'from': '200', 'to': '100'})
        self.assertEqual(result['returned_count'], 1)
        self.assertFalse(result['complete_history'])
        self.assertEqual(result['messages'][0]['text'], 'hello')
        self.assertNotIn('secret-not-for-output', str(result))
        before = len(calls)
        for target, count in [('user:7', 10), ('chat:-09', 10), ('chat:-9', 101), ('chat:-9', True)]:
            with self.assertRaises(ValueError):
                await read_history(c, target, count=count)
        self.assertEqual(len(calls), before)
