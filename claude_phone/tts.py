"""Text to speech with swappable providers. Output is 16 kHz mono 16-bit WAV saved as *.wav16,
which Asterisk plays natively (no transcoding for G.722 calls). Results are cached by content hash."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import subprocess
import tempfile
import threading
import urllib.request
import wave
from collections.abc import Mapping
from pathlib import Path

from . import config, keychain


class Provider:
    name = "base"

    def render(self, text: str, voice: str | None, out_wav: Path) -> None:
        raise NotImplementedError


def _to_wav16(src: Path, dst: Path) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
                    "-ac", "1", "-ar", "16000", "-sample_fmt", "s16", "-f", "wav", str(dst)],
                   check=True, capture_output=True)


def piper_dir() -> Path:
    return config.MODELS / "piper"


def ensure_piper_voice(voice: str) -> Path:
    """Path of the voice's .onnx, downloading it (and its .json) from Hugging Face on first use."""
    d = piper_dir()
    model = d / f"{voice}.onnx"
    if not (model.exists() and model.with_suffix(".onnx.json").exists()):
        from piper.download_voices import download_voice
        d.mkdir(parents=True, exist_ok=True)
        download_voice(voice, d)
    return model


# Spellings espeak (Piper's phonemizer) reads wrong, per voice language. Bump PRONUNCIATION when changing them:
# it is part of the speech cache key, so phrases rendered with the old spelling are re-rendered.
PRONUNCIATION = 3
FIXES = {
    # "Vas-y", "Allez-y", "Allons-y": espeak reads the y as the letter, "i grec" (heard as "vazi grec").
    "fr": [(re.compile(r"-y\b", re.I), "-zi")],
}


def pronounce(text: str, model: str) -> str:
    for pattern, repl in FIXES.get(model[:2], []):
        text = pattern.sub(repl, text)
    return owner_spelling(text)


def owner_spelling(text: str) -> str:
    """The owner's name as config.toml spells it, accents included: Claude may write "Theo" for "Théo", and
    voices read an unaccented "Theo" as English ("thee-oh")."""
    name = config.load().owner_name
    if config.plain(name) != name:
        text = re.sub(rf"\b{re.escape(config.plain(name))}\b", name, text, flags=re.I)
    return text


PIPER_NAME = re.compile(r"^[a-z]{2,3}_[A-Z]{2}-[\w]+-(x_low|low|medium|high)$")
_voices: dict = {}
_voices_lock = threading.Lock()


def _piper(voice: str):
    with _voices_lock:  # the model stays loaded: ~0.2 s per phrase instead of ~1.5 s cold
        if voice not in _voices:
            from piper import PiperVoice
            _voices[voice] = PiperVoice.load(ensure_piper_voice(voice))
        return _voices[voice]


class Piper(Provider):
    """Local neural voices (https://github.com/OHF-Voice/piper1-gpl). Voice names look like en_GB-alan-medium;
    the full list, French included, is at https://huggingface.co/rhasspy/piper-voices."""
    name = "piper"

    def render(self, text: str, voice: str | None, out_wav: Path) -> None:
        if not voice or not PIPER_NAME.match(voice.partition(":")[0]):  # e.g. a macOS voice name in an old config
            voice = config.load().piper_voice
        # "model:speaker" picks one voice of a multi-speaker model, by name or number: fr_FR-upmc-medium:pierre
        model, _, speaker = voice.partition(":")
        text = pronounce(text, model)
        v = _piper(model)
        syn = None
        if speaker:
            ids = v.config.speaker_id_map or {}
            sid = int(speaker) if speaker.isdigit() else ids.get(speaker)
            if sid is None:
                raise ValueError(f"{model} has no speaker {speaker!r} (it has: {', '.join(ids) or 'one voice'})")
            from piper import SynthesisConfig
            syn = SynthesisConfig(speaker_id=sid)
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "t.wav"
            with wave.open(str(raw), "wb") as w:
                v.synthesize_wav(text, w, syn_config=syn)
            _to_wav16(raw, out_wav)


