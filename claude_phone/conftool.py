"""Read and change ~/.claude-phone/config.toml from the command line, keeping its comments and layout.

Only top-level keys are written (the ones Settings has); tables such as [corrections] or [repo_voices]
stay hand-edited (`phone config edit`).
"""

from __future__ import annotations

import json
import re
from dataclasses import fields

from . import config

# What a change needs before it takes effect.
ASTERISK_KEYS = {"codecs", "desk_ext", "softphone_ext", "lan_ip", "lan_cidr", "ari_port", "language", "owner_name"}
WHISPER_KEYS = {"whisper_model", "whisper_threads", "whisper_language", "whisper_beam", "whisper_port"}
POCKET_KEYS = {"tts_provider", "operator_provider", "whisper_provider", "repo_voices", "pocket_language",
               "pocket_voice", "pocket_port", "pocket_quantize"}
HIDDEN ={"elevenlabs_key"}  # never printed


def types() -> dict[str, type]:
    s = config.Settings()
    return {f.name: type(getattr(s, f.name)) for f in fields(config.Settings)}


def parse(key: str, raw: str):
    t = types().get(key)
    if t is None:
        close = [k for k in types() if key.replace("-", "_") in k]
        raise SystemExit(f"unknown setting {key!r}" + (f"; did you mean {', '.join(close[:5])}?" if close else
                                                         " (phone config show lists them)"))
    if t is bool:
        v = raw.strip().lower()
        if v not in ("true", "false", "yes", "no", "on", "off", "1", "0", "oui", "non"):
            raise SystemExit(f"{key} is true or false")
        return v in ("true", "yes", "on", "1", "oui")
    if t is int:
        return int(raw)
    if t is float:
        return float(raw.replace(",", "."))
    if t is list:
        return [w.strip() for w in raw.split(",") if w.strip()]
    if t is dict:
        raise SystemExit(f"{key} is a table: phone config edit")
    return raw


def toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(v, ensure_ascii=False)


def _split(text: str) -> tuple[list[str], list[str]]:
    """(top-level lines, the rest from the first [table] on)."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"\s*\[", line):
            return lines[:i], lines[i:]
    return lines, []


def set_key(key: str, value) -> None:
    f = config.CONFIG_FILE
    text = f.read_text(encoding="utf-8") if f.exists() else ""
    top, rest = _split(text)
    line = f"{key} = {toml_value(value)}"
    for i, old in enumerate(top):
        if re.match(rf"\s*{re.escape(key)}\s*=", old):
            m = re.search(r"\s(#.*)$", old)  # keep a trailing comment
            top[i] = line + (f"  {m.group(1)}" if m and '"' not in m.group(1) else "")
            break
    else:
        while top and not top[-1].strip():
            top.pop()
        top.append(line)
        if rest:
            top.append("")
    _write("\n".join(top + rest) + "\n")


def unset_key(key: str) -> bool:
    f = config.CONFIG_FILE
    if not f.exists():
        return False
    top, rest = _split(f.read_text(encoding="utf-8"))
    kept = [x for x in top if not re.match(rf"\s*{re.escape(key)}\s*=", x)]
    if len(kept) == len(top):
        return False
    _write("\n".join(kept + rest) + "\n")
    return True


def _write(text: str) -> None:
    import tomllib
    tomllib.loads(text)  # never leave a broken file behind
    f = config.CONFIG_FILE
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(f)


def explicit() -> set[str]:
    import tomllib
    f = config.CONFIG_FILE
    return set(tomllib.loads(f.read_text(encoding="utf-8"))) if f.exists() else set()


def shown(key: str, value) -> str:
    if key in HIDDEN and value:
        return "(set)"
    return toml_value(value) if not isinstance(value, (dict, list)) or value else toml_value(value)
