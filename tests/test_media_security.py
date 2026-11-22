import socket
import ssl
import unittest
from hermes_max.media_security import resolve_destination, PinnedResolver, MediaSecurityError, MediaBudget, iter_attachments
from hermes_max.tls import api_ssl_context, media_ssl_context


class SecurityTests(unittest.IsolatedAsyncioTestCase):
    async def test_https_mixed_dns_private_and_pinned_resolution(self):
        async def public(host, port): return ['93.184.216.34', '2606:4700::1111']
        async def mixed(host, port): return ['93.184.216.34', '127.0.0.1']
        for url in ('http://files.test/a', 'https://user:pass@files.test/a', 'https://127.0.0.1/a', 'https://files.test:444/a', 'https://files.test/#x', 'https://files.test/\\evil'):
            with self.assertRaises(MediaSecurityError):
                await resolve_destination(url, resolver=public)
        with self.assertRaises(MediaSecurityError):
            await resolve_destination('https://files.test/a', resolver=mixed)
        for url in ('https://[64:ff9b::7f00:1]/a', 'https://[64:ff9b:1::7f00:1]/a'):
            with self.assertRaises(MediaSecurityError):
                await resolve_destination(url)
        destination = await resolve_destination('https://files.test/a', resolver=public)
        resolver = PinnedResolver(destination)
        rows = await resolver.resolve('files.test', 443, socket.AF_INET)
        self.assertEqual([r['host'] for r in rows], ['93.184.216.34'])
        with self.assertRaises(MediaSecurityError):
            await resolver.resolve('other.test', 443)
        await resolver.close()
        with self.assertRaises(MediaSecurityError):
            await resolve_destination('https://files.test/a', resolver=public, allowed_hosts={'other.test'})

    async def test_incremental_traversal_shares_budget_without_double_count(self):
        budget = MediaBudget(max_files=2)
        message = {'body': {'attachments':[{'type':'image'}, {'type':'video'}]}}
        result = []
        for attachment in iter_attachments(message, budget):
            budget.start_file()
            result.append(attachment['type'])
        self.assertEqual(result, ['image','video'])

    def test_shared_budget_and_bounded_link_traversal(self):
        budget = MediaBudget(max_files=2, max_bytes=10, max_file_bytes=8)
        budget.start_file(); budget.consume(6)
        budget.start_file()
        with self.assertRaises(MediaSecurityError): budget.consume(5)
        with self.assertRaises(MediaSecurityError): budget.start_file()
        message = {'body': {'attachments': [{'type':'image'}]}, 'link': {'message': {'attachments':[{'type':'video'}]}}}
        self.assertEqual([x['type'] for x in iter_attachments(message, MediaBudget())], ['image','video'])
        with self.assertRaises(MediaSecurityError):
            list(iter_attachments(message, MediaBudget(max_files=1)))
        cyclic = {}; cyclic['link'] = {'message': cyclic}
        with self.assertRaises(MediaSecurityError): list(iter_attachments(cyclic, MediaBudget(max_depth=2)))

    def test_tls_is_verified_and_separate(self):
        api = api_ssl_context(); media = media_ssl_context()
        self.assertIsNot(api, media)
        for context in (api, media):
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        with self.assertRaises(OSError): api_ssl_context('/nonexistent/ca.pem')
