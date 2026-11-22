"""One codec at the MAX HTTP/target boundary; session keys remain Hermes-owned."""
from dataclasses import dataclass
import re

_INTEGER = re.compile(r'(?:0|-?[1-9][0-9]*)', re.ASCII)


def native_id(value: object) -> str:
    """Accept canonical decimal int64 only, without repairing malformed tokens."""
    if type(value) is int:
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        raise ValueError('MAX ID must be a decimal int64')
    if len(text) > 20 or _INTEGER.fullmatch(text) is None:
        raise ValueError('MAX ID must be a canonical decimal int64')
    if not -(2**63) <= int(text) < 2**63:
        raise ValueError('MAX ID is outside int64')
    return text


@dataclass(frozen=True)
class Target:
    kind: str
    id: str

    def __post_init__(self):
        if self.kind not in ('user', 'chat'):
            raise ValueError('MAX target must start with user: or chat:')
        object.__setattr__(self, 'id', native_id(self.id))

    @classmethod
    def parse(cls, ref: str) -> 'Target':
        if not isinstance(ref, str) or ':' not in ref:
            raise ValueError('Use user:<user_id> or chat:<chat_id>, not a bare number')
        kind, number = ref.split(':', 1)
        return cls(kind, number)

    def __str__(self) -> str:
        return f'{self.kind}:{self.id}'

    def api_params(self) -> dict[str, int]:
        return {f'{self.kind}_id': int(self.id)}


def parse_target_ref(ref: str) -> tuple[str, None] | None:
    """PlatformEntry.parse_target_ref_fn contract; no thread/lane syntax yet."""
    try:
        return str(Target.parse(ref)), None
    except ValueError:
        return None


def parse_project_ref(ref: str):
    """user:/chat: targets optionally qualified by #project=<32 hex ID>."""
    if not isinstance(ref, str):
        return None
    parts = ref.split('#project=')
    if len(parts) == 1:
        return parse_target_ref(ref)
    if len(parts) != 2 or re.fullmatch(r'[0-9a-f]{32}', parts[1]) is None:
        return None
    base = parse_target_ref(parts[0])
    return (base[0], 'max-project-' + parts[1]) if base else None


def validate_project_target(ref: str):
    return True if parse_project_ref(ref) is not None else 'MAX target must be user:<id> or chat:<id>, optionally #project=<project ID>'


def validate_target_ref(ref: str) -> bool | str:
    try:
        Target.parse(ref)
    except ValueError:
        return 'MAX target requires user:<user_id> or chat:<chat_id> with a canonical int64'
    return True
