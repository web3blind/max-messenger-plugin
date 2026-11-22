"""Per-chat native skill bindings independent of actor/project permissions."""
from dataclasses import replace
import test_adapter
from gateway.config import PlatformConfig
from hermes_max.config import Settings


class ChatSkillBindingTests(test_adapter.AdapterTests):
    async def test_chat_skills_apply_with_projects_disabled_and_stay_scoped(self):
        self.a.config.extra.update(project_chats=[], channel_skill_bindings=[{'id': '-9', 'skills': ['travel-manager']}])
        self.a.settings = Settings.from_platform(self.a.config)
        events = []
        async def receive(event):
            events.append(event)
            event._gateway_accepted = True
        self.a.handle_message = receive
        for actor in [7, 8]:
            self.a.settings = replace(self.a.settings, allowed_users=frozenset({'7', '8'}))
            await self.a.process_update(self.update(kind='chat', actor=actor))
            self.assertEqual(events[-1].auto_skill, ['travel-manager'])
        self.a.config.extra['channel_skill_bindings'] = [{'id': '-10', 'skills': ['travel-manager']}]
        await self.a.process_update(self.update(kind='chat'))
        self.assertIsNone(events[-1].auto_skill)

    async def test_skill_binding_never_grants_access(self):
        self.a.config.extra['channel_skill_bindings'] = [{'id': '-9', 'skills': ['travel-manager']}]
        self.a.settings = Settings.from_platform(self.a.config)
        events = []
        async def receive(event): events.append(event)
        self.a.handle_message = receive
        await self.a.process_update(self.update(kind='chat', actor=8))
        self.assertEqual(events, [])