class Say(Piper):
    """'say' was the macOS voice; configs that still name it get Piper."""
    name = "say"


class ElevenLabs(Provider):
    name = "elevenlabs"
    model: str | None = None  # None: elevenlabs_model from config

    def render(self, text: str, voice: str | None, out_wav: Path) -> None:
        key = keychain.elevenlabs_key()
        if not key:
            raise RuntimeError("no ElevenLabs key (set ELEVENLABS_API_KEY or keychain item claude-phone/elevenlabs)")
        s = config.load()
        voice = voice or s.elevenlabs_voice_id
        req = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=pcm_16000",
            data=json.dumps({"text": text, "model_id": self.model or s.elevenlabs_model}).encode(),
            headers={"xi-api-key": key, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            pcm = r.read()
        _write_wav(out_wav, pcm, 16000)


class ElevenLabsV3(ElevenLabs):
    """Eleven v3, which acts out audio tags such as "[whispers]"."""
    name = "elevenlabs_v3"
    model = "eleven_v3"


def _write_wav(path: Path, pcm: bytes, rate: int) -> None:
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def pocket_voice(voice: str | None, s: config.Settings) -> str:
    """The Pocket TTS voice to use: a built-in name (estelle, alba...) or an audio file to clone. A Piper voice name
    (operator_voice left from Piper) means the default pocket_voice."""
    if not voice or PIPER_NAME.match(voice.partition(":")[0]):
        return s.pocket_voice
    return voice


def _multipart(fields: dict[str, str], files: dict[str, Path]) -> tuple[bytes, str]:
    boundary = "cphone" + hashlib.sha256(json.dumps(sorted(fields.items())).encode()).hexdigest()[:24]
    out = b""
    for k, v in fields.items():
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode()
    for k, p in files.items():
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{p.name}"\r\n'
                f"Content-Type: application/octet-stream\r\n\r\n").encode() + p.read_bytes() + b"\r\n"
    return out + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


class Pocket(Provider):
    """Kyutai Pocket TTS (https://github.com/kyutai-labs/pocket-tts): a resident server (`pocket` service) on CPU,
    about 1.2x faster than real time in French on 4 cores. Its model stays loaded; the voice it was started with
    (pocket_voice) is precomputed, other voices are encoded on first use."""
    name = "pocket"

    def render(self, text: str, voice: str | None, out_wav: Path) -> None:
        s = config.load()
        voice = pocket_voice(voice, s)
        fields, files = {"text": owner_spelling(text)}, {}
        if voice != s.pocket_voice:
            path = Path(voice).expanduser()
            if path.is_file():
                files["voice_wav"] = path
            else:
                fields["voice_url"] = voice
        body, ctype = _multipart(fields, files)
        req = urllib.request.Request(f"{s.pocket_url}/tts", data=body, headers={"Content-Type": ctype})
        with urllib.request.urlopen(req, timeout=120) as r:
            audio = r.read()
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "p.wav"
            raw.write_bytes(audio)
            _to_wav16(raw, out_wav)


def pocket_ready(timeout: float = 0) -> bool:
    """Whether the Pocket TTS server answers, waiting up to timeout seconds (it loads its model at start)."""
    import time
    end = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(f"{config.load().pocket_url}/health", timeout=3):
                return True
        except Exception:
            if time.monotonic() >= end:
                return False
            time.sleep(1)


PROVIDERS: dict[str, Provider] = {p.name: p for p in (Piper(), Say(), ElevenLabs(), ElevenLabsV3(), Pocket())}
LOCAL = ("piper", "say")


def voice_for(repo: str | None) -> tuple[str, str | None]:
    s = config.load()
    rv = s.repo_voices.get(repo or "", {}) if repo else {}
    return rv.get("provider", s.tts_provider), rv.get("voice")


