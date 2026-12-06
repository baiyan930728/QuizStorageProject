import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from codex_assist import (model_failure, run_group, QuestionTimeoutError,
                          TransientModelError)


class ModelFailuresTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.clock, self.calls, self.allowed = 0, 0, []
        self.draft = {'id': 'q1', 'number': 1, 'stemHtml': '<p>原题</p>'}
        self.addCleanup(patch.stopall)
        patch('codex_assist.shutil.which', return_value='fake-codex').start()
        patch('codex_assist.time.monotonic', side_effect=lambda: self.clock).start()
        patch('codex_assist.time.sleep', side_effect=self.sleep).start()
        patch('codex_assist.validate_response', return_value=[{'draftId': 'q1'}]).start()
        patch.dict('os.environ', {'QUIZ_CODEX_TRANSIENT_RETRIES': '1'}).start()

    def sleep(self, seconds):
        self.clock += seconds

    def process(self, outcomes):
        def launch(command, **kwargs):
            outcome = outcomes[self.calls]
            self.calls += 1
            output = Path(command[command.index('--output-last-message')+1])
            process = Mock(returncode=1 if outcome[0] == 'error' else 0)

            def communicate(prompt=None, timeout=None):
                self.allowed.append(timeout)
                self.clock += outcome[1]
                if outcome[0] == 'ok':
                    output.write_text('{"questions":[]}', encoding='utf-8')
                    return '', ''
                return outcome[2], ''
            process.communicate = communicate
            return process
        return launch

    def test_first_round_transient_is_deferred_not_immediately_repeated(self):
        with patch('codex_assist.subprocess.Popen', side_effect=self.process([
            ('error', 80, '<html><svg>path noise</svg>Unable to load site</html>')])):
            with self.assertRaises(TransientModelError):
                run_group([self.draft], self.folder, False, catalog={})
        self.assertEqual(self.calls, 1)
        record = json.loads(next((self.folder/'codex-work').glob('call-*.metrics.json')).read_text(encoding='utf-8'))
        self.assertEqual(record['attempts'][0]['status'], 'service_error')
        self.assertEqual(record['durationSeconds'], 80)
        self.assertNotIn('svg', json.dumps(record))

    def test_background_transient_retries_once_with_remaining_shared_budget(self):
        with patch('codex_assist.subprocess.Popen', side_effect=self.process([
            ('error', 80, 'Unable to load site'), ('ok', 110)])):
            result = run_group([self.draft], self.folder, False, timeout_seconds=600, catalog={})
        self.assertEqual(result, [{'draftId': 'q1'}])
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.allowed, [600, 518])
        self.assertEqual(self.clock, 192)

    def test_persistent_service_failure_stops_after_one_retry(self):
        with patch('codex_assist.subprocess.Popen', side_effect=self.process([
            ('error', 20, '503 Service Unavailable'), ('error', 30, 'Unable to load site')])):
            with self.assertRaises(TransientModelError):
                run_group([self.draft], self.folder, False, timeout_seconds=600, catalog={})
        self.assertEqual(self.calls, 2)

    def test_permanent_failures_and_valid_success_never_add_calls(self):
        for outcome, exception in [(('ok', 30), None), (('error', 30, '401 Unauthorized'), RuntimeError),
                                   (('error', 30, 'usage_limit_reached'), RuntimeError)]:
            self.calls = 0
            with patch('codex_assist.subprocess.Popen', side_effect=self.process([outcome])):
                if exception:
                    with self.assertRaises(exception):
                        run_group([self.draft], self.folder, False, timeout_seconds=600, catalog={})
                else:
                    run_group([self.draft], self.folder, False, timeout_seconds=600, catalog={})
            self.assertEqual(self.calls, 1)

    def test_no_retry_when_budget_is_nearly_spent_or_switch_is_off(self):
        with patch('codex_assist.subprocess.Popen', side_effect=self.process([
            ('error', 599, 'Unable to load site')])):
            with self.assertRaises(TransientModelError):
                run_group([self.draft], self.folder, False, timeout_seconds=600, catalog={})
        self.assertEqual(self.calls, 1)
        self.calls = 0
        with patch.dict('os.environ', {'QUIZ_CODEX_TRANSIENT_RETRIES': '0'}), \
             patch('codex_assist.subprocess.Popen', side_effect=self.process([('error', 10, 'Unable to load site')])):
            with self.assertRaises(TransientModelError):
                run_group([self.draft], self.folder, False, timeout_seconds=600, catalog={})
        self.assertEqual(self.calls, 1)

    def test_auth_and_quota_errors_are_not_classified_as_transient(self):
        for text in ('401 Unauthorized Unable to load site', 'usage_limit_reached stream disconnected',
                     '429 Too many requests rate limit'):
            self.assertNotIsInstance(model_failure(text, 1), TransientModelError)


if __name__ == '__main__':
    unittest.main()
