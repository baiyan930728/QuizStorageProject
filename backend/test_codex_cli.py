from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import codex_cli


class CodexCliTest(unittest.TestCase):
    def test_healthy_path_does_not_probe_desktop(self):
        with patch('codex_cli.shutil.which',return_value='fake-cli'),patch('codex_cli._bin_root',side_effect=AssertionError('No scan')):
            self.assertEqual(codex_cli.require(),'fake-cli')

    def test_updated_desktop_is_found_with_old_service_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);old=root/'old/codex.exe';old.parent.mkdir();old.write_bytes(b'old')
            with patch('codex_cli.shutil.which',return_value=None),patch('codex_cli.sys.platform','win32'),patch('codex_cli._bin_root',return_value=root),patch('codex_cli.subprocess.run',side_effect=AssertionError('No shell probe')):
                self.assertEqual(codex_cli.resolve(),str(old))
                old.unlink()
                new=root/'new/codex.exe';new.parent.mkdir();new.write_bytes(b'new')
                self.assertEqual(codex_cli.resolve(),str(new))

    def test_disappeared_executable_retries_launch_once_preserving_arguments(self):
        process=Mock()
        with patch('codex_cli.subprocess.Popen',side_effect=[FileNotFoundError(),process]) as launch,patch('codex_cli.require',return_value='new-cli'):
            self.assertIs(codex_cli.popen(['old-cli','exec','--sandbox','read-only'],cwd='work'),process)
            self.assertEqual(launch.call_args.args[0],['new-cli','exec','--sandbox','read-only'])
            self.assertEqual(launch.call_count,2)

    def test_missing_install_reports_retriable_environment_problem(self):
        with patch('codex_cli.resolve',return_value=None):
            with self.assertRaisesRegex(RuntimeError,'可能正在更新'):codex_cli.require()

    def test_non_windows_does_not_probe_windows_installation(self):
        with patch('codex_cli.shutil.which',return_value=None),patch('codex_cli.sys.platform','linux'),patch('codex_cli._bin_root',side_effect=AssertionError('No scan')):
            self.assertIsNone(codex_cli.resolve())
