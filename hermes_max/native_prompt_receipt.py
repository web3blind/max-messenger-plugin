"""Immutable known-text delivery receipt for third-party card persistence."""
from gateway.platforms.base import SendResult


class TextReceipt(SendResult):
    """A successful SendResult snapshot without mutable/raw provider metadata."""
    def __init__(self, result):
        for field, value in (('success', True), ('message_id', result.message_id),
                             ('continuation_message_ids', tuple(result.continuation_message_ids)),
                             ('error', None), ('raw_response', None), ('retryable', False),
                             ('retry_after', None), ('error_kind', None)):
            object.__setattr__(self, field, value)

    def __setattr__(self, field, value):
        raise AttributeError('Text receipt is immutable')

    def __delattr__(self, field):
        raise AttributeError('Text receipt is immutable')