def pocket_used(s: config.Settings) -> bool:
    """Whether any voice is Pocket TTS, so its server must run."""
    return "pocket" in {s.tts_provider, s.operator_provider, s.whisper_provider,
                        *(v.get("provider") for v in s.repo_voices.values() if isinstance(v, dict))}


def pieces(text: str, repo: str | None) -> list[str]:
    """Speech cut into the pieces rendered one ahead of the one playing, for the repo's voice."""
    return paced(text) if voice_for(repo)[0] == "pocket" else sentences(text)


def render(text: str, repo: str | None = None, voice: tuple[str, str | None] | None = None) -> str:
    """Render (or reuse) speech for text. Returns the Asterisk media URI ('sound:/abs/path' without extension).
    `voice` is (provider, voice) and overrides the repo's voice."""
    provider, voice = voice or voice_for(repo)
    asked = voice
    s = config.load()
    extra: list = []
    if provider == "pocket":
        voice, extra = pocket_voice(voice, s), [s.pocket_language]
    elif not voice:  # name the default voice in the cache key, so changing it in config isn't masked by old speech
        voice = s.piper_voice if provider in LOCAL else s.elevenlabs_voice_id
    parts = [provider, voice, text] + ([PRONUNCIATION] if provider in LOCAL else []) + extra
    key = hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:20]
    base = config.SOUNDS / "tts" / key
    out = base.with_suffix(".wav16")
    if out.exists():
        out.touch()  # housekeeping expires speech by last use
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = base.with_suffix(".tmp.wav")
        try:
            PROVIDERS[provider].render(text, voice, tmp)
        except Exception as e:
            if provider in LOCAL:
                raise
            from . import log
            log.get("tts").warning("%s failed (%s): Piper reads this one", provider, e)
            tmp.unlink(missing_ok=True)
            # Never leave a call silent, and keep Piper's speech under Piper's own key: the next call tries again.
            piper = asked if asked and PIPER_NAME.match(asked.partition(":")[0]) else None
            return render(text, voice=("piper", piper))
        tmp.rename(out)
    return f"sound:{base}"


async def render_async(text: str, repo: str | None = None, voice: tuple[str, str | None] | None = None) -> str:
    return await asyncio.to_thread(render, text, repo, voice)


def operator_voice() -> tuple[str, str | None]:
    s = config.load()
    return s.operator_provider, s.operator_voice


def op(text: str) -> str:
    return render(text, voice=operator_voice())


async def op_async(text: str) -> str:
    return await asyncio.to_thread(op, text)


def beep() -> str:
    """A short 880 Hz beep, generated once."""
    import math
    import struct
    base = config.SOUNDS / "beep"
    out = base.with_suffix(".wav16")
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        rate, dur = 16000, 0.25
        n = int(rate * dur)
        frames = b"".join(
            struct.pack("<h", int(9000 * math.sin(2 * math.pi * 880 * i / rate) * min(1, i / 400, (n - i) / 400)))
            for i in range(n)
        )
        tmp = base.with_suffix(".tmp.wav")
        _write_wav(tmp, frames, rate)
        tmp.rename(out)
    return f"sound:{base}"


class ByLanguage(Mapping):
    """A table per language; reads pick the one for `language` in config.toml (English when missing)."""

    def __init__(self, tables: dict[str, dict[str, str]]):
        self.tables = tables

    def _table(self) -> dict[str, str]:
        return self.tables.get(config.load().language) or self.tables["en"]

    def __getitem__(self, key: str) -> str:
        return self._table().get(key) or self.tables["en"][key]

    def __iter__(self):
        return iter(self.tables["en"])

    def __len__(self) -> int:
        return len(self.tables["en"])


