"""Sent over SSH on demand. Only control the private teacher unit on the ECS host."""
import errno
from http.client import HTTPConnection, HTTPException
import json
import socket
import subprocess
import sys
import time

UNIT = 'quiz-teacher.service'
CTL = '/usr/bin/systemctl'


def state():
    result = subprocess.run([CTL, 'show', '-p', 'LoadState', '-p', 'ActiveState', UNIT],
                            capture_output=True, text=True, timeout=5)
    props = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if result.returncode or props.get('LoadState') != 'loaded' or not props.get('ActiveState'):
        raise RuntimeError('无法读取教师服务状态，请检查服务器是否已安装并加载 ' + UNIT)
    return props['ActiveState']


def healthy():
    connection = HTTPConnection('127.0.0.1', 8082, timeout=2)
    try:
        connection.request('GET', '/health')
        response = connection.getresponse()
        data = json.loads(response.read(4096))
        return (response.status == 200 and isinstance(data, dict) and data.get('ok') is True
                and data.get('mode') == 'cloud' and data.get('codexAvailable') is False)
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


def port_closed():
    with socket.socket() as sock:
        sock.settimeout(2)
        return sock.connect_ex(('127.0.0.1', 8081)) == errno.ECONNREFUSED


def control(action):
    if action not in ('start', 'stop', 'status'):
        raise ValueError('未知的云端操作')
    initial = state()
    wanted = {'start': 'active', 'stop': 'inactive'}.get(action, initial)
    changed = initial != wanted
    if changed:
        result = subprocess.run(['/usr/bin/sudo', '-n', CTL, action, UNIT],
                                capture_output=True, text=True, timeout=95)
        if result.returncode:
            raise RuntimeError('教师服务操作失败，请检查启停授权或服务日志。\n' + result.stderr.strip()[-300:])
    deadline = time.monotonic() + (12 if action != 'status' else 0)
    while True:
        current = state()
        if current == wanted == 'active' and healthy():
            return '教师端已启动，内部访问检查通过。' if changed else '教师端正在运行，内部访问检查通过。'
        if current == wanted == 'inactive' and port_closed():
            return '教师端已关闭，应用端口已释放。' if changed else '教师端当前已关闭。'
        if time.monotonic() >= deadline or current == 'failed':
            if current == wanted == 'active':
                raise RuntimeError('服务进程已运行，但内部访问检查失败，请检查教师端和 Nginx。')
            if current == wanted == 'inactive':
                raise RuntimeError('服务已停止，但未能确认应用端口 8081 已释放。')
            raise RuntimeError(f'教师端状态为 {current}，请稍后重新查看运行状态。')
        time.sleep(0.5)


if __name__ == '__main__':
    try:
        print(control(sys.argv[1]))
    except subprocess.TimeoutExpired:
        sys.exit('服务器操作超时，请重新查看运行状态。')
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(str(exc))
