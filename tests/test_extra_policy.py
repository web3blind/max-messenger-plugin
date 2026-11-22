import unittest
from types import SimpleNamespace
from unittest.mock import patch
from hermes_max.config import Settings

class ExtraPolicy(unittest.TestCase):
    def test_reject_invalid_behavior_fields(self):
        for extra in [{'audio_as_voice':'false'},{'webhook_port':True},{'webhook_port':65536},{'webhook_path':'max'},{'ca_file':False},{'allowed_user':['7']},{'allow_all':True}]:
            with self.subTest(extra=extra),patch('gateway.platforms._shared.get_scoped_secret',side_effect=lambda name,default=None:default):
                with self.assertRaises(ValueError):Settings.from_platform(SimpleNamespace(token='',extra=extra))
