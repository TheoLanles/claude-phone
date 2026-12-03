"""Paths and settings. Settings come from ~/.claude-phone/config.toml (see config.example.toml)."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

HOME = Path(os.environ.get("CLAUDE_PHONE_HOME", Path.home() / ".claude-phone"))
REPO = Path(__file__).resolve().parent.parent

ASTERISK_PREFIX = HOME / "asterisk"
ASTERISK_BIN = ASTERISK_PREFIX / "sbin" / "asterisk"
ASTERISK_ETC = HOME / "etc" / "asterisk"
# Unix socket paths are capped (104 chars on macOS, 108 on Linux), so the run dir must be short.
ASTERISK_RUN = Path("/tmp/cphone")
DB_PATH = HOME / "registry.db"
SOUNDS = HOME / "sounds"
RECORDINGS = HOME / "recordings"
MODELS = HOME / "models"
LOGS = HOME / "logs"
LOG_FILE = LOGS / "phone.log"
CONFIG_FILE = HOME / "config.toml"


def plain(text: str) -> str:
    """Without accents: 'Théo' -> 'Theo'."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


@dataclass
class Settings:
    # Who the phone is for. Spoken and typed as this name; the MCP tools become call_<name> and notify_<name>.
    owner_name: str = "the user"
    # Language of everything the phone says and of what Claude writes to be spoken: "en" or "fr". "fr" also
    # switches the voices, the meeting whisper and whisper_language to French unless config.toml sets them.
    language: str = "en"
    # Empty: this host's address on its default route, and that /24. Pin both once the host has a DHCP reservation.
    lan_ip: str = ""
    lan_cidr: str = ""
    desk_ext: str = "200"
    softphone_ext: str = "201"
    # Which endpoint call_<owner> rings. Switch to softphone_ext while testing on Linphone.
    ring_ext: str = "200"
    voicemail_ext: str = "500"
    allhands_ext: str = "9"
    operator_ext: str = "0"
    safe_ext: str = "7233"  # Crack the Safe: S-A-F-E on the keypad
    dnd_code: str = "*70"  # do not disturb on/off: Claude's calls go to voicemail, without pushes
    operator_provider: str = "piper"
    operator_voice: str = "en_GB-jenny_dioco-medium"
    first_session_ext: int = 301  # not 1xx: UK 101 is the police, 111 the NHS
    last_session_ext: int = 399
    ari_port: int = 8088
    daemon_port: int = 8765
    whisper_port: int = 8910
    # large-v3-turbo-q5_0 is the original pick (0.3 s/clip on Apple Silicon). On a CPU-only container it takes
    # a few seconds per clip; ggml-small-q5_1.bin or ggml-base.bin are faster if the box is modest.
    whisper_model: str = "ggml-large-v3-turbo-q5_0.bin"
    # Language you speak to Claude in: "en", "fr", ... or "auto". Follows `language` unless set.
    whisper_language: str = "en"
    whisper_threads: int = 4
    whisper_beam: int = 5  # beam search: fewer misheard words for ~0.1 s per phrase on base; 0 = greedy
    # Trim silence and shrink whisper's encoder window for short phrases: ~3x faster on CPU.
    whisper_fast: bool = True
    # Dialling a session is a conversation: say something, pause live_silence seconds, hear Claude's reply on the
    # line, answer again. False: what you say is typed in and Claude rings back with notify_<owner>.
    live_calls: bool = True
    live_silence: int = 2
    live_wait: int = 300  # seconds on the line waiting for Claude's reply before leaving it on screen
    live_patience: int = 4  # silent turns in a row (live_silence seconds each) before hanging up
    ring_seconds: int = 25
    record_seconds: int = 60
    goodbye_pause: float = 1.0  # after Claude's answer to a goodbye, before hanging up
    answer_settle: float = 0.7  # seconds of silence after the answer, or the phone cuts the first words
    codecs: str = "g722,ulaw,alaw"  # desk phones' codecs, in order; "opus" needs codec_opus (scripts/build-asterisk.sh)
    callerid_max: int = 17  # T31P shows 17 chars before scrolling (tested 2026-10-09)
    tts_provider: str = "piper"  # or "pocket" (Kyutai Pocket TTS: `phone voice claude pocket`), "elevenlabs"
    piper_voice: str = "en_GB-alan-medium"
    # Pocket TTS: a model per language (english, french, ...) and a built-in voice name or an audio file to clone.
    pocket_language: str = "english"
    pocket_voice: str = "alba"
    pocket_port: int = 8912
    pocket_quantize: bool = False  # int8 weights: ~15% faster on CPU (x1.53 vs x1.32 real time on 4 cores)
    # Yealink Push XML: summaries of calls and meetings on the desk phone's screen. The phone must list lan_ip
    # as its Push XML Server. desk_ip: empty means the address the phone registered from.
    screen_push: bool = False
    desk_ip: str = ""
    # Meetings (macOS Calendar only; unavailable on Linux): a whisper and a screen warn_minutes before each one, and Claude's
    # calls are held (voicemail, no pushes) from then until it ends. Empty meeting_calendars: every calendar.
    meeting_alerts: bool = False
    meeting_warn_minutes: int = 2
    meeting_calendars: list = field(default_factory=list)
    # The meeting whisper, played on the speaker without ringing. "elevenlabs_v3" acts out tags like "[whispers]".
    whisper_provider: str = "piper"
    whisper_voice: str = "en_GB-southern_english_female-low"
    whisper_text: str = "Pssst. You have a meeting."
    elevenlabs_voice_id: str = "JBFqnCBsd6RMkjVDRZzb"
    elevenlabs_model: str = "eleven_turbo_v2_5"
    # repo name -> {"provider": ..., "voice": ...}
    whisper_words: list = field(default_factory=list)  # extra words whisper should know: ["Laters", "Proxmox"]
    corrections: dict = field(default_factory=dict)  # heard -> meant, whole words: {"tout doux" = "todo"}
    repo_voices: dict = field(default_factory=dict)
    # Phonebook for the T31P's Directory: the one listener on the LAN, limited to lan_cidr.
    phonebook_port: int = 8766
    # repo name -> T31P ringtone 1-8. Unlisted repos get a stable pick from their name.
    repo_ringtones: dict = field(default_factory=dict)
    # Push to the ntfy app when a call is missed. The topic is a secret in the keychain (`phone push`).
    ntfy_server: str = "https://ntfy.sh"
    push_text: bool = True  # include the question/announcement; False sends only who called

    @property
    def owner(self) -> str:
        """owner_name for the start of a sentence."""
        return self.owner_name[:1].upper() + self.owner_name[1:]

    @property
    def owner_slug(self) -> str:
        """'Sam Lee' -> 'sam_lee', 'Théo' -> 'theo', 'the user' -> 'user': the suffix of the MCP tool names."""
        name = re.sub(r"^the\s+", "", plain(self.owner_name).strip().lower())
        return re.sub(r"[^a-z0-9]+", "_", name).strip("_") or "user"

    @property
    def ari_url(self) -> str:
        return f"http://127.0.0.1:{self.ari_port}/ari"

    @property
    def daemon_url(self) -> str:
        return f"http://127.0.0.1:{self.daemon_port}"

    @property
    def whisper_url(self) -> str:
        return f"http://127.0.0.1:{self.whisper_port}"

    @property
    def pocket_url(self) -> str:
        return f"http://127.0.0.1:{self.pocket_port}"


