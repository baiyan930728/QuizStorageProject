"""Run the cloud teacher integration tests on loopback in an ephemeral ECS directory."""
import base64
import hashlib
import io
import sys
from zipfile import ZipFile, ZIP_DEFLATED

if __package__:
    from . import connection
else:
    import connection

# Only the specified source files and test fixture. Never include a real database,
# a prototype dataset, SSH settings, work/, or runtime directories.
BACKEND = """
cloud_server.py cloud_schema.sql cloud_teacher_head.html cloud_receive.py
server.py question_queries.py basket.py paper_structure.py upload_visibility.py
worksheet.py worksheet_word.py mathml_to_omml.py answer_pdf.py answer_pdf_layout.py
answer_pdf_template.json ai_assist.py codex_assist.py codex_cli.py inline_handwriting.py
ingest.py pairing.py math_structure.py model_queue.py number_bars.py pdf_naming.py
simple_groups.py tag_catalog.py tag_reference.py task_pool.py taxonomy.py
taxonomy_migration.py teaching.py travel_structure.py watermarks.py
""".split()
WEB = """
登录.html 题库管理.html bank-layout.js bank-layout.css basket.js basket.css
question-card.js question-card.css question-typography.js
""".split()


def package(*, tests=True):
    buf = io.BytesIO()
    with ZipFile(buf, 'w', compression=ZIP_DEFLATED) as archive:
        for folder, files in [('backend', BACKEND + (['test_cloud_server.py'] if tests else [])), ('prototype', WEB)]:
            for name in files:
                path = connection.ROOT / folder / name
                if path.is_symlink() or path.resolve().parent != connection.ROOT / folder:
                    raise ValueError('源文件路径异常')
                archive.writestr(folder + '/' + name, path.read_bytes())
    return buf.getvalue()


def verify():
    connection.check()
    data = package()
    script = f"""set -eu
umask 077
cd /opt/quizstorage
test "$(id -un)" = quizdeploy
venv/bin/python -IB - <<'QUIZ_VERIFY'
import base64, hashlib, io, os, pathlib, shutil, subprocess, sys, tempfile, zipfile
payload = base64.b64decode('{base64.b64encode(data).decode("ascii")}', validate=True)
if hashlib.sha256(payload).hexdigest() != '{hashlib.sha256(data).hexdigest()}':
    raise SystemExit('测试包校验失败')
with tempfile.TemporaryDirectory(prefix='verify-', dir='releases/incoming') as tmp:
    folder = pathlib.Path(tmp).resolve()
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        z.extractall(folder)
    env = dict(os.environ, TMPDIR=str(folder), PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable,'-B','-m','unittest','-v',
        'test_cloud_server.CloudTest.test_closed_routes_and_no_runner',
        'test_cloud_server.CloudTest.test_query_and_media_visibility',
        'test_cloud_server.CloudTest.test_basket_and_sessions'],
        cwd=folder/'backend', env=env, timeout=60, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode:
        raise SystemExit(result.stdout.decode(errors='replace')[-750:])
if folder.exists():
    raise SystemExit('临时目录未清理')
print(result.stdout.decode().strip())
print('云端教师端临时验证完成，测试目录已清理')
print('浏览器排版组件：' + ('已找到' if any(shutil.which(x) for x in ('msedge','chrome','chromium')) else '未找到，PDF 预览和复杂图形导出待验证'))
QUIZ_VERIFY
"""
    return connection.run('ssh', ['-T', connection.USER+'@'+connection.address(), 'sh -s'], 120, script)


if __name__ == '__main__':
    try:
        print(verify())
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(str(error))
