"""Secrets live in ~/.claude-phone/secrets.json (mode 600). Env vars CLAUDE_PHONE_<NAME> override them.
(The macOS original used the login keychain; the module keeps its name so callers don't change.)"""

from __future__ import annotations

import json
import os
import secrets as _secrets

from . import config


def _file():
    return config.HOME / "secrets.json"


def _load() -> dict:
    try:
        return json.loads(_file().read_text())
    except (OSError, ValueError):
        return {}


def get(name: str) -> str | None:
    env = os.environ.get(f"CLAUDE_PHONE_{name.upper().replace('-', '_')}")
    if env:
        return env
    return _load().get(name) or None


def put(name: str, value: str) -> None:
    data = _load()
    data[name] = value
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(data, out, indent=1)
    os.replace(tmp, f)
    os.chmod(f, 0o600)


def get_or_create(name: str, nbytes: int = 12) -> str:
    v = get(name)
    if not v:
        v = _secrets.token_hex(nbytes)
        put(name, v)
    return v


def elevenlabs_key() -> str | None:
    return os.environ.get("ELEVENLABS_API_KEY") or get("elevenlabs")
