"""Find the CLI again after desktop auto-updates invalidate a service's PATH."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

_probe_lock = threading.Lock()
_last_probe = -100.0
_appx_cli = None


def _bin_root():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home()/'AppData/Local')))/'OpenAI/Codex/bin'


def resolve():
    command = shutil.which('codex')
    if command:
        return command
    if sys.platform != 'win32':
        return None
    # Desktop installs in a version-specific directory; an old server keeps its
    # original PATH even when the updater removes that directory.
    candidates = []
    for path in _bin_root().glob('*/codex.exe'):
        try:
            if path.is_file():
                candidates.append((path.stat().st_mtime, str(path)))
        except OSError:
            continue  # An update can remove an old directory during discovery.
    if candidates:
        return max(candidates)[1]
    global _last_probe, _appx_cli
    with _probe_lock:
        if _appx_cli and Path(_appx_cli).is_file():
            return _appx_cli
        if time.monotonic()-_last_probe < 30:
            return None
        _last_probe = time.monotonic()
        try:
            result = subprocess.run(['powershell', '-NoProfile', '-Command',
                '(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1 -ExpandProperty InstallLocation)'],
                capture_output=True, text=True, timeout=8, check=False,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            location = result.stdout.strip()
            candidate = Path(location)/'app/resources/codex.exe'
            if location and candidate.is_file():
                _appx_cli = str(candidate)
                return _appx_cli
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def require():
    command = resolve()
    if not command:
        raise RuntimeError('暂时无法定位 Codex CLI（可能正在更新）；请确认更新完成后重试未成功部分')
    return command


def popen(command, **kwargs):
    try:
        return subprocess.Popen(command, **kwargs)
    except FileNotFoundError:
        # The updater can remove the executable between discovery and launch.
        # No request was sent, so one launch retry does not repeat model work.
        fresh = require()
        if fresh == command[0]:
            raise
        return subprocess.Popen([fresh, *command[1:]], **kwargs)
