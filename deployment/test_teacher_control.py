import subprocess
import unittest
from unittest.mock import patch

if __package__:
    from . import teacher_control as control, publish
else:
    import teacher_control as control, publish


class TeacherControlTest(unittest.TestCase):
    @patch.object(publish, 'remote')
    def test_only_fixed_commands_and_nonempty_response(self, remote):
        with self.assertRaises(ValueError):
            publish.teacher_control('stop nginx')
        remote.assert_not_called()
        remote.return_value = ''
        with self.assertRaisesRegex(RuntimeError, '未返回'):
            publish.teacher_control('status')

    @patch.object(control, 'healthy', return_value=True)
    @patch.object(control, 'state', side_effect=['inactive', 'active'])
    @patch.object(control.subprocess, 'run')
    def test_start_requires_healthy(self, run, state, healthy):
        run.return_value = subprocess.CompletedProcess([], 0)
        self.assertIn('已启动', control.control('start'))
        run.assert_called_once_with(['/usr/bin/sudo', '-n', '/usr/bin/systemctl', 'start', 'quiz-teacher.service'],
                                    capture_output=True, text=True, timeout=95)
        healthy.assert_called_once()

    @patch.object(control, 'state', return_value='active')
    @patch.object(control, 'healthy', return_value=False)
    @patch.object(control.subprocess, 'run')
    def test_no_success_for_unhealthy_service(self, run, healthy, state):
        with self.assertRaisesRegex(RuntimeError, '内部访问检查失败'):
            control.control('status')
        healthy.return_value = True
        self.assertIn('正在运行', control.control('start'))
        run.assert_not_called()

    @patch.object(control, 'state', side_effect=['active', 'inactive', 'inactive', 'inactive'])
    @patch.object(control, 'port_closed', side_effect=[True, False])
    @patch.object(control.subprocess, 'run')
    def test_stop_checks_port_and_no_repeat(self, run, closed, state):
        run.return_value = subprocess.CompletedProcess([], 0)
        self.assertIn('端口已释放', control.control('stop'))
        self.assertEqual(run.call_args.args[0][-2:], ['stop', 'quiz-teacher.service'])
        with self.assertRaisesRegex(RuntimeError, '未能确认'):
            control.control('status')
        self.assertEqual(run.call_count, 1)

    @patch.object(control, 'state', return_value='active')
    @patch.object(control.subprocess, 'run')
    def test_permission_error(self, run, state):
        run.return_value = subprocess.CompletedProcess([], 1, stderr='sudo: a password is required')
        with self.assertRaisesRegex(RuntimeError, '启停授权'):
            control.control('stop')

    @patch.object(control, 'HTTPConnection')
    def test_rejects_wrong_health_response(self, connection):
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.side_effect = [b'{"ok":true,"mode":"local","codexAvailable":false}', b'not json',
                                     b'{"ok":true,"mode":"cloud","codexAvailable":false}']
        self.assertFalse(control.healthy())
        self.assertFalse(control.healthy())
        self.assertTrue(control.healthy())
