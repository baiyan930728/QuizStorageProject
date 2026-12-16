import base64
import io
from zipfile import ZipFile
import hashlib
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __package__:
    from . import connection as c, verify_teacher, publish
else:
    import connection as c, verify_teacher, publish


def key(byte):
    raw = b'\0\0\0\x0bssh-ed25519\0\0\0\x20' + byte * 32
    return 'ssh-ed25519 ' + base64.b64encode(raw).decode()


class ConnectionTests(unittest.TestCase):
    @patch.object(publish, 'remote')
    def test_teacher_secret_only_on_stdin(self, remote):
        secret = 'test-only-password-2026'
        result = publish.teacher_account('teacher.1', secret)
        command, data, timeout = remote.call_args.args
        self.assertNotIn(secret, command + result)
        self.assertEqual(data, (secret+'\n').encode())
        self.assertIn('add-teacher', command)
        self.assertIn('--password-stdin', command)
        publish.teacher_account('老师01', secret, reset=True)
        self.assertIn('set-password', remote.call_args.args[0])

    @patch.object(publish, 'remote')
    def test_invalid_teacher_fields_stay_local(self, remote):
        for name, secret in [('','long-password'),('test','short'),('a b','long-password'),
                             ('user','line\nbreak-in-password')]:
            with self.assertRaises(ValueError):
                publish.teacher_account(name, secret)
        remote.assert_not_called()

    def test_cloud_test_package_only_contains_source_and_fixture(self):
        with ZipFile(io.BytesIO(verify_teacher.package())) as z:
            self.assertIn('backend/cloud_server.py', z.namelist())
            self.assertIn('prototype/题库管理.html', z.namelist())
            for name in z.namelist():
                self.assertRegex(name, r'^(backend|prototype)/[^/]+\.(py|js|css|html|sql|json)$')
                if name.endswith('.json'):
                    self.assertEqual(name, 'backend/answer_pdf_template.json')

    @patch.object(c, 'run')
    def test_verification_requires_registered_host(self, run):
        with self.assertRaises(ValueError):
            verify_teacher.verify()
        run.assert_not_called()

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        paths = patch.multiple(c, KEY=folder/'local', KNOWN=folder/'known', PACKAGE=folder/'deps.zip')
        paths.start()
        self.addCleanup(paths.stop)
        c.KEY.touch()
        c.KEY.with_suffix('.pub').write_text(key(b'A') + ' client', encoding='ascii')
        c.PACKAGE.write_bytes(b'package')
        self.ip = '192.0.2.1'

    @patch.object(c.subprocess, 'run')
    def test_unregistered_blocks_ssh(self, run):
        with self.assertRaises(ValueError):
            c.check()
        run.assert_not_called()

    def test_only_trusted_host_key(self):
        for ip, pub in [(self.ip, key(b'A')), (self.ip, 'ssh-ed25519 invalid'),
                        (self.ip, key(b'B') + '\nother'), ('-oProxyCommand=test', key(b'B'))]:
            with self.assertRaises(ValueError):
                c.register(ip, pub)
        self.assertFalse(c.KNOWN.exists())
        c.register(self.ip, key(b'B'))
        c.register(self.ip, key(b'B'))
        with self.assertRaises(ValueError):
            c.register(self.ip, key(b'C'))
        self.assertEqual(c.address(), self.ip)
        self.assertIn(key(b'B'), c.KNOWN.read_text('ascii'))

    @patch.object(c.subprocess, 'run')
    def test_ssh_options(self, run):
        c.register(self.ip, key(b'B'))
        run.return_value = subprocess.CompletedProcess([], 0, b'ok\n', b'')
        self.assertEqual(c.check(), 'ok')
        argv = run.call_args.args[0]
        for option in ('StrictHostKeyChecking=yes', 'IdentitiesOnly=yes', 'BatchMode=yes',
                       'GlobalKnownHostsFile=none', 'quizdeploy@192.0.2.1', str(c.KEY)):
            self.assertIn(option, argv)
        self.assertEqual(run.call_args.kwargs['input'], c.PROBE.encode())

    @patch.object(c, 'run')
    def test_bad_local_archive_blocks_upload(self, run):
        with self.assertRaises(ValueError):
            c.stage()
        run.assert_not_called()

    @patch.object(c, 'EXPECTED_SHA256', hashlib.sha256(b'package').hexdigest())
    @patch.object(c, 'run')
    def test_staging(self, run):
        c.register(self.ip, key(b'B'))
        run.side_effect = ['ok', '', 'verified']
        self.assertEqual(c.stage(), 'verified')
        probe, upload, verify = run.call_args_list
        self.assertEqual(probe.args[0], 'ssh')
        self.assertEqual(upload.args[0], 'scp')
        self.assertIn(str(c.PACKAGE), upload.args[1])
        dest = upload.args[1][-1].split(':')[-1]
        self.assertTrue(dest.endswith('.part'))
        script = verify.args[-1]
        self.assertIn(c.EXPECTED_SHA256 + '  ' + dest, script)
        self.assertLess(script.index('sha256sum -c'), script.index('mv -T'))

    @patch.object(c, 'EXPECTED_SHA256', hashlib.sha256(b'package').hexdigest())
    @patch.object(c, 'run')
    def test_failed_probe_stops_transfer(self, run):
        c.register(self.ip, key(b'B'))
        run.side_effect = RuntimeError('connection refused')
        with self.assertRaises(RuntimeError):
            c.stage()
        run.assert_called_once()


if __name__ == '__main__':
    unittest.main()
