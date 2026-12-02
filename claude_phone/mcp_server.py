"""stdio MCP server exposing call_<owner>, notify_<owner> and transfer_call. One instance per Claude Code session; Claude Code passes
CLAUDE_CODE_SESSION_ID and TMUX/TMUX_PANE in the env, which identify the calling session."""

from __future__ import annotations

import os

import aiohttp
from mcp.server.mcpserver import MCPServer

from . import config, tts
from .hooks import iterm_unique_id

mcp = MCPServer("claude-phone")


def _body(**kw) -> dict:
    return {
        **kw,
        "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID"),
        "iterm_id": iterm_unique_id(),
        "cwd": os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd(),
    }


async def _post(path: str, body: dict) -> dict:
    s = config.load()
    async with aiohttp.ClientSession() as http:
        # Ring 25 s + answer 60 s + transcription stays under Claude Code's 120 s auto-background.
        async with http.post(f"{s.daemon_url}{path}", json=body, timeout=aiohttp.ClientTimeout(total=115)) as r:
            return await r.json()


async def call_owner(question: str, context: str | None = None, screen: str | None = None,
                     from_agent: str | None = None) -> str:
    """Ring {owner}'s desk phone, ask one question out loud, and return the spoken answer as text.

    Use only when you are blocked on a decision that is genuinely {owner}'s to make. For news that
    needs no reply, use notify_{slug} instead.

    Keep it short; {owner} is listening, not reading. The question should be one sentence of about 20
    words or fewer, phrased so it can be answered out loud ("yes or no", "A or B"). Never read out
    code, paths, URLs, PR numbers or step-by-step instructions; put detail on screen and say "details
    are on your screen". If nobody answers, a voicemail is left and the answer arrives later as a
    new message in this session, so carry on with other work.

    Args:
        question: The single question, written to be spoken aloud. One sentence, about 20 words or fewer.
        context: Optional background, only if the question makes no sense without it. About 10 words.
        screen: The question summarised for the desk phone's small screen, about 8 words.
        from_agent: If you are a subagent, a short name for yourself (e.g. "reviewer").
    """
    try:
        res = await _post("/call", _body(question=question, context=context, screen=screen, from_agent=from_agent))
    except Exception as e:
        return f"The phone system is unavailable ({e.__class__.__name__}). Carry on with your best assumption."
    if res.get("status") == "answered":
        return f'{S.owner} answered by phone: "{res["answer"]}"'
    if res.get("status") == "voicemail":
        return f"{res['message']} (Reason: {res['reason']}.)"
    return res.get("message", "The call failed.")


async def notify_owner(message: str, screen: str | None = None, from_agent: str | None = None) -> str:
    """Ring {owner}'s desk phone and read a short announcement, then hang up. No reply is expected.

    Use for news {owner} would want to hear now without being asked anything: a long job finished,
    something is ready, or something broke. If nobody answers, nothing is left behind, so put
    anything that must not be missed on screen as well.

    Also use it to answer {owner} out loud: a message typed into this session that starts with
    "{marker}" was said by {owner} on the phone, who has hung up and is waiting to hear back. Answer it
    with notify_{slug} as well as on screen: the spoken reply once you have it (for a task, when it is done
    or if you get stuck), in the same short spoken style. If you need a decision first, use call_{slug}.

    A message that starts with "{live}" was said by {owner} on the phone and {owner} is still on the line:
    your final message of this turn is read aloud to them as soon as the turn ends, and they can answer
    straight back. Do not call notify_{slug} or call_{slug} for it. Keep that final message short and
    spoken: one to three sentences, no markdown, lists, code, paths or URLs. Be quick: for a long task,
    say what you will do and that you'll ring back, then do it and use notify_{slug} when done.

    Args:
        message: What {owner} needs to know, written to be spoken. One or two short sentences, about 25
            words or fewer. Never read out code, paths, URLs or PR numbers.
        screen: The message summarised for the desk phone's small screen, about 8 words.
        from_agent: If you are a subagent, a short name for yourself (e.g. "reviewer").
    """
    try:
        res = await _post("/notify", _body(message=message, screen=screen, from_agent=from_agent))
    except Exception as e:
        return f"The phone system is unavailable ({e.__class__.__name__}). The notification was not delivered."
    if res.get("status") == "delivered":
        return f"{S.owner} heard the notification." + (f" ({res['note']}.)" if res.get("note") else "")
    if res.get("status") == "on_screen":
        return (f"{S.owner} isn't taking calls right now ({res['reason']}), so the announcement was shown on the "
                "desk phone's screen without ringing.")
    if res.get("status") == "not_delivered":
        return (f"{S.owner} didn't pick up, so the notification was not delivered (reason: {res['reason']}). "
                "No voicemail was left.")
    return res.get("message", "The notification failed.")


