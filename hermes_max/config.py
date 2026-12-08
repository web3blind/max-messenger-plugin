"""Strict YAML behavior policy; only credentials use Hermes scoped secret lookup."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from .targets import native_id

# Native gateway loader promotes these core-owned policies into PlatformConfig.extra.
# They must remain available to Hermes; MAX validates only its own behavior fields.
_CORE_EXTRA_KEYS = frozenset({
    'allow_from', 'group_allow_from', 'allow_admin_from', 'group_allow_admin_from',
    'user_allowed_commands', 'group_user_allowed_commands', 'dm_policy', 'group_policy',
    'unauthorized_dm_behavior', 'notice_delivery', 'reply_prefix', 'reply_in_thread',
    'cron_continuable_surface', 'send_read_receipts', 'free_response_channels',
    'mention_patterns', 'exclusive_bot_mentions', 'channel_prompts', 'channel_skill_bindings',
    'gateway_restart_notification', 'typing_indicator', 'typing_status_text',
    '_enabled_explicit',
    'group_sessions_per_user', 'thread_sessions_per_user',
})


def _ids(extra: dict, name: str) -> frozenset[str]:
    values = extra.get(name, [])
    if not isinstance(values, list):
        raise ValueError(f'{name} must be a YAML list of decimal MAX IDs')
    return frozenset(native_id(value) for value in values)


def _boolean(extra: dict, name: str, default: bool) -> bool:
    value = extra.get(name, default)
    if type(value) is not bool:
        raise ValueError(f'{name} must be a YAML boolean')
    return value


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    transport: str
    allowed_users: frozenset[str]
    allowed_chats: frozenset[str]
    require_mention: bool = True
    allow_channels: bool = False
    webhook_secret: str = field(default='', repr=False)
    free_response_chats: frozenset[str] = field(default_factory=frozenset)
    # None retains the legacy text-only project interface; [] disables all lanes.
    project_chats: frozenset[str] | None = None
    comment_watch_chats: frozenset[str] = field(default_factory=frozenset)
    comment_chats: tuple = ()

    shared_project_chats: frozenset[str] = field(default_factory=frozenset)
    project_navigator_chats: frozenset[str] = field(default_factory=frozenset)

    project_tag_mode: str = 'messages'
    project_tag_modes: dict[str, str] = field(default_factory=dict)

    def tag_mode_for(self, chat_id: str) -> str:
        return self.project_tag_modes.get(chat_id.removeprefix('chat:'), self.project_tag_mode)

    def project_scope(self, chat_id: str, actor: str) -> str:
        # Storage namespace only; never a native sender or authorization principal.
        return 'shared' if self.shared_projects_enabled(chat_id) else actor

    def shared_projects_enabled(self, chat_id: str) -> bool:
        return self.projects_enabled(chat_id) and chat_id.removeprefix('chat:') in self.shared_project_chats

    def projects_enabled(self, chat_id: str) -> bool:
        return self.project_chats is None or chat_id.removeprefix('chat:') in self.project_chats

    @classmethod
    def from_platform(cls, platform_config) -> 'Settings':
        from gateway.platforms._shared import get_scoped_secret
        extra = platform_config.extra
        if not isinstance(extra, dict):
            raise ValueError('MAX extra must be a mapping')
        known = {'transport', 'allowed_users', 'allowed_chats', 'require_mention', 'free_response_chats', 'project_chats', 'shared_project_chats', 'project_navigator_chats', 'project_tag_mode', 'project_tag_modes', 'comment_watch_chats', 'comment_chats', 'allow_channels', 'audio_as_voice', 'ca_file', 'webhook_port', 'webhook_path', 'webhook_public_url', 'webhook_tls_cert', 'webhook_tls_key'}
        if set(extra) - known - _CORE_EXTRA_KEYS:
            raise ValueError('Unknown MAX extra settings; consult docs/CONFIGURATION.md')
        tag_mode = extra.get('project_tag_mode', 'messages')
        if not isinstance(tag_mode, str) or tag_mode not in ('off', 'messages', 'switch'):
            raise ValueError('project_tag_mode must be off, messages or switch')
        tag_modes = extra.get('project_tag_modes', {})
        if not isinstance(tag_modes, dict):
            raise ValueError('project_tag_modes must be a mapping of raw MAX chat IDs to modes')
        for chat, mode in tag_modes.items():
            if not isinstance(chat, str) or native_id(chat) != chat:
                raise ValueError('project_tag_modes keys must be canonical decimal MAX ID strings')
            if not isinstance(mode, str) or mode not in ('off', 'messages', 'switch'):
                raise ValueError('project_tag_modes values must be off, messages or switch')
        _boolean(extra, 'audio_as_voice', True)
        port = extra.get('webhook_port', 8089)
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError('MAX webhook_port must be an integer in 0..65535')
        path = extra.get('webhook_path', '/max')
        if not isinstance(path, str) or re.fullmatch(r'/[A-Za-z0-9_/-]{1,127}', path) is None:
            raise ValueError('MAX webhook_path must be a simple absolute path')
        ca = extra.get('ca_file')
        if ca is not None and (not isinstance(ca, str) or not ca.startswith('/') or '\x00' in ca):
            raise ValueError('MAX ca_file must be an absolute operator-verified path')
        cert, key = extra.get('webhook_tls_cert'), extra.get('webhook_tls_key')
        if bool(cert) != bool(key):
            raise ValueError('MAX webhook TLS needs both certificate and key paths')
        for value in (cert, key):
            if value is not None and (not isinstance(value, str) or not value.startswith('/') or '\x00' in value):
                raise ValueError('MAX webhook TLS paths must be absolute operator-managed paths')
        transport = extra.get('transport', 'webhook')
        if transport not in ('polling', 'webhook'):
            raise ValueError('transport must be polling or webhook; no automatic fallback')
        # PlatformConfig belongs to the same scope as the loader/caller. Never cache settings
        # globally or reconstruct a secondary token from the process environment.
        token = get_scoped_secret('MAX_BOT_TOKEN', None)
        if token is None:
            token = platform_config.token or ''
        secret = get_scoped_secret('MAX_WEBHOOK_SECRET', '')
        if not isinstance(token, str) or not isinstance(secret, str):
            raise ValueError('MAX credentials must be strings')
        pending_setup = 'transport' not in extra and not secret
        if transport == 'webhook' and not pending_setup and re.fullmatch(r'[A-Za-z0-9_-]{5,256}', secret) is None:
            raise ValueError('webhook requires MAX_WEBHOOK_SECRET: 5–256 ASCII letters, digits, _ or -')
        comments = ()
        if 'comment_chats' in extra:
            from .comment_threads import parse_comment_chats
            comments = parse_comment_chats(extra['comment_chats'])
        return cls(token, transport, _ids(extra, 'allowed_users'), _ids(extra, 'allowed_chats'),
                   _boolean(extra, 'require_mention', True), _boolean(extra, 'allow_channels', False), secret,
                   _ids(extra, 'free_response_chats'),
                   _ids(extra, 'project_chats') if 'project_chats' in extra else None,
                   _ids(extra, 'comment_watch_chats'), comments, _ids(extra, 'shared_project_chats'),
                   _ids(extra, 'project_navigator_chats'), tag_mode, dict(tag_modes))

    def permits(self, user_id: object, chat_id: object, chat_type: str, *, grants=None, policy=None) -> bool:
        """Adapter gate in addition to core authorization, before media/LLM work."""
        try:
            user, chat = native_id(user_id), native_id(chat_id)
        except ValueError:
            return False
        if grants is not None and grants.permits(user, chat, chat_type, policy=policy):
            return True
        if user not in self.allowed_users:
            return False
        if chat_type == 'dialog':
            return True
        if chat_type == 'chat':
            return chat in self.allowed_chats
        if chat_type == 'channel':
            return self.allow_channels and chat in self.allowed_chats
        return False
