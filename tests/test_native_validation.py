import json
import unittest
from pathlib import Path

class Validation(unittest.TestCase):
    def test_directory_install_works_outside_source_pythonpath(self):
        import os
        import shutil
        import subprocess
        import sys
        import tempfile
        import gateway
        core = Path(gateway.__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'
            plugin = home / 'plugins' / 'max-platform'
            shutil.copytree(Path(__file__).resolve().parents[1], plugin,
                            ignore=shutil.ignore_patterns('dist', '__pycache__'))
            (home / 'config.yaml').write_text('plugins:\n  enabled: [max-platform]\n  isolation: in_process\nplatforms:\n  max:\n    enabled: false\n')
            env = os.environ.copy()
            env.update(HERMES_HOME=str(home), PYTHONPATH=str(core))
            script = '''
import inspect, json, sys
from pathlib import Path
from hermes_cli.plugin_validate import validate_plugin_dir
from hermes_cli.plugins import PluginManager
from gateway.platform_registry import platform_registry
plugin = Path(sys.argv[1])
report = validate_plugin_dir(plugin)
assert report.ok, report.to_dict()
manager = PluginManager()
manager.discover_and_load()
entry = platform_registry.get('max')
assert entry is not None
assert Path(inspect.getfile(entry.adapter_factory)).resolve().is_relative_to(plugin.resolve())
assert 'connectmax' in manager._plugin_commands
assert manager.has_hook('pre_gateway_dispatch')
# Exercise installed native dispatch/ACL/restart with core-only PYTHONPATH.
import importlib.util, unittest
spec = importlib.util.spec_from_file_location('installed_flow', plugin / 'tests/test_connectmax_native.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
suite = unittest.TestSuite(module.NativeFlow(name) for name in (
    'test_issue_unpaired_claim_exact_home_confirm_native_acl_restart',
    'test_cross_profile_code_and_home_are_not_ambient_launch_profile',
    'test_poller_and_real_webhook_share_private_unpaired_handshake',
))
result = unittest.TextTestRunner(verbosity=0).run(suite)
assert result.wasSuccessful()
# Installed button flows load only the installed tests directory, not a top-level
# hermes_max path. Native manager's relative package ownership remains intact.
sys.path.insert(0, str(plugin / 'tests'))
spec = importlib.util.spec_from_file_location('installed_buttons', plugin / 'tests/test_connectmax_buttons.py')
buttons = importlib.util.module_from_spec(spec)
spec.loader.exec_module(buttons)
suite = unittest.TestSuite(buttons.Buttons(name) for name in (
    'test_telegram_real_sdk_dispatch_grants_exact_pair',
    'test_max_callback_canonical_project_grants_exact_pair',
))
result = unittest.TextTestRunner(verbosity=0).run(suite)
assert result.wasSuccessful()
print(json.dumps({'ok': report.ok, 'factory_path': inspect.getfile(entry.adapter_factory)}))
'''
            run = subprocess.run([sys.executable, '-c', script, str(plugin)], cwd=directory,
                                 env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertTrue(json.loads(run.stdout.splitlines()[-1])['ok'])

    def test_native_validator(self):
        from hermes_cli.plugin_validate import validate_plugin_dir
        report=validate_plugin_dir(Path(__file__).resolve().parents[1])
        print('NATIVE_VALIDATOR',json.dumps(report.to_dict(),ensure_ascii=False))
        self.assertTrue(report.ok,report.to_dict())
