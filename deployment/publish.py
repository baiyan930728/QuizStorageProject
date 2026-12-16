"""Private teacher release and local-to-ECS transfer over pinned SSH."""
from __future__ import annotations

import argparse
import base64
from contextlib import closing
import hashlib
import json
import re
import shlex
import sqlite3
import sys
from pathlib import Path
import time

if __package__:
    from . import connection, verify_teacher
else:
    import connection, verify_teacher

BASE = '/opt/quizstorage'
CURRENT = BASE+'/app/teacher/current'
PYTHON = BASE+'/venv/bin/python -IB'


def remote(command, data, timeout=120):
    return connection.run('ssh', ['-T', connection.USER+'@'+connection.address(), command], timeout, data)


def teacher_control(action):
    if action not in ('status', 'start', 'stop'):
        raise ValueError('未知的云端操作')
    script = Path(__file__).with_name('teacher_control.py').read_bytes()
    result = remote(f'{PYTHON} - {action}', script, timeout=145)
    if not result:
        raise RuntimeError('服务器未返回操作结果，请重新查看运行状态。')
    return result


def teacher_account(username, password, *, reset=False):
    username = username.strip()
    if not re.fullmatch(r'[\w.][\w.@-]{0,63}', username):
        raise ValueError('账号限 1 至 64 字，可用中英文、数字、下划线、点、@ 和短横线')
    if not 12 <= len(password) <= 256 or any(c in password for c in '\r\n\0'):
        raise ValueError('密码须为 12 至 256 个字符，不能包含换行')
    action = 'set-password' if reset else 'add-teacher'
    command = (f'umask 077 && {BASE}/venv/bin/python -B {CURRENT}/backend/cloud_server.py '
               f'{action} --state {BASE} --user {shlex.quote(username)} --password-stdin')
    try:
        remote(command, (password+'\n').encode('utf8'), 30)
    except RuntimeError as exc:
        if 'UNIQUE constraint failed: users.username' in str(exc):
            raise ValueError('该教师账号已存在') from None
        raise
    return f'云端教师 {username} 已重置密码，原登录已注销。' if reset else f'已创建云端教师账号 {username}。'


def send(packet):
    return json.loads(remote(f'umask 077 && cd {BASE} && {BASE}/venv/bin/python -B '
                             f'{CURRENT}/backend/cloud_receive.py {BASE}', packet, 300))


def install():
    """Install an immutable code release and initialize only a new, empty teacher DB."""
    connection.check()
    payload = verify_teacher.package(tests=False)
    digest = hashlib.sha256(payload).hexdigest()
    script = f"""set -eu
umask 077
cd {BASE}
test "$(id -un)" = quizdeploy
test -w app/teacher && test -w data && test -w backups/teacher
{PYTHON} - <<'RELEASE'
import os, base64, hashlib, io, pathlib, subprocess, sys, tempfile, zipfile, uuid
root = pathlib.Path.cwd()
directory = root / 'app/teacher'
data = base64.b64decode('{base64.b64encode(payload).decode()}', validate=True)
if hashlib.sha256(data).hexdigest() != '{digest}':
    raise SystemExit('程序包校验失败')
release = directory / ('build-' + uuid.uuid4().hex)
release.mkdir(mode=0o700)
with zipfile.ZipFile(io.BytesIO(data)) as z:
    z.extractall(release)
subprocess.run([sys.executable, '-B', str(release / 'backend/cloud_server.py'),
                'init','--state',str(root)],check=True)
link = directory / ('.link-' + uuid.uuid4().hex)
link.symlink_to(release.name)
os.replace(link, directory / 'current')
print('教师端代码已就绪',release.name)
RELEASE
"""
    return remote('sh -s', script)