# Fixed phrases, pre-rendered by `phone prerender` and on daemon start.
PHRASES = ByLanguage({
    "en": {
        "no_session": "There's no session on that extension.",
        "project_offline": "{label} isn't running right now.",
        "vm_none": "You have no messages. Back to work.",
        "vm_intro": "You have {n} {questions} waiting.",
        "vm_done": "That's everything. The message light is off.",
        "vm_from": "Question from {label}.",
        "vm_keys": "Answer after the beep. Press hash to skip, or seven to delete.",
        "vm_saved": "Got it.",
        "vm_skipped": "Skipped.",
        "vm_deleted": "Deleted.",
        "vm_session_gone": "That session has closed, so I've kept your answer in the log.",
        "connected": "You're through to {label}.",
        "sent": "Sent.",
        "nothing_heard": "I didn't catch anything, so nothing was sent.",
        "transcribe_failed": "Sorry, I couldn't transcribe that. Nothing was sent.",
        "inject_failed": "I couldn't reach that tab. Nothing was sent.",
        "not_running": "Claude isn't running in that session any more. Nothing was sent.",
        "sent_reply": "Sent. Claude will call you back with the answer.",
        "reply_timeout": "Claude is still working. The answer will be on screen.",
        "reply_empty": "Claude has finished, with nothing to say out loud.",
        "busy": "The line's busy.",
        "goodbye": "That's all. Bye!",
        "allhands_none": "There are no live sessions to talk to.",
        "allhands_intro": "All hands. Your message goes to {n} {sessions}.",
        "allhands_sent": "Sent to {n} {sessions}.",
    },
    "fr": {
        "no_session": "Il n'y a aucune session sur ce poste.",
        "project_offline": "{label} n'est pas lancé en ce moment.",
        "vm_none": "Tu n'as aucun message. Au travail !",
        "vm_intro": "Tu as {n} {questions} en attente.",
        "vm_done": "C'est tout. Le voyant des messages est éteint.",
        "vm_from": "Question de {label}.",
        "vm_keys": "Réponds après le bip. Appuie sur dièse pour passer, ou sur sept pour supprimer.",
        "vm_saved": "C'est noté.",
        "vm_skipped": "Je passe.",
        "vm_deleted": "Supprimé.",
        "vm_session_gone": "Cette session est fermée, alors j'ai gardé ta réponse dans le journal.",
        "connected": "Tu es en ligne avec {label}.",
        "sent": "Envoyé.",
        "nothing_heard": "Je n'ai rien entendu, donc rien n'a été envoyé.",
        "transcribe_failed": "Désolé, je n'ai pas réussi à transcrire. Rien n'a été envoyé.",
        "inject_failed": "Je n'arrive pas à joindre cette session. Rien n'a été envoyé.",
        "not_running": "Claude n'est plus lancé dans cette session. Rien n'a été envoyé.",
        "sent_reply": "Envoyé. Claude te rappelle avec la réponse.",
        "reply_timeout": "Claude travaille encore. La réponse sera à l'écran.",
        "reply_empty": "Claude a terminé, sans rien à dire à voix haute.",
        "busy": "La ligne est occupée.",
        "goodbye": "C'est tout. Salut !",
        "allhands_none": "Il n'y a aucune session active à qui parler.",
        "allhands_intro": "Message à tout le monde. Il partira vers {n} {sessions}.",
        "allhands_sent": "Envoyé à {n} {sessions}.",
    },
})

