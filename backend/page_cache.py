"""Content-addressed, validated page results. Never trust an unkeyed old output."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

CACHE_VERSION = 1


def enabled():
    return os.environ.get("QUIZ_CODEX_PAGE_CACHE", "1").lower() not in ("0", "false", "off")


def fingerprint(image: Path, prompt: str, schema: Path) -> str:
    digest = hashlib.sha256()
    executable = shutil.which("codex") or "codex-unavailable"
    try:
        stat = Path(executable).stat()
        executable += f":{stat.st_size}:{stat.st_mtime_ns}"
    except OSError:
        pass
    for value in (str(CACHE_VERSION).encode(), executable.encode(), b"reasoning=high", image.read_bytes(),
                  prompt.encode("utf-8"), schema.read_bytes()):
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)
    return digest.hexdigest()


def load(path: Path, key: str):
    if not enabled():
        return None
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        payload = envelope["payload"]
        checksum = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if envelope["key"] == key and envelope["checksum"] == checksum:
            return payload
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def save(path: Path, key: str, payload):
    if not enabled():
        return
    checksum = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"key": key, "checksum": checksum, "payload": payload}, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)