LANGUAGES = ("en", "fr")
# Defaults that follow `language`, for keys config.toml leaves out.
LANGUAGE_DEFAULTS = {
    "fr": {
        "piper_voice": "fr_FR-upmc-medium:pierre",  # 22 kHz: about twice as fast as fr_FR-tom (44 kHz)
        "operator_voice": "fr_FR-siwis-medium",
        "whisper_voice": "fr_FR-siwis-low",
        "whisper_text": "Psst. Tu as une réunion.",
        "whisper_language": "fr",
        "pocket_language": "french",
        "pocket_voice": "estelle",
    },
}


def load() -> Settings:
    s = Settings()
    data = tomllib.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
    for k, v in data.items():
        if hasattr(s, k):
            setattr(s, k, v)
    if s.language not in LANGUAGES:
        s.language = "en"
    for k, v in LANGUAGE_DEFAULTS.get(s.language, {}).items():
        if k not in data:
            setattr(s, k, v)
    if not s.lan_ip:
        s.lan_ip = detect_lan_ip() or ""
    if s.lan_ip and not s.lan_cidr:
        s.lan_cidr = s.lan_ip.rsplit(".", 1)[0] + ".0/24"
    return s


def bound_ip() -> str | None:
    """The address the generated Asterisk config listens on, which stays put when a detected lan_ip moves."""
    conf = ASTERISK_ETC / "pjsip.conf"
    m = re.search(r"^bind=([\d.]+):", conf.read_text(), re.M) if conf.exists() else None
    return m.group(1) if m else None


def detect_lan_ip() -> str | None:
    """IPv4 address this host uses on its default route (a UDP connect sends nothing)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed, only selects the outgoing interface
            ip = s.getsockname()[0]
        return ip if ip and not ip.startswith("127.") else None
    except OSError:
        return None


def current_lan_ips() -> set[str]:
    """IPv4 addresses on this host, to spot the address drifting away from lan_ip."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    ips = set()
    for line in out.splitlines():
        parts = line.split()
        if "inet" in parts:
            ip = parts[parts.index("inet") + 1].split("/")[0]
            if not ip.startswith("127."):
                ips.add(ip)
    return ips


def ip_warning() -> str | None:
    s = load()
    ip = bound_ip() or s.lan_ip
    if not ip:
        return "This host has no network address, so the desk phone can't be reached."
    if ip in current_lan_ips():
        return None
    return (f"This host doesn't have {ip}, so the desk phone can't be reached: calls go to voicemail "
            f"and missed-call pushes. Away from home, that's expected. If the home address changed for good, set "
            f"lan_ip in {CONFIG_FILE}, run `phone restart asterisk`, and update the SIP server on the phones.")


def ensure_dirs() -> None:
    for d in (HOME, ASTERISK_ETC, SOUNDS, RECORDINGS, MODELS, LOGS):
        d.mkdir(parents=True, exist_ok=True)
