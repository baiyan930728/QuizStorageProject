import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

import cloud_receive
import cloud_server
import cloud_sync
import server


class SyncTest(unittest.TestCase):
    uid = 'a'*32

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.local = self.root/'data/quiz.sqlite3'
        self.target = self.root/'remote'
        self.remote = cloud_server.database_path(self.target)
        cloud_server.initialize(self.target)
        with server.database(self.local) as db:
            server.initialize(db)
            db.execute("INSERT INTO uploads(id,filename,file_ext,status,question_count,actor,created_at) VALUES (?,'private.pdf','pdf','已入库',2,'secret-user','now')",(self.uid,))
            db.execute("INSERT INTO batches VALUES (?,'期末','YW','now',1)",(self.uid,))
            db.execute("INSERT INTO drafts VALUES ('private',?,1,1,'未入库','{}','now')",(self.uid,))
            self.add(db, 1)
            self.add(db, 2, '待审核')
            cloud_sync.enable(db)

    def add(self, db, number, status='已入库'):
        qid = str(number)
        db.execute("""INSERT INTO questions VALUES(?,?,?,'YW','计算','易',
            '<p onclick="test()">2+3</p>','','5','<p>相加</p>','private-note','private-note',
            'private.png','private.png',?,1,'now','now')""", (qid,self.uid,number,status))
        server.import_topic_tags(db,qid,'计算·分数计算')

    def receive(self, packet):
        return cloud_receive.apply(self.target, packet)

    def transfer(self, send=None):
        return cloud_sync.process_one(self.local, send or self.receive, root=self.root)

    def test_approved_only_and_transactional_edit(self):
        packets = []
        def store(packet):
            packets.append(packet)
            return self.receive(packet)
        self.assertTrue(self.transfer(store))
        payload = zlib.decompress(packets[0]).decode()
        self.assertNotIn('private', payload)
        self.assertNotIn('onclick', payload)
        self.assertNotIn('secret-user', payload)
        self.assertEqual(len(json.loads(payload)['questions']),1)
        self.receive(packets[0])
        with server.database(self.local) as db:
            db.execute("UPDATE questions SET answer_html='6'")
            db.rollback()
        self.assertFalse(self.transfer())
        with server.database(self.local) as db:
            db.execute("UPDATE questions SET status='已入库' WHERE id='2'")
            db.execute("UPDATE questions SET answer_html='五',version=2 WHERE id='1'")
            db.execute("UPDATE batches SET title='更新'")
        self.assertTrue(self.transfer(store))
        with self.assertRaises(ValueError):
            self.receive(packets[0])
        with server.database(self.remote) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM questions').fetchone()[0],2)
            self.assertEqual(db.execute("SELECT answer_html FROM questions WHERE id='1'").fetchone()[0],'五')
            self.assertEqual(db.execute('SELECT title FROM batches').fetchone()[0],'更新')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM question_tags').fetchone()[0],4)
        with server.database(self.local) as db:
            db.execute("UPDATE questions SET status='待审核' WHERE id='2'")
        self.transfer()
        with server.database(self.remote) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM questions').fetchone()[0],1)
        with server.database(self.local) as db:
            db.execute("INSERT INTO upload_deletions VALUES (?,'now','secret-user')",(self.uid,))
        self.transfer()
        with server.database(self.remote) as db:
            self.assertEqual(db.execute('SELECT upload_id FROM upload_deletions').fetchone()[0], self.uid)
        with server.database(self.local) as db:
            db.execute('DELETE FROM upload_deletions')
        self.transfer()
        with server.database(self.remote) as db:
            self.assertFalse(db.execute('SELECT * FROM upload_deletions').fetchall())

    def test_lost_response_retry_and_concurrent_update(self):
        def dropped(packet):
            self.receive(packet)
            raise RuntimeError('lost reply')
        self.transfer(dropped)
        self.assertFalse(self.transfer())
        with server.database(self.local) as db:
            self.assertEqual(cloud_sync.status(db)['failed'],1)
            db.execute('UPDATE cloud_outbox SET due=0')
        def changed(packet):
            with server.database(self.local) as db:
                self.add(db, 3)
            return self.receive(packet)
        self.assertTrue(self.transfer(changed))
        self.assertTrue(self.transfer())
        self.assertFalse(self.transfer())
        with server.database(self.local) as db:
            status = cloud_sync.status(db)
            self.assertEqual((status['completed'],status['questions']),(1,2))

    def test_image_and_bad_batch_isolation(self):
        folder = self.root/'data/uploads'/self.uid
        folder.mkdir(parents=True)
        (folder/'page-001.png').write_bytes(b'private original')
        (folder/'figure-001.png').write_bytes(b'figure')
        url = '/api/uploads/'+self.uid+'/files/'
        with server.database(self.local) as db:
            db.execute('UPDATE questions SET figure_html=?', (f'<img src="{url}page-001.png">',))
            db.execute("INSERT INTO batches VALUES ('other','test','B','now',0)")
            self.add(db,3)
            db.execute("UPDATE questions SET batch_id='other' WHERE id='3'")
            db.execute("UPDATE questions SET version=2 WHERE id='3'")
        self.transfer()
        self.transfer()
        with server.database(self.local) as db:
            status = cloud_sync.status(db)
            self.assertEqual((status['failed'],status['completed']),(1,1))
            db.execute('UPDATE questions SET figure_html=? WHERE id=?', (f'<img src="{url}figure-001.png">','1'))
        self.transfer()
        with server.database(self.remote) as db:
            name = db.execute('SELECT filename FROM question_assets').fetchone()[0]
            self.assertEqual((self.target/'data/uploads'/self.uid/name).read_bytes(), b'figure')
            self.assertNotIn('page-001',db.execute("SELECT figure_html FROM questions WHERE id='1'").fetchone()[0])

    def test_corrupt_or_wrong_source_rejected(self):
        with server.database(self.local) as db:
            data=cloud_sync.snapshot(db,self.uid)
        packet,_ = cloud_sync.packet(data,self.uid,self.root)
        self.receive(packet)
        with self.assertRaises(ValueError):
            self.receive(packet[:-2])
        data['source']='other-db'
        data['revision']+=1
        with self.assertRaises(ValueError):
            self.receive(cloud_receive.encode(data)[0])

    def test_manual_sync_retries_delayed_once_and_checks_receipts(self):
        from deployment import publish

        def audit():
            with server.database(self.remote) as db:
                return dict(receipts=db.execute('SELECT batch,revision,digest FROM sync_receipts').fetchall(),
                            counts=dict(db.execute('SELECT batch_id,COUNT(*) FROM questions GROUP BY batch_id')),
                            assets=0)

        with server.database(self.local) as db:
            db.execute("INSERT INTO batches VALUES ('other','test','B','now',0)")
            self.add(db, 3)
            db.execute("UPDATE questions SET batch_id='other' WHERE id='3'")
            db.execute('UPDATE cloud_outbox SET due=9999999999')
        self.assertFalse(self.transfer())
        with (patch.object(server, 'DEFAULT_DB', self.local), patch.object(publish.connection, 'check'),
              patch.object(publish, 'send') as sender, patch.object(publish, 'audit', side_effect=audit)):
            sender.side_effect = lambda packet: {} if json.loads(zlib.decompress(packet))['batch']['id'] == self.uid else self.receive(packet)
            with self.assertRaisesRegex(ValueError, '失败 1 批'):
                publish.manual_sync()
            self.assertEqual(sender.call_count, 2)
            sender.side_effect = self.receive
            self.assertIn('共 2 道题', publish.manual_sync())
            self.assertIn('没有待同步', publish.manual_sync())
            self.assertEqual(sender.call_count, 3)
            with server.database(self.remote) as db:
                db.execute("UPDATE sync_receipts SET digest='wrong'")
            with self.assertRaisesRegex(ValueError, '不一致'):
                publish.manual_sync()
            with server.database(self.local) as db:
                db.execute('UPDATE cloud_settings SET enabled=0')
            with self.assertRaisesRegex(ValueError, '未启用'):
                publish.manual_sync()
