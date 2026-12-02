"""Claude Code hook handlers. Wired as `phone hook <event>`; payload arrives as JSON on stdin.
Hooks must never break a session, so every handler swallows its own errors."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from . import config, log, registry


def _git(cwd: str, *args: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=2)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def repo_info(cwd: str) -> tuple[str, str | None, str | None]:
    """(repo, branch, worktree). Worktrees report the main repo's name, plus the worktree dir name."""
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        return Path(cwd).name, None, None
    common = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    main_root = Path(common).parent if common else Path(top)
    repo = main_root.name
    worktree = Path(top).name if Path(top) != main_root else None
    branch = _git(cwd, "symbolic-ref", "--short", "-q", "HEAD") or _git(cwd, "rev-parse", "--short", "HEAD")
    return repo, branch, worktree


def iterm_unique_id() -> str | None:
    """The tmux pane this session runs in (name kept from the macOS original, which used iTerm2)."""
    from .inject import current_id
    return current_id()


def reply_path(session_id: str) -> Path:
    """Claude's final message of its latest turn, for a caller waiting on the line."""
    return config.HOME / "replies" / f"{session_id}.txt"


def last_reply(payload: dict) -> str:
    """The text of Claude's last message: from the Stop payload when it carries it, else the transcript."""
    text = payload.get("last_assistant_message")
    if isinstance(text, str) and text.strip():
        return text.strip()
    path = payload.get("transcript_path")
    if not path or not Path(path).exists():
        return ""
    for line in reversed(Path(path).read_text(encoding="utf-8", errors="replace").splitlines()):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") != "assistant":
            continue
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, list):
            parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        else:
            parts = [content] if isinstance(content, str) else []
        text = "\n".join(x for x in parts if x).strip()
        if text:
            return text
    return ""


def save_reply(session_id: str, payload: dict) -> None:
    out = reply_path(session_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(last_reply(payload), encoding="utf-8")
    tmp.replace(out)  # the daemon watches the mtime: write it whole


def run(event: str) -> int:
    lg = log.get("hook")
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        sid = payload.get("session_id") or os.environ.get("CLAUDE_CODE_SESSION_ID")
        if not sid:
            return 0
        if payload.get("agent_id"):
            return 0  # subagent events share the parent's session; nothing to register
        if event == "session-start":
            cwd = payload.get("cwd") or os.getcwd()
            iterm = iterm_unique_id()
            if not iterm:
                return 0  # not in tmux: nothing we could type into
            repo, branch, worktree = repo_info(cwd)
            s = registry.register(sid, repo, branch, worktree, cwd, iterm)
            registry.ringtone(repo)  # assign on first sight so repos get distinct rings
            lg.info("session start ext=%s %s sid=%s source=%s", s.ext, s.label, sid, payload.get("source"))
        elif event == "session-end":
            if payload.get("reason") == "clear":
                return 0  # the tab's next SessionStart takes over this extension
            registry.unregister(sid)
            lg.info("session end sid=%s reason=%s", sid, payload.get("reason"))
        elif event == "prompt":
            registry.set_status(sid, "working")
        elif event == "stop":
            registry.set_status(sid, "idle")
            save_reply(sid, payload)
    except Exception as e:  # never block Claude Code
        lg.warning("hook %s failed: %r", event, e)
    return 0
