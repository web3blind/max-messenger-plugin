"""MAX geographic attachments. No downloads, geocoding or consent bypass."""
from dataclasses import dataclass
from typing import cast

MAX_LOCATIONS = 12


@dataclass(frozen=True)
class Location:
    latitude: float
    longitude: float
    context: tuple[str, ...] = ()
    message_id: str | None = None

    def __post_init__(self):
        for value, limit in ((self.latitude, 90), (self.longitude, 180)):
            # Bounds reject NaN/infinity as well as oversized integers, without
            # converting arbitrary input strings or accepting bool as int.
            if type(value) not in (int, float) or not -limit <= value <= limit:
                raise ValueError('Invalid MAX geographic coordinates')
        if (not isinstance(self.context, tuple) or len(self.context) > 2
                or any(x not in ('reply', 'forward', 'linked') for x in self.context)):
            raise ValueError('Invalid MAX location context')
        if self.message_id is not None and (not isinstance(self.message_id, str)
                or not self.message_id or len(self.message_id) > 512):
            raise ValueError('Invalid MAX location message')

    @classmethod
    def from_attachment(cls, attachment, *, context=(), message_id=None):
        if not isinstance(attachment, dict) or attachment.get('type') != 'location':
            raise ValueError('Not a MAX location attachment')
        return cls(cast(float, attachment.get('latitude')), cast(float, attachment.get('longitude')), context, message_id)

    def to_attachment(self):
        return {'type': 'location', 'latitude': self.latitude, 'longitude': self.longitude}

    def to_record(self):
        return {'latitude': self.latitude, 'longitude': self.longitude,
                'context': list(self.context), 'message_id': self.message_id}


def location_button(text='Поделиться местоположением'):
    if not isinstance(text, str) or not text.strip() or len(text) > 128 or '\x00' in text:
        raise ValueError('Invalid MAX location button label')
    # This is a normal human-authored location message, NOT a callback answer
    # or authority to resolve an approval or a particular plugin request.
    return {'type': 'request_geo_location', 'text': text, 'quick': False}


def get_locations(event, *, include_context=False):
    """Immutable snapshots from an admitted event; quoted coordinates opt in."""
    records = getattr(event, '_max_locations', [])
    if not isinstance(records, list):
        return ()
    result = []
    for record in records[:MAX_LOCATIONS]:
        if not isinstance(record, dict) or not isinstance(record.get('context'), list):
            continue
        try:
            point = Location(cast(float, record.get('latitude')), cast(float, record.get('longitude')),
                             tuple(record['context']), record.get('message_id'))
        except ValueError:
            continue
        if include_context or not point.context:
            result.append(point)
    return tuple(result)


def _notice(event, code, text):
    errors = getattr(event, '_max_location_errors', None)
    if errors is None:
        errors = event._max_location_errors = []
    if code not in errors:
        errors.append(code)
        event.text += '\n[' + text + ']'


def append_location(event, attachment, *, context, message_id):
    try:
        point = Location.from_attachment(attachment, context=context,
            message_id=message_id if isinstance(message_id, str) else None)
    except ValueError:
        _notice(event, 'invalid', 'Местоположение с некорректными координатами отклонено.')
        return
    # Transport-local snapshots are for pre-dispatch consumers. Core admission
    # has a closed metadata contract; durable model context is the text below.
    records = getattr(event, '_max_locations', None)
    if records is None:
        records = event._max_locations = []
    if len(records) >= MAX_LOCATIONS:
        _notice(event, 'limit', 'Достигнут безопасный лимит местоположений в сообщении.')
        return
    records.append(point.to_record())
    label = 'Контекст сообщения, не местоположение текущего автора' if context else 'Местоположение, присланное пользователем'
    event.text += f'\n[{label}: широта {point.latitude}, долгота {point.longitude}.]'