# Words the daemon builds sentences from.
WORDS = ByLanguage({
    "en": {"question": "question", "questions": "questions", "session": "session", "sessions": "sessions",
           "or": " or ", "extension": "extension", "transfer_to": "Putting you through to {label}.",
           "by_phone": "[By phone]", "live": "[On the phone, live]",
           "code_on_screen": "the code is on screen", "more_on_screen": "The rest is on screen.",
           "name_operator": "Operator", "name_voicemail": "Voicemail", "name_allhands": "All sessions",
           "name_safe": "Crack the Safe", "name_echo": "Echo test", "name_tone": "Tone test",
           "name_dnd": "Do not disturb"},
    "fr": {"question": "question", "questions": "questions", "session": "session", "sessions": "sessions",
           "or": " ou ", "extension": "poste", "transfer_to": "Je te passe {label}.",
           "by_phone": "[Au téléphone]", "live": "[Au téléphone, en direct]",
           "code_on_screen": "le code est à l'écran", "more_on_screen": "La suite est à l'écran.",
           "name_operator": "Secrétaire", "name_voicemail": "Messagerie", "name_allhands": "Toutes les sessions",
           "name_safe": "Coffre-fort", "name_echo": "Test d'écho", "name_tone": "Tonalité",
           "name_dnd": "Ne pas déranger"},
})


