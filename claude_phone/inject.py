"""Type text into a Claude Code session running in a tmux pane (works detached, from any SSH client).
Only ever types into sessions from the registry; every attempt is logged.

A session's id is "<tmux server pid><pane id>", e.g. "4242%3": pane ids are only unique within one
tmux server, and the server pid keeps a restarted server from matching stale registry rows."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time

from . import log, registry

_ID = re.compile(r"^(\d+)(%\d+)$")
# What tmux reports as a pane's foreground command while Claude Code runs in it (native install, npm install).
CLAUDE_COMMANDS = {"claude", "node"}


def _tmux(*args: str, timeout: float = 10) -> str:
    exe = shutil.which("tmux")
    if not exe:
        raise RuntimeError("tmux is not installed")
    r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        err = r.stderr.strip()
        # No server running: nothing to list, nothing to find.
        if "no server running" in err or "error connecting" in err or "No such file" in err:
            raise LookupError(err)
        raise RuntimeError(err)
    return r.stdout


def current_id() -> str | None:
    """The id of the pane this process runs in, from tmux's own environment ($TMUX='socket,pid,idx')."""
    pane = os.environ.get("TMUX_PANE")
    tmux = os.environ.get("TMUX")
    if not pane or not tmux:
        return None
    parts = tmux.split(",")
    pid = parts[1] if len(parts) > 1 else ""
    return f"{pid}{pane}" if pid.isdigit() else None


def _pane(session_id: str) -> str | None:
    m = _ID.match(session_id or "")
    return m.group(2) if m else None


def live_iterm_ids() -> set[str]:
    """Ids of every live tmux pane (name kept from the macOS original: the daemon's sweeper calls it)."""
    try:
        out = _tmux("list-panes", "-a", "-F", "#{pid}#{pane_id}")
    except LookupError:
        return set()
    return {x.strip() for x in out.splitlines() if x.strip()}


def read_screen(term_id: str) -> str:
    pane = _pane(term_id)
    if not pane or term_id not in live_iterm_ids():
        raise LookupError("pane not found")
    return _tmux("capture-pane", "-p", "-J", "-t", pane)


def claude_running(term_id: str) -> bool:
    """Is Claude Code the pane's foreground program? After it exits, the pane is a plain shell, which would run
    whatever the phone typed."""
    pane = _pane(term_id)
    return bool(pane) and _tmux("display-message", "-p", "-t", pane, "#{pane_current_command}").strip() in CLAUDE_COMMANDS


def _send(term_id: str, text: str) -> str:
    pane = _pane(term_id)
    if not pane or term_id not in live_iterm_ids():
        return "notfound"
    if not claude_running(term_id):
        return "notrunning"
    # Text then a separate Enter: Claude Code's input treats a pasted trailing newline as part of the text.
    _tmux("send-keys", "-t", pane, "-l", "--", text)
    time.sleep(0.3)
    _tmux("send-keys", "-t", pane, "Enter")
    return "sent"


def type_into(session: registry.Session, text: str, source: str) -> str:
    """Returns 'sent', 'notfound', 'notrunning' (the pane is back at a shell) or 'error:<msg>'."""
    lg = log.get("inject")
    # A single line: newlines inside would submit early.
    text = " ".join(text.split())
    if not session.iterm_id:
        result = "error:no tmux pane id"
    else:
        try:
            result = _send(session.iterm_id, text)
        except Exception as e:
            result = f"error:{e}"
    registry.log_injection(session, source, text, result)
    lg.info("inject ext=%s %s source=%s result=%s text=%r", session.ext, session.label, source, result, text)
    return result