def audit():
    script = f"""set -eu
cd {BASE}
{PYTHON} - <<'VERIFY'
import sqlite3, json, pathlib, hashlib
db = sqlite3.connect('file:data/cloud.sqlite3?mode=ro',uri=True)
db.execute('BEGIN')
rows = db.execute('SELECT batch,revision,digest FROM sync_receipts').fetchall()
visible = " FROM questions q WHERE NOT EXISTS(SELECT 1 FROM upload_deletions d WHERE d.upload_id=q.batch_id)"
counts = dict(db.execute("SELECT q.batch_id,COUNT(*)" + visible + " GROUP BY q.batch_id"))
assets = db.execute("SELECT DISTINCT q.batch_id,a.filename FROM question_assets a JOIN questions q ON q.id=a.question_id").fetchall()
for batch, name in assets:
    file = pathlib.Path('data/uploads')/batch/name
    if hashlib.sha256(file.read_bytes()).hexdigest()!=name.split('.')[0]:
        raise SystemExit('云端配图校验失败')
if db.execute('PRAGMA quick_check').fetchone()[0]!='ok' or db.execute('PRAGMA foreign_key_check').fetchone():
    raise SystemExit('云端数据库校验失败')
print(json.dumps(dict(receipts=rows,counts=counts,assets=len(assets))))
VERIFY
"""
    return json.loads(remote('sh -s', script))


def audit_summary():
    status = local('status')
    if not status['enabled']:
        raise ValueError('此本地库未启用云端同步')
    if status['completed'] != status['total']:
        errors = '\n'.join(f"{row['title']} · {row['error']}" for row in status['failures'])
        raise ValueError(f"已同步 {status['completed']} / {status['total']} 批，失败 {status['failed']} 批。"
                         f"未确认的变更保留在本地，可再次手动同步。\n{errors}")
    return local('audit')


def manual_sync(progress=None):
    """Take one bounded pass over pending batches, including delayed retries."""
    batches = local('pending')
    if batches:
        connection.check()
        for index, batch in enumerate(batches, 1):
            if progress:
                progress(f'正在同步第 {index} / {len(batches)} 批')
            local('retry', batch)
    if progress:
        progress('正在核对云端回执、题数与配图')
    report = audit_summary()
    summary = f'本次待同步的 {len(batches)} 批均已确认。' if batches else '没有待同步的变更。'
    return summary + '\n' + report


def local(action, batch=None):
    backend = str(connection.ROOT/'backend')
    if backend not in sys.path:
        sys.path.insert(0, backend)
    import cloud_sync
    import server
    path = server.DEFAULT_DB
    if not path.is_file():
        raise ValueError('未找到本地数据库')
    if action == 'pending':
        with server.database(path) as db:
            if not cloud_sync.enabled(db):
                raise ValueError('此本地库未启用云端同步')
            return [r[0] for r in db.execute(
                'SELECT batch FROM cloud_outbox WHERE revision>sent ORDER BY due,batch')]
    if action == 'retry':
        return cloud_sync.process_one(path, send, batch=batch)
    if action == 'enable':
        connection.check()
        directory = connection.ROOT/'work/cloud-setup'
        directory.mkdir(parents=True, exist_ok=True)
        backup = directory / ('before-sync-' + str(time.time_ns()) + '.sqlite3')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as source, closing(sqlite3.connect(backup)) as target:
            source.backup(target)
            if target.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                raise ValueError('备份校验失败，未启用同步')
        print('本地备份', backup)
        with server.database(path) as db:
            cloud_sync.enable(db)
    elif action == 'drain':
        while cloud_sync.process_one(path, send):
            pass
    elif action == 'audit':
        result = audit()
        with server.database(path) as db:
            expected = {cloud_sync.batch_id(r[0]):tuple(r[1:]) for r in db.execute(
                'SELECT batch,revision,digest,count FROM cloud_outbox')}
            actual = {uid:(revision,digest,result['counts'].get(uid,0))
                      for uid,revision,digest in result['receipts']}
            if actual != expected or result['counts'] != {k:v[2] for k,v in expected.items() if v[2]}:
                raise ValueError('本地与云端回执、版本或题数不一致')
            return (f"云端可见 {len(result['counts'])} 批，共 {sum(result['counts'].values())} 道题。\n"
                    f"已核对版本、批次回执、题目数量和 {result['assets']} 张独立配图。")
    with server.database(path) as db:
        return cloud_sync.status(db)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['install','enable','drain','status','audit','sync'])
    action = parser.parse_args().action
    if action == 'sync':
        print(manual_sync(print))
    else:
        print(install() if action == 'install' else local(action))
