"""Native int64s and explicit recipient kinds, not a second session identity."""
import unittest


class TargetTests(unittest.TestCase):
    def test_native_target_roundtrip_has_no_warmed_cache(self):
        from hermes_max.targets import Target, parse_target_ref, validate_target_ref
        for kind, number in [('user', '9223372036854775807'), ('chat', '-9223372036854775808'), ('chat', '0')]:
            ref = f'{kind}:{number}'
            target = Target.parse(ref)
            self.assertEqual(str(target), ref)
            self.assertEqual(target.api_params(), {f'{kind}_id': int(number)})
            self.assertEqual(parse_target_ref(ref), (ref, None))
            self.assertIs(validate_target_ref(ref), True)
        self.assertNotEqual(Target.parse('user:42'), Target.parse('chat:42'))

    def test_ambiguous_or_malformed_target_is_not_repaired(self):
        from hermes_max.targets import Target, parse_target_ref, validate_target_ref
        for ref in ['42', 'user:+42', 'user:042', 'chat:-0', ' chat:1', 'chat:1 ', 'chat:1:2', 'channel:1', 'user:9223372036854775808', 'chat:-9223372036854775809', 'user:1.0']:
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    Target.parse(ref)
                self.assertIsNone(parse_target_ref(ref))
                self.assertIsNot(validate_target_ref(ref), True)

    def test_id_validation_rejects_bool_float_and_noncanonical_string(self):
        from hermes_max.targets import native_id
        for value in [True, False, 1.0, None, ' 1', '01', '-0', '1e3', [], {}]:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    native_id(value)
        self.assertEqual(native_id(9007199254740993), '9007199254740993')


if __name__ == '__main__':
    unittest.main()
