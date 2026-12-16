"""QuizStorage ECS. Public server key must come from the trusted Workbench session."""
import argparse
import base64
import hashlib
import ipaddress
import os
from pathlib import Path
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parent.parent
KEY = Path.home() / '.ssh' / 'quizstorage_deploy_ed25519'
KNOWN = KEY.with_name('quizstorage_known_hosts')
PACKAGE = ROOT / 'work' / 'cloud-ubuntu312.zip'
EXPECTED_SHA256 = '0874ac65bb89c30ea6f61101db269861cb23859ca7487767282e65eb1918f972'
INCOMING = '/opt/quizstorage/releases/incoming'
USER = 'quizdeploy'
PROBE = """set -eu
test "$(id -un)" = quizdeploy
cd /opt/quizstorage
test -w releases/incoming
test "$(uname -m)" = x86_64
venv/bin/python -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'
echo "账号 $(id -un)  |  架构 $(uname -m)"
venv/bin/python --version
venv/bin/python -m pip --version
echo "磁盘用量"
df -h .
echo "内存用量"
free -h
echo "接收目录已就绪"
"""


def host_record(ip, public_key):
    try:
        address = str(ipaddress.IPv4Address(ip))
    except ipaddress.AddressValueError:
        raise ValueError('请输入有效的服务器 IPv4 地址') from None
    parts = public_key.strip().split()
    if len(parts) != 2 or parts[0] != 'ssh-ed25519':
        raise ValueError('请核对 Workbench 输出的主机公钥，只接受 ssh-ed25519 和公钥内容')
    try:
        raw = base64.b64decode(parts[1], validate=True)
    except ValueError:
        raise ValueError('公钥格式错误，请复制完整的 ssh-ed25519 一行') from None
    if len(raw) != 51 or not raw.startswith(b'\0\0\0\x0bssh-ed25519\0\0\0\x20'):
        raise ValueError('服务器公钥格式错误')
    return f'{address} ssh-ed25519 {parts[1]}\n'


def register(ip, public_key):
    record = host_record(ip, public_key)
    if not KEY.is_file():
        raise ValueError('未找到本机题库专用密钥')
    pub = KEY.with_suffix('.pub')
    if pub.is_file() and pub.read_text('ascii').split()[:2] == public_key.split():
        raise ValueError('这是本机公钥，请使用服务器返回的公钥')
    if KNOWN.exists():
        if KNOWN.read_text('ascii') != record:
            raise ValueError('地址或主机公钥与记录不一致，未更改连接')
        return
    with KNOWN.open('x', encoding='ascii', newline='\n') as f:
        f.write(record)


def address():
    if not KEY.is_file() or not KNOWN.is_file():
        raise ValueError('需先完成 Workbench 授权和服务器公钥核对')
    line = KNOWN.read_text('ascii')
    ip, _, key = line.partition(' ')
    if host_record(ip, key) != line:
        raise ValueError('本机主机公钥记录异常')
    return ip


def run(tool, args, timeout, script=None):
    options = ['-F', 'none', '-i', str(KEY), '-o', 'IdentitiesOnly=yes',
               '-o', 'IdentityAgent=none', '-o', 'BatchMode=yes',
               '-o', 'ConnectTimeout=10', '-o', 'StrictHostKeyChecking=yes',
               '-o', 'HostKeyAlgorithms=ssh-ed25519', '-o', 'UpdateHostKeys=no',
               '-o', 'GlobalKnownHostsFile=none', '-o', 'ForwardAgent=no',
               '-o', f'UserKnownHostsFile="{KNOWN.as_posix()}"']
    exe = (str(Path(os.environ['SystemRoot']) / 'System32' / 'OpenSSH' / (tool + '.exe'))
           if os.name == 'nt' else tool)
    try:
        proc = subprocess.run([exe, *options, *args], input=script if isinstance(script,bytes) else (script or '').encode('utf8'),
                              capture_output=True,
                              timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        raise RuntimeError('连接或传输超时，未执行后续操作') from None
    if proc.returncode:
        msg = proc.stderr.decode('utf8', 'replace').strip()[-800:]
        raise RuntimeError(msg or f'{tool} 执行失败，请检查服务器目录权限、架构和 Python 版本')
    return proc.stdout.decode('utf8', 'replace').strip()


def check():
    return run('ssh', ['-T', USER + '@' + address(), 'sh -s'], 30, PROBE)


def stage():
    if not PACKAGE.is_file():
        raise ValueError('找不到 Ubuntu 依赖包')
    with PACKAGE.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    if digest != EXPECTED_SHA256:
        raise ValueError('本地依赖包校验失败，已取消上传')
    check()
    dest = USER + '@' + address()
    part = f'{INCOMING}/{uuid.uuid4().hex}.part'
    target = f'{INCOMING}/deps-{digest}.zip'
    run('scp', ['-B', str(PACKAGE), dest + ':' + part], 1200)
    verify = (f"set -eu; trap 'rm -f -- {part}' EXIT; echo '{digest}  {part}' | sha256sum -c -; "
              f"mv -T -- {part} {target}; echo '{target}'")
    return run('ssh', ['-T', dest, 'sh -s'], 60, verify + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['register', 'check', 'stage'])
    parser.add_argument('--ip')
    opts = parser.parse_args()
    try:
        if opts.action == 'register':
            if not opts.ip:
                parser.error('register requires --ip')
            register(opts.ip, input('Workbench 主机公钥 > '))
            print('已记录服务器公钥')
        else:
            print(check() if opts.action == 'check' else stage())
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
