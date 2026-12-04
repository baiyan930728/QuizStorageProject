"""Double-click launcher helper for the local Windows quiz service."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB = DATA / "quiz.sqlite3"
CONTROL = DATA / "server-control.json"
LOG = DATA / "server.log"
PORT = 8080
BASE = f"http://127.0.0.1:{PORT}"


def find_codex_cli() -> str | None:
    command = shutil.which("codex")
    if command:
        return command
    if sys.platform != "win32":
        return None
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1 -ExpandProperty InstallLocation)"],
            capture_output=True, text=True, timeout=8, check=False)
        location = result.stdout.strip()
        candidate = Path(location) / "app" / "resources" / "codex.exe"
        return str(candidate) if location and candidate.is_file() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def healthy() -> bool:
    try:
        with urlopen(BASE + "/health", timeout=0.5) as response:
            return response.status == 200 and json.load(response).get("ok") is True
    except (URLError, TimeoutError, OSError, ValueError):
        return False


def admin_exists() -> bool:
    if not DB.exists():
        return False
    try:
        with closing(sqlite3.connect(DB)) as db:
            return db.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return False


def start() -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    if healthy():
        if CONTROL.exists():
            print(f"服务已经在运行：{BASE}/")
            return 0
        print("端口 8080 已有手动启动的服务。请在旧黑窗口按 Ctrl+C，或关闭旧窗口，再双击启动脚本。")
        return 1
    if not admin_exists():
        print("首次启动，请先设置管理员密码（至少 12 位）。")
        result = subprocess.run([sys.executable, str(ROOT / "backend" / "server.py"), "init-admin", "--db", str(DB), "--user", "admin"], cwd=ROOT)
        if result.returncode:
            return result.returncode
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", PORT)) == 0:
            print(f"端口 {PORT} 已被其他程序占用；请先关闭该程序。")
            return 1
    token = secrets.token_urlsafe(32)
    command = [sys.executable, str(ROOT / "backend" / "server.py"), "serve", "--db", str(DB),
               "--host", "127.0.0.1", "--port", str(PORT), "--control-token", token, "--codex-assist"]
    environment = os.environ.copy()
    codex_cli = find_codex_cli()
    if codex_cli:
        environment["PATH"] = str(Path(codex_cli).parent) + os.pathsep + environment.get("PATH", "")
    else:
        print("启动时未找到 Codex CLI，上传识别将不可用。")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with LOG.open("ab") as log:
        process = subprocess.Popen(command, cwd=ROOT, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, creationflags=flags)
    for _ in range(30):
        if healthy():
            CONTROL.write_text(json.dumps({"pid": process.pid, "port": PORT, "token": token}), encoding="utf-8")
            print(f"启动成功：{BASE}/")
            print(f"日志：{LOG}")
            return 0
        if process.poll() is not None:
            break
        time.sleep(0.2)
    print(f"服务未能启动，请查看日志：{LOG}")
    return 1


def stop() -> int:
    if not CONTROL.exists():
        print("没有由启动脚本记录的服务。" + ("请在原来的服务窗口按 Ctrl+C 关闭。" if healthy() else ""))
        return 0
    try:
        data = json.loads(CONTROL.read_text(encoding="utf-8"))
        if data.get("port") != PORT or not isinstance(data.get("token"), str):
            raise ValueError("控制文件无效")
        req = Request(BASE + "/api/internal/shutdown", data=b"", method="POST",
                      headers={"X-Control-Token": data["token"]})
        with urlopen(req, timeout=3) as response:
            if response.status != 200:
                raise ValueError("关闭请求未被接受")
        for _ in range(30):
            if not healthy():
                CONTROL.unlink(missing_ok=True)
                print("服务已关闭。")
                return 0
            time.sleep(0.2)
        print("已发送关闭请求，但服务仍在退出；请稍后检查。")
        return 1
    except (URLError, OSError, ValueError) as error:
        if not healthy():
            CONTROL.unlink(missing_ok=True)
            print("服务已停止，已清理过期记录。")
            return 0
        print("关闭失败：", error)
        return 1


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("start", "stop"):
        raise SystemExit("用法：python backend/control.py start|stop")
    raise SystemExit(start() if sys.argv[1] == "start" else stop())
