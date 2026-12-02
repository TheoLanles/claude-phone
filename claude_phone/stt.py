"""Speech to text via a resident whisper-server (model stays loaded: ~0.3 s per clip vs 5 s cold)."""

from __future__ import annotations

import array
import io
import re
import wave
from pathlib import Path

import aiohttp

from . import config, log, registry

# Phrases whisper produces from near-silence.
_NOISE = re.compile(r"^\s*(\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|thank you\.?|thanks for watching!?|you|\.+"
                    r"|sous-titr\w* .*|merci d'avoir regardé.*|merci\.?)?\s*$", re.I)
# Subtitle credits whisper hallucinates from training data, dropped wherever they appear.
_CREDITS = re.compile(r"\*?\s*sous-titr\w*[^.*]*(amara\.org|communauté)[^.*]*\.?\s*\*?", re.I)


# T31P handset speech can peak at RMS ~550; line silence sits well under 100.
def speech_seconds(path: Path, threshold: int = 200) -> float:
    """Rough voiced duration: seconds of 20 ms frames whose RMS exceeds threshold."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            return 1.0  # unknown format: let whisper decide
        rate = w.getframerate()
        a = array.array("h", w.readframes(w.getnframes()))
    step = rate // 50
    voiced = 0
    for i in range(0, len(a) - step, step):
        chunk = a[i:i + step]
        rms = (sum(x * x for x in chunk) / step) ** 0.5
        if rms > threshold:
            voiced += 1
    return voiced / 50


def trimmed(path: Path, threshold: int = 200, pad: float = 0.3) -> tuple[bytes, float, float]:
    """(wav bytes without the silence before and after the speech, their duration, voiced seconds).
    Less audio to encode, and short phrases fit the small audio context below."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            return path.read_bytes(), w.getnframes() / w.getframerate(), 1.0
        rate = w.getframerate()
        a = array.array("h", w.readframes(w.getnframes()))
    step = rate // 50
    voiced = [i for i in range(0, len(a) - step, step)
              if (sum(x * x for x in a[i:i + step]) / step) ** 0.5 > threshold]
    if not voiced:
        return b"", 0.0, 0.0
    lo = max(0, voiced[0] - int(pad * rate))
    hi = min(len(a), voiced[-1] + step + int(pad * rate))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(a[lo:hi].tobytes())
    return out.getvalue(), (hi - lo) / rate, len(voiced) / 50


def audio_ctx(seconds: float) -> int:
    """Encoder context for a clip: whisper encodes a 30 s window (1500) whatever the length. 512 covers 10 s and is
    ~3x faster on CPU with the same text; tighter sizes made it loop (measured on real calls, 2026-12-02)."""
    if seconds <= 10:
        return 512
    if seconds <= 15:
        return 768
    return 0  # whole window


# English words said in French speech. In the prompt they show whisper they're allowed (it otherwise spells them
# the French way); the corrections catch what it still hears as French.
FR_ANGLICISMS = ("On parle de la web app, de la todo list, de la team, du backend et du frontend, d'un bug, "
                 "d'un fix, d'un commit, d'un push, d'un merge, d'une pull request, de la branche main, "
                 "du build, du deploy, de la review, du meeting et du call.")
FR_CORRECTIONS = [
    # "Claude" heard as "coud", "clode", "glaude"... ("cloud" stays: it's a word people say)
    (r"\b(?:coud|cl[oô]+de?|clod|claud|clude|glaude|klod|cload)\b", "Claude"),
    (r"\btout[- ]?dou[xs]?\b", "todo"),
    (r"\bto[- ]do\b", "todo"),
    (r"\b(?:ou[eèé]+be?|w[eèé]+be?)\b", "web"),
    (r"\bweb[- ]?ap+e?s?\b", "web app"),
    (r"\b(la|ma|notre|ta|votre|une|cette) (?:ti+me?|tea?m+e)\b", r"\1 team"),
    (r"\bpoule? r[ei]qu?[eéê]ste?\b", "pull request"),
    (r"\bpou?l+ r[ei]qu?[eéê]ste?\b", "pull request"),
    (r"\b(?:meu?r(?:d)?ge|meurdje)\b", "merge"),
    (r"\bcomm?ite?r?\b", "commit"),
    (r"\bdi?pl[oa]ille?\b", "deploy"),
    (r"\bba(?:c?k[- ]?|c+)(?:end|ende|haine|aine|en)\b", "backend"),
    (r"\bfront[- ]?(?:end|ende|haine|ant)\b", "frontend"),
    (r"\bpou(?:che|sh)\b", "push"),
    (r"\b(un|le|ce|mon|ton|du) commis\b", r"\1 commit"),
    (r"\bbu(?:il|i|l)d\b", "build"),
    (r"\ble (?:deux|de) poids\b", "le deploy"),
    (r"\b(?:fit?ch[eo]u?re?|fiture)\b", "feature"),
    (r"\bbugu?e\b", "bug"),
]


def corrected(text: str) -> str:
    """English words whisper wrote the French way, then the owner's own [corrections] (heard -> meant)."""
    s = config.load()
    if s.language == "fr":
        for pattern, repl in FR_CORRECTIONS:
            text = re.sub(pattern, repl, text, flags=re.I)
    for heard, meant in s.corrections.items():
        text = re.sub(rf"\b{re.escape(heard)}\b", meant, text, flags=re.I)
    return text


def vocabulary(extra: str = "") -> str:
    """Prompt whisper with live repo and branch names (and any extra words expected) so it spells them right.
    The prompt also sets the language whisper leans to: in French it is a French sentence, without the English
    `extra` words (the lights vocabulary), which made whisper hear French as English-ish nonsense."""
    s = config.load()
    words: set[str] = set()
    for sess in registry.all_sessions():
        for part in (sess.repo, sess.branch, sess.worktree):
            if part:
                words.add(part.replace("-", " ").replace("/", " "))
    words.update(s.whisper_words)
    if s.language == "fr":
        intro = f"Salut Claude, c'est {s.owner}. Passe-moi Claude, s'il te plaît. {FR_ANGLICISMS}"
        return intro + (" Sessions : " + ", ".join(sorted(words)) + "." if words else "")
    listed = [*sorted(words), *([extra] if extra else [])]
    return ("Claude Code. " + ", ".join(listed) + ".") if listed else "Claude Code."


async def transcribe(path: Path, extra: str = "") -> str:
    """Returns the transcript, or '' when nothing was said."""
    lg = log.get("stt")
    audio, seconds, voiced = trimmed(path)
    if voiced < 0.1:
        lg.info("no speech in %s (voiced %.2fs)", path.name, voiced)
        return ""
    s = config.load()
    form = aiohttp.FormData()
    form.add_field("file", audio, filename="audio.wav", content_type="audio/wav")
    form.add_field("response_format", "json")
    form.add_field("temperature", "0.0")
    form.add_field("prompt", vocabulary(extra))
    ctx = audio_ctx(seconds) if s.whisper_fast else 0
    if ctx:
        form.add_field("audio_ctx", str(ctx))
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{s.whisper_url}/inference", data=form, timeout=aiohttp.ClientTimeout(total=30)) as r:
            r.raise_for_status()
            text = (await r.json())["text"]
    text = " ".join(_CREDITS.sub(" ", text).split())
    if _NOISE.match(text):
        lg.info("discarded noise transcript %r", text)
        return ""
    fixed = corrected(text)
    if fixed != text:
        lg.info("corrected %r -> %r", text, fixed)
    return fixed
