import unittest
from typing import TYPE_CHECKING
from dataclasses import FrozenInstanceError, replace
from unittest.mock import AsyncMock
import test_adapter
if TYPE_CHECKING:
    from hermes_max.adapter import MaxAdapter


class LocationAdapterTests(unittest.IsolatedAsyncioTestCase):
    a: 'MaxAdapter'
    sent: list
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    update = test_adapter.AdapterTests.update

    async def collect(self, update):
        events = []
        async def handle(event):
            events.append(event)
            event._gateway_accepted = True
        self.a.handle_message = handle
        await self.a.process_update(update)
        return events

    async def test_inbound_location_is_text_and_structured_without_download(self):
        self.a._state()
        assert self.a.media is not None
        self.a.media.download_attachment = AsyncMock(side_effect=AssertionError('No download'))
        update = self.update('Here')
        update['message']['body']['attachments'] = [
            {'type': 'location', 'latitude': 55.75, 'longitude': 37.61}]
        event, = await self.collect(update)
        self.assertIn('55.75', event.text)
        self.assertIn('37.61', event.text)
        self.assertNotIn('не поддерживается', event.text)
        self.assertEqual(event.media_urls, [])
        point, = self.a.get_locations(event)
        self.assertEqual((point.latitude, point.longitude, point.context, point.message_id),
                         (55.75, 37.61, (), 'm'))
        with self.assertRaises(FrozenInstanceError):
            point.latitude = 0
        event._max_locations[0]['latitude'] = 1
        self.assertEqual(event.metadata, {})
        self.assertEqual(point.latitude, 55.75)
        self.a.media.download_attachment.assert_not_awaited()

    async def test_location_and_errors_pass_native_metadata_contract(self):
        from gateway.session_envelope import _native_metadata
        cases = [
            [{'type': 'location', 'latitude': 1, 'longitude': 2}],
            [{'type': 'location', 'latitude': True, 'longitude': 2}],
            [{'type': 'location', 'latitude': 1, 'longitude': 2}] * 14,
        ]
        for attachments in cases:
            update = self.update('')
            update['message']['body']['attachments'] = attachments
            event, = await self.collect(update)
            self.assertEqual(_native_metadata(event), {})
            self.assertIn('Местоположение', event.text)
            from types import SimpleNamespace
            from gateway.session_envelope import _validate_native, _adapter_event
            runner = SimpleNamespace(
                config=SimpleNamespace(multiplex_profiles=False),
                _adapter_flag=lambda *args: False,
                _adapter_profile_for_source=lambda source: None,
                _is_user_authorized_for_source=lambda source, **kwargs: source.user_id == '7',
                _adapter_for_source=lambda source: self.a,
            )
            encoded = _validate_native(runner, _adapter_event(event))
            self.assertEqual(encoded['user_id'], '7')
        # Never make the closed core contract accept arbitrary MAX metadata.
        event.metadata['unknown'] = True
        self.assertIsNone(_native_metadata(event))

    async def test_quoted_location_is_not_current_sender_location(self):
        update = self.update('Look at this reply')
        update['message']['body']['attachments'] = [{'type': 'location', 'latitude': 0, 'longitude': 0}]
        update['message']['link'] = {'type': 'reply', 'sender': {'user_id': 8}, 'message': {
            'mid': 'quoted', 'attachments': [{'type': 'location', 'latitude': -90, 'longitude': 180}]}}
        event, = await self.collect(update)
        self.assertEqual(len(self.a.get_locations(event)), 1)
        main, quoted = self.a.get_locations(event, include_context=True)
        self.assertEqual(main.context, ())
        self.assertEqual((quoted.context, quoted.message_id), (('reply',), 'quoted'))
        self.assertIn('Контекст', event.text)

    async def test_forwarded_location_is_context_only(self):
        update = self.update('Forward')
        update['message']['link'] = {'type': 'forward', 'message': {
            'mid': 'forwarded', 'attachments': [{'type': 'location', 'latitude': 1, 'longitude': 2}]}}
        event, = await self.collect(update)
        self.assertEqual(self.a.get_locations(event), ())
        point, = self.a.get_locations(event, include_context=True)
        self.assertEqual(point.context, ('forward',))

    async def test_acl_and_addressing_still_apply(self):
        for update in [self.update(actor=8), self.update('', kind='chat')]:
            self.a.settings = replace(self.a.settings, require_mention=True)
            update['message']['body']['attachments'] = [{'type': 'location', 'latitude': 1, 'longitude': 2}]
            self.assertEqual(await self.collect(update), [])

    async def test_invalid_and_excess_locations_are_bounded(self):
        update = self.update('')
        update['message']['body']['attachments'] = [
            {'type': 'location', 'latitude': '55', 'longitude': 2},
            {'type': 'location', 'latitude': True, 'longitude': 2},
            {'type': 'location', 'latitude': float('nan'), 'longitude': 2},
            *[{'type': 'location', 'latitude': 1, 'longitude': 2} for _ in range(14)]]
        event, = await self.collect(update)
        self.assertEqual(len(self.a.get_locations(event)), 12)
        self.assertIn('некорректными', event.text)
        self.assertIn('лимит', event.text)
        self.assertLess(len(event.text), 1600)

    async def test_send_location_has_native_coordinates_and_preserves_reply(self):
        meta = {'format': 'html'}
        result = await self.a.send_location('chat:-9', 0, -180, caption='Point', reply_to='parent', metadata=meta)
        self.assertTrue(result.success)
        body = self.sent[-1][3]
        self.assertEqual(body['attachments'], [{'type': 'location', 'latitude': 0, 'longitude': -180}])
        self.assertEqual(body['link'], {'type': 'reply', 'mid': 'parent'})
        self.assertEqual(meta, {'format': 'html'})

    async def test_request_location_requires_confirmation_not_callback_capability(self):
        result = await self.a.request_location('chat:-9', 'Share if you want', button_text='Share location')
        self.assertTrue(result.success)
        button, = self.sent[-1][3]['attachments'][0]['payload']['buttons'][0]
        self.assertEqual(button, {'type': 'request_geo_location', 'text': 'Share location', 'quick': False})
        self.assertEqual(self.a.location_button('Share'),
                         {'type': 'request_geo_location', 'text': 'Share', 'quick': False})

    async def test_invalid_outbound_never_posts_or_discards_other_attachments(self):
        for lat, lon in [(True, 2), (91, 2), (1, 181), (float('inf'), 0), ('1', 2)]:
            self.assertFalse((await self.a.send_location('chat:-9', lat, lon)).success)
        meta = {'attachments': [{'type': 'location', 'latitude': 1, 'longitude': 2}]}
        self.assertFalse((await self.a.send_location('chat:-9', 1, 2, metadata=meta)).success)
        self.assertFalse((await self.a.request_location('chat:-9', metadata=meta)).success)
        self.assertFalse((await self.a.request_location('chat:-9', button_text='')).success)
        self.assertEqual(self.sent, [])


class LocationValueTests(unittest.TestCase):
    def test_raw_outbound_locations_are_validated(self):
        from hermes_max.media import validate_attachments, MediaError
        validate_attachments([{'type': 'location', 'latitude': 1, 'longitude': 2}])
        for attachment in [{'type': 'location'}, {'type': 'location', 'latitude': False, 'longitude': 2},
                           {'type': 'location', 'payload': {'latitude': 1, 'longitude': 2}}]:
            with self.assertRaises(MediaError):
                validate_attachments([attachment])

    def test_roundtrip_and_bad_coordinates(self):
        from hermes_max.location import Location
        for latitude, longitude in [(0, 0), (-90, -180), (90, 180), (1.23456789, -2.3)]:
            point = Location(latitude, longitude)
            self.assertEqual(Location.from_attachment(point.to_attachment()), point)
        for value in [None, True, '1', float('nan'), float('inf'), 10**500]:
            with self.assertRaises(ValueError):
                Location(value, 0)
            with self.assertRaises(ValueError):
                Location(0, value)
