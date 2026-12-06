import sqlite3
import unittest
from unittest.mock import patch

import job_timing as timing


class JobTimingTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:');self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript('CREATE TABLE uploads(id TEXT PRIMARY KEY); INSERT INTO uploads VALUES (\'u\');'
                             'CREATE TABLE codex_jobs(upload_id TEXT,status TEXT,updated_at TEXT);')
        timing.initialize(self.db)

    def test_queue_and_manual_retry_gaps_are_excluded(self):
        timing.reset(self.db,'u')
        self.assertIsNone(timing.get(self.db,'u')['startedAt'])
        timing.begin(self.db,'u','2026-12-06T00:01:00+00:00')
        row=self.db.execute('SELECT * FROM codex_job_timing').fetchone()
        self.assertEqual(timing.record(row,'2026-12-06T00:02:30+00:00')['elapsedSeconds'],90)
        timing.end(self.db,'u','2026-12-06T00:03:00+00:00')
        self.assertEqual(timing.get(self.db,'u')['elapsedSeconds'],120)
        timing.reset(self.db,'u')
        timing.begin(self.db,'u','2026-12-06T12:00:00+00:00')
        timing.end(self.db,'u','2026-12-06T12:00:30+00:00')
        self.assertEqual(timing.get(self.db,'u')['elapsedSeconds'],30)

    def test_background_rounds_accumulate_without_queue_gap(self):
        timing.reset(self.db,'u')
        timing.begin(self.db,'u','2026-12-06T00:00:00+00:00')
        timing.end(self.db,'u','2026-12-06T00:02:00+00:00',False)
        self.assertIsNone(timing.get(self.db,'u')['finishedAt'])
        timing.begin(self.db,'u','2026-12-06T00:30:00+00:00')
        timing.end(self.db,'u','2026-12-06T00:31:00+00:00')
        self.assertEqual(timing.get(self.db,'u')['elapsedSeconds'],180)
        timing.end(self.db,'u','2026-12-06T00:50:00+00:00')
        self.assertEqual(timing.get(self.db,'u')['elapsedSeconds'],180)

    def test_crash_recovery_excludes_offline_time_and_labels_estimate(self):
        timing.begin(self.db,'u','2026-12-06T00:00:00+00:00')
        self.db.execute("INSERT INTO codex_jobs VALUES ('u','running','2026-12-06T00:03:00+00:00')")
        timing.recover(self.db,'2026-12-06T10:00:00+00:00')
        value=timing.get(self.db,'u')
        self.assertEqual(value['elapsedSeconds'],180)
        self.assertTrue(value['estimated'])
        self.assertFalse(value['running'])

    def test_old_or_invalid_timestamps_are_not_invented(self):
        self.assertIsNone(timing.get(self.db,'u'))
        self.assertEqual(timing.difference('now',None),0)
        self.assertEqual(timing.difference('2026-12-06T00:00:00+00:00','2026-12-06T01:00:00+00:00'),0)


if __name__=='__main__':unittest.main()