def speakable(text: str, limit: int = 450) -> str:
    """Claude's on-screen reply made fit to read out: no code blocks, links or markdown, cut at a sentence."""
    text = re.sub(r"```.*?(```|$)", f" ({WORDS['code_on_screen']}) ", text, flags=re.S)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # [label](link) -> label
    text = re.sub(r"https?://[^\s)]+", "", text)
    text = re.sub(r"[`*_#>|]+", " ", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[:end + 1] if end > limit // 3 else cut.rsplit(" ", 1)[0] + "…") + " " + WORDS["more_on_screen"]


def sentences(text: str, first_max: int = 90) -> list[str]:
    """Split speech into sentences so the first can play while the rest render. The first piece is kept short
    (cut at a comma) because the caller waits for it; pieces under 25 characters ride with the next one."""
    parts = [p for p in re.split(r"(?<=[.!?…;:])\s+", text.strip()) if p]
    if parts and len(parts[0]) > first_max:
        head = parts[0]
        cut = head.find(", ", 30)
        if 0 < cut < first_max:
            parts[0:1] = [head[:cut + 1], head[cut + 2:]]
    out: list[str] = []
    for p in parts:
        if out and len(out[-1]) < 25:
            out[-1] = f"{out[-1]} {p}"
        else:
            out.append(p)
    return out


_ENDS = (re.compile(r"[.!?…;:](?=\s)"), re.compile(r",(?=\s)"))


def paced(text: str, first: int = 40, longest: int = 140) -> list[str]:
    """Pieces for a voice that renders barely faster than it speaks (Pocket: ~1.25x on 4 cores). The first is short
    (a sentence end that fits, else a comma, else between words), so the caller hears it ~2 s after the reply. The
    rest are whole sentences: they render back to back while the first ones play (Daemon.speak), so the lead grows,
    and only sentences over `longest` characters are cut, at commas."""
    text = " ".join(text.split())
    if len(text) <= first + 12:  # a few words over beats a tail of two words
        return [text] if text else []
    head = text[:first + 1]
    cut = -1
    for rx in _ENDS:
        ends = [m.end() for m in rx.finditer(head) if m.end() >= first * 0.4]
        if ends:
            cut = ends[-1]
            break
    if cut < 0:
        cut = head.rfind(" ")
        if cut <= 0:
            cut = first
    out = [text[:cut].strip()]
    for part in sentences(text[cut:].strip(), first_max=10**6):
        while len(part) > longest:
            commas = [m.end() for m in _ENDS[1].finditer(part[:longest]) if m.end() >= 30]
            if not commas:
                break
            out.append(part[:commas[-1]].strip())
            part = part[commas[-1]:].strip()
        out.append(part)
    return out


def plural(n: int, word: str) -> str:
    """plural(2, "session") -> "sessions", in the configured language."""
    return WORDS[word if n == 1 else word + "s"]


def phrase(key: str, repo: str | None = None, **kw) -> str:
    return render(PHRASES[key].format(**kw), repo)


def spoken_label(label: str) -> str:
    """'lemon-stand/feat/ags-2' -> 'lemon stand, feat ags 2' so say/ElevenLabs read it naturally."""
    repo, _, branch = label.partition("/")
    clean = lambda x: " ".join(x.replace("-", " ").replace("_", " ").replace("/", " ").split())
    return f"{clean(repo)}, {clean(branch)}" if branch else clean(repo)


OPERATOR = ByLanguage({
    "en": {
        "greeting": "Operator, how can I help?",
        "connecting": "Putting you through to {label}. Hold the line.",
        "which": "I've got {options}. Which one would you like?",
        "unplaced": "Sorry caller, I can't place that one. Try dialling the extension directly. Goodbye!",
        "again": "Sorry caller, I didn't catch that. Who was it you wanted?",
        "nobody": "Sorry caller, there's nobody on the switchboard right now. Goodbye!",
        "else": "Anything else?",
        "bye": "Righto. Goodbye!",
        "hold": "{label} is busy on a task. Please hold, and I'll put you through the moment it's done. "
                "Or press hash to leave your message now.",
        "important": "Your call is important to us. Please continue to hold, or press hash to leave your message now.",
        "dnd_on": "Do not disturb is on. Claude's calls will go to voicemail.",
        "dnd_off": "Do not disturb is off. Claude can call you again.",
    },
    "fr": {
        "greeting": "Secrétariat, j'écoute ?",
        "connecting": "Je vous passe {label}. Ne quittez pas.",
        "which": "J'ai {options}. Lequel voulez-vous ?",
        "unplaced": "Désolée, je ne trouve pas votre correspondant. Composez directement son poste. Au revoir !",
        "again": "Pardon, je n'ai pas compris. Qui souhaitez-vous joindre ?",
        "nobody": "Désolée, il n'y a personne pour le moment. Au revoir !",
        "else": "Autre chose ?",
        "bye": "Très bien. Au revoir !",
        "hold": "{label} est occupé sur une tâche. Ne quittez pas, je vous le passe dès qu'il a fini. "
                "Ou appuyez sur dièse pour laisser votre message tout de suite.",
        "important": "Votre appel est important pour nous. Merci de patienter, ou appuyez sur dièse pour laisser "
                     "votre message tout de suite.",
        "dnd_on": "Mode ne pas déranger activé. Les appels de Claude iront sur la messagerie.",
        "dnd_off": "Mode ne pas déranger désactivé. Claude peut de nouveau vous appeler.",
    },
})


def prerender() -> int:
    from . import hold
    beep()
    hold.render()
    if pocket_used(config.load()):
        pocket_ready(timeout=90)  # it loads its model as the daemon starts; else these would all be Piper's
    n = 0
    for v in OPERATOR.values():
        if "{" not in v:
            op(v)
    for k, v in PHRASES.items():
        if "{" not in v:
            render(v)
            n += 1
    return n + prerender_projects()


def prerender_projects() -> int:
    """The phrases that name a project or count something, for every project seen: the caller hears them at once
    instead of waiting for the voice (Pocket takes 2-3 s a phrase). Already rendered ones are only touched."""
    from . import registry
    live = registry.all_sessions()
    labels = {s.label: s.repo for s in live}
    for project, _ in registry.projects():
        labels.setdefault(project, project.split("/")[0])
    for label, repo in labels.items():
        said = spoken_label(label)
        render(PHRASES["connected"].format(label=said), repo)
        phrase("project_offline", label=said)
        op(OPERATOR["connecting"].format(label=said))
        op(OPERATOR["hold"].format(label=said))
        render(PHRASES["vm_from"].format(label=said))
    for k in range(1, 6):
        render(PHRASES["vm_intro"].format(n=k, questions=plural(k, "question")))
    for k in range(1, max(3, len(live)) + 1):
        render(PHRASES["allhands_intro"].format(n=k, sessions=plural(k, "session")))
        render(PHRASES["allhands_sent"].format(n=k, sessions=plural(k, "session")))
    return len(labels)