async def transfer_call(to: str, reason: str, handover: str | None = None, from_agent: str | None = None) -> str:
    """Put {owner} through by phone to another live Claude Code session.

    Use when {owner} has asked you something that belongs to a different repo or session (for example a
    backend question asked in a frontend session). The phone rings, {owner} hears your reason and is
    connected to the other session; whatever {owner} says is typed into that session with your handover note.

    Args:
        to: The session to reach, as a repo/branch name ("site-be-v2", "the backend") or its extension
            ("303"). If it doesn't match exactly one session, the live sessions are returned so you can retry.
        reason: One short spoken sentence, e.g. "That's a backend question."
        handover: Optional note for the receiving session (not spoken), e.g. what {owner} originally asked.
        from_agent: If you are a subagent, a short name for yourself.
    """
    try:
        res = await _post("/transfer", _body(to=to, reason=reason, handover=handover, from_agent=from_agent))
    except Exception as e:
        return f"The phone system is unavailable ({e.__class__.__name__}). No transfer was made."
    st = res.get("status")
    if st == "transferred":
        return f'{S.owner} was put through to {res["to"]} (ext {res["ext"]}) and told it: "{res["owner_said"]}"'
    if st == "no_match":
        return res["message"] + " Live sessions: " + "; ".join(res["sessions"])
    if st == "connected_no_message":
        return res["message"]
    return f"The transfer didn't connect (reason: {res.get('reason')}). Tell {S.owner} on screen which session to use."


# --- SMB shares (folders on other machines; `phone smb add` saves them, with their passwords) ---------------

async def _smb(fn, *args, **kw) -> str:
    import asyncio
    import json
    try:
        res = await asyncio.to_thread(fn, *args, **kw)
    except Exception as e:
        return f"SMB error: {e.__class__.__name__}: {e}"
    return res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, indent=1)


async def smb_shares() -> str:
    """List the SMB (Windows/Samba) shares you can work on, by name, with their addresses.

    Shares are added by the owner in a terminal with `phone smb add NAME //server/share/folder -u USER`;
    you never see or need their passwords. If the one you need isn't listed, ask for that command to be run.
    """
    from . import smb
    return await _smb(lambda: {n: s.address + (f" (user {s.username})" if s.username else "")
                               for n, s in smb.shares().items()} or "No shares yet: phone smb add NAME //server/share -u USER")


async def smb_list(share: str, path: str = "") -> str:
    """List a folder of an SMB share: names, folders first, sizes and modification times.

    Args:
        share: The share's name (see smb_shares).
        path: Folder inside the share, '/'-separated; empty for its top.
    """
    from . import smb
    return await _smb(smb.listdir, share, path)


async def smb_read(share: str, path: str) -> str:
    """Read one text file straight from an SMB share (up to 200 kB). For real work on a folder, smb_pull it.

    Args:
        share: The share's name.
        path: File inside the share, '/'-separated.
    """
    from . import smb
    return await _smb(smb.read, share, path)


async def smb_write(share: str, path: str, content: str) -> str:
    """Write one text file straight to an SMB share (created or replaced, UTF-8). Prefer smb_pull + smb_push
    for anything beyond a single small file.

    Args:
        share: The share's name.
        path: File inside the share, '/'-separated; missing folders are created.
        content: The whole new content of the file.
    """
    from . import smb
    return await _smb(smb.write, share, path, content)


async def smb_pull(share: str, path: str = "") -> str:
    """Copy a folder of an SMB share to a local working copy and return its local path.

    Then work there with your usual tools (Read, Edit, Bash, git...), and send the changes back with smb_push.
    Pulling again refreshes the copy (local edits to files that changed remotely are overwritten, so push first).
    node_modules, .venv and caches are skipped.

    Args:
        share: The share's name.
        path: Folder inside the share to pull; empty for the whole share folder.
    """
    from . import smb
    return await _smb(smb.pull, share, path)


async def smb_push(share: str, path: str = "", force: bool = False, delete: bool = False) -> str:
    """Send back to the SMB share the files changed or added in the local copy since smb_pull.

    A file that also changed on the share since the pull is reported in "conflicts" and left alone: tell the
    owner, or smb_read it and merge, then push with force=true only if the owner agrees.
    Files deleted locally are only listed unless delete=true.

    Args:
        share: The share's name.
        path: Folder to push (as pulled); empty for everything pulled from that share.
        force: Overwrite conflicting files on the share.
        delete: Also delete on the share the files deleted in the local copy.
    """
    from . import smb
    return await _smb(smb.push, share, path, force=force, delete=delete)


# Tool names and descriptions carry the owner's name: call_sam, notify_sam for owner_name = "Sam".
S = config.load()
# What Claude writes is spoken by a voice in this language, so it must write in it too.
SPEAK_IN = {
    "fr": "\n\nLanguage: {owner} speaks French and the phone's voice is French. Write every spoken or on-screen "
          "field (question, context, message, reason, screen) in natural spoken French, addressing {owner} as "
          "\"tu\"; say \"les détails sont sur ton écran\" instead of \"details are on your screen\".",
}


def describe(fn) -> str:
    doc = fn.__doc__ + SPEAK_IN.get(S.language, "")
    words = tts.WORDS.tables.get(S.language) or tts.WORDS.tables["en"]
    return doc.format(owner=S.owner_name, slug=S.owner_slug, marker=words["by_phone"], live=words["live"])


for fn, name in ((call_owner, f"call_{S.owner_slug}"), (notify_owner, f"notify_{S.owner_slug}"),
                 (transfer_call, "transfer_call")):
    mcp.add_tool(fn, name=name, description=describe(fn))
for fn in (smb_shares, smb_list, smb_read, smb_write, smb_pull, smb_push):
    mcp.add_tool(fn, name=fn.__name__, description=fn.__doc__)


def run() -> None:
    mcp.run()
