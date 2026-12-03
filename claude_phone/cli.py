"""`phone` command line."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from . import config, conftool, keychain, registry, tts

RUN = config.HOME / "run"
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{}"


# --- Asterisk config ---

def render_asterisk_config() -> None:
    s = config.load()
    subs = {
        "ETC": str(config.ASTERISK_ETC), "PREFIX": str(config.ASTERISK_PREFIX), "HOME": str(config.HOME),
        "RUN": str(config.ASTERISK_RUN), "ARI_PORT": str(s.ari_port), "LAN_IP": s.lan_ip,
        "LAN_CIDR": s.lan_cidr, "DESK_EXT": s.desk_ext, "CODECS": s.codecs, "SOFT_EXT": s.softphone_ext,
        "SIP_PASSWORD": keychain.get_or_create("sip"), "ARI_PASSWORD": keychain.get_or_create("ari"),
        "ECHO_NAME": tts.WORDS["name_echo"], "TONE_NAME": tts.WORDS["name_tone"],
    }
    config.ASTERISK_ETC.mkdir(parents=True, exist_ok=True)
    (config.HOME / "logs" / "asterisk").mkdir(parents=True, exist_ok=True)
    for tmpl in sorted((config.REPO / "asterisk").glob("*.conf.tmpl")):
        text = tmpl.read_text(encoding="utf-8")
        for k, v in subs.items():
            text = text.replace(f"@@{k}@@", v)
        out = config.ASTERISK_ETC / tmpl.name.removesuffix(".tmpl")
        out.write_text(text, encoding="utf-8")
        out.chmod(0o600)


def asterisk_cmd(*args: str) -> list[str]:
    return [str(config.ASTERISK_BIN), "-C", str(config.ASTERISK_ETC / "asterisk.conf"), *args]


def asterisk_rx(cmd: str) -> str:
    r = subprocess.run(asterisk_cmd("-rx", cmd), capture_output=True, text=True, timeout=10)
    return r.stdout


# --- processes ---

def _pid(name: str) -> int | None:
    f = RUN / f"{name}.pid"
    try:
        pid = int(f.read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def _spawn(name: str, argv: list[str]) -> None:
    if _pid(name):
        print(f"{name}: already running")
        return
    RUN.mkdir(parents=True, exist_ok=True)
    out = open(config.LOGS / f"{name}.out", "a")
    p = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    (RUN / f"{name}.pid").write_text(str(p.pid))
    print(f"{name}: started (pid {p.pid})")


def _stop(name: str) -> None:
    pid = _pid(name)
    if not pid:
        print(f"{name}: not running")
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        try:
            os.kill(pid, 0)
            time.sleep(0.1)
        except OSError:
            break
    (RUN / f"{name}.pid").unlink(missing_ok=True)
    print(f"{name}: stopped")


def model_path() -> Path:
    return config.MODELS / config.load().whisper_model


def ensure_model() -> None:
    p = model_path()
    if not p.exists():
        print(f"downloading {p.name} ...")
        config.MODELS.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(MODEL_URL.format(p.name), p.with_suffix(".part"))
        p.with_suffix(".part").rename(p)


def py_argv(*args: str) -> list[str]:
    return [sys.executable, "-m", "claude_phone", *args]


def whisper_server() -> str:
    """whisper.cpp's server: on PATH, or where scripts/build-whisper.sh puts it."""
    return shutil.which("whisper-server") or str(config.HOME / "whisper.cpp" / "build" / "bin" / "whisper-server")


SERVICES = {
    "asterisk": lambda s: asterisk_cmd("-f", "-n"),
    "whisper": lambda s: [whisper_server(), "-m", str(model_path()), "--host", "127.0.0.1",
                          "--port", str(s.whisper_port), "-t", str(s.whisper_threads), "--no-timestamps",
                          "-l", s.whisper_language] + (["-bs", str(s.whisper_beam)] if s.whisper_beam > 1 else []),
    "pocket": lambda s: [str(pocket_bin()), "serve", "--host", "127.0.0.1", "--port", str(s.pocket_port),
                         "--language", s.pocket_language, "--default-voice", s.pocket_voice]
                        + (["--quantize"] if s.pocket_quantize else []),
    "daemon": lambda s: py_argv("daemon"),
}

# --- Pocket TTS: its own venv (PyTorch is ~1 GB), and a service only while a voice uses it ---

POCKET_VENV = config.HOME / "pocket-tts"


def pocket_bin() -> Path:
    return POCKET_VENV / "bin" / "pocket-tts"


def ensure_pocket() -> None:
    if pocket_bin().exists():
        return
    print("installing Pocket TTS in", POCKET_VENV, "(PyTorch for CPU, ~1.2 GB, a few minutes) ...", flush=True)
    pip = [str(POCKET_VENV / "bin" / "python"), "-m", "pip", "install", "-q"]
    try:
        subprocess.run([sys.executable, "-m", "venv", str(POCKET_VENV)], check=True)
        subprocess.run(pip + ["--index-url", "https://download.pytorch.org/whl/cpu", "torch"], check=True)
        subprocess.run(pip + ["pocket-tts"], check=True)
    except (subprocess.CalledProcessError, OSError) as e:
        shutil.rmtree(POCKET_VENV, ignore_errors=True)
        raise SystemExit(f"Pocket TTS install failed: {e}")


def services(s=None) -> list[str]:
    """The services to run: pocket only while a voice uses it."""
    s = s or config.load()
    return [n for n in SERVICES if n != "pocket" or (tts.pocket_used(s) and pocket_bin().exists())]


def sync_pocket() -> None:
    """Start, restart or stop the Pocket TTS service to match the settings."""
    s = config.load()
    want = tts.pocket_used(s)
    if want:
        ensure_pocket()
    if _no_systemd() is None and (want or _managed("pocket")):
        if want:
            write_unit("pocket", SERVICES["pocket"](s))
            _systemctl("daemon-reload")
            r = _systemctl("enable", "--now", _unit("pocket"))
            r = _systemctl("restart", _unit("pocket")) if r.returncode == 0 else r
            print(f"pocket: {'restarted' if r.returncode == 0 else 'FAILED ' + r.stderr.strip()}")
        else:
            _systemctl("disable", "--now", _unit("pocket"))
            _unit_file("pocket").unlink(missing_ok=True)
            _systemctl("daemon-reload")
            print("pocket: stopped (no voice uses it)")
    elif want:
        _stop("pocket")
        _spawn("pocket", SERVICES["pocket"](s))
    elif _pid("pocket"):
        _stop("pocket")
    if want:
        print("pocket: loading the model ...", flush=True)
        print("pocket: ready" if tts.pocket_ready(timeout=180) else
              f"pocket: not answering yet (phone logs pocket); Piper speaks meanwhile")


# --- systemd user units (no root once lingering is on: `sudo loginctl enable-linger $USER`) ---

UNITS = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"


def _unit(name: str) -> str:
    return f"claude-phone-{name}.service"


def _unit_file(name: str) -> Path:
    return UNITS / _unit(name)


def _managed(name: str) -> bool:
    return _unit_file(name).exists()


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def _agent_pid(name: str) -> int | None:
    r = _systemctl("show", "-p", "MainPID", "--value", _unit(name))
    try:
        pid = int(r.stdout.strip())
        return pid or None
    except ValueError:
        return None


def _quote(arg: str) -> str:
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def write_unit(name: str, argv: list[str]) -> None:
    UNITS.mkdir(parents=True, exist_ok=True)
    out = config.LOGS / f"{name}.out"
    after = {"daemon": "claude-phone-asterisk.service claude-phone-whisper.service claude-phone-pocket.service"
             }.get(name, "")
    path = os.pathsep.join([str(Path(sys.executable).parent), "/usr/local/bin", "/usr/bin", "/bin",
                            "/usr/local/sbin", "/usr/sbin", "/sbin"])
    _unit_file(name).write_text(f"""[Unit]
Description=claude-phone {name}
After=network-online.target {after}

[Service]
ExecStart={" ".join(_quote(a) for a in argv)}
WorkingDirectory={config.HOME}
Environment=PATH={path}
Restart=always
RestartSec=5
StandardOutput=append:{out}
StandardError=append:{out}

[Install]
WantedBy=default.target
""")


def _no_systemd() -> str | None:
    r = _systemctl("is-system-running")
    if r.returncode != 0 and not r.stdout.strip():
        return ("systemd --user isn't reachable (" + (r.stderr.strip() or "no bus") + "). Log in over SSH as this "
                "user (not `su`), run `sudo loginctl enable-linger $USER`, and on Proxmox enable the "
                "container's 'nesting' feature. Meanwhile `phone up` runs everything without systemd.")
    return None


def cmd_install_services(a) -> None:
    problem = _no_systemd()
    if problem:
        raise SystemExit(problem)
    config.ensure_dirs()
    s = config.load()
    render_asterisk_config()
    ensure_model()
    if tts.pocket_used(s):
        ensure_pocket()
    names = services(s)
    if "pocket" not in names and _managed("pocket"):
        _systemctl("disable", "--now", _unit("pocket"))
        _unit_file("pocket").unlink(missing_ok=True)
    changed = set()
    for n in names:
        _stop(n)  # anything started by hand
        before = _unit_file(n).read_text() if _managed(n) else None
        write_unit(n, SERVICES[n](s))
        if before is not None and before != _unit_file(n).read_text():
            changed.add(n)
    _systemctl("daemon-reload")
    for n in names:
        r = _systemctl("enable", "--now", _unit(n))
        if r.returncode == 0 and n in changed:  # `enable --now` leaves a running service on its old command line
            r = _systemctl("restart", _unit(n))
        state = "restarted" if n in changed else "installed"
        print(f"{n}: {state if r.returncode == 0 else 'FAILED ' + r.stderr.strip()}")


def cmd_uninstall_services(a) -> None:
    for n in SERVICES:
        _systemctl("disable", "--now", _unit(n))
        _unit_file(n).unlink(missing_ok=True)
        print(f"{n}: removed")
    _systemctl("daemon-reload")


def cmd_up(a) -> None:
    config.ensure_dirs()
    s = config.load()
    render_asterisk_config()
    ensure_model()
    names = [a.only] if a.only else services(s)
    for n in names:
        if _managed(n):
            r = _systemctl("start", _unit(n))
            print(f"{n}: {'started' if r.returncode == 0 else 'FAILED ' + r.stderr.strip()} (systemd)")
            continue
        _spawn(n, SERVICES[n](s))
        if n == "asterisk":
            time.sleep(3)
        if n == "whisper":
            time.sleep(2)


def cmd_down(a) -> None:
    names = [a.only] if a.only else list(reversed(services()))
    for n in names:
        if _managed(n):
            _systemctl("stop", _unit(n))
            print(f"{n}: stopped (systemd; `phone up` to start)")
            continue
        _stop(n)


def cmd_restart(a) -> None:
    names = [a.only] if a.only else services()
    if all(_managed(n) for n in names):
        render_asterisk_config()
        for n in names:
            r = _systemctl("restart", _unit(n))
            print(f"{n}: {'restarted' if r.returncode == 0 else 'FAILED ' + r.stderr.strip()}")
        return
    cmd_down(a)
    cmd_up(a)


def cmd_status(a) -> None:
    w = config.ip_warning()
    if w:
        print("WARNING:", w)
    for n in services():
        pid = _agent_pid(n) if _managed(n) else _pid(n)
        how = " (systemd)" if _managed(n) else ""
        print(f"{n:9} {'running pid ' + str(pid) if pid else 'stopped'}{how}")
    try:
        with urllib.request.urlopen(f"{config.load().daemon_url}/health", timeout=3) as r:
            print("health   ", json.loads(r.read()))
    except Exception as e:
        print("health    unavailable:", e)
    if _pid("asterisk") or (_managed("asterisk") and _agent_pid("asterisk")):
        print(asterisk_rx("pjsip show contacts").strip())


def cmd_list(a) -> None:
    rows = registry.all_sessions()
    if not rows:
        print("No live sessions.")
        return
    print(f"{'EXT':4} {'REPO':22} {'BRANCH':28} {'STATUS':8} {'RING':5} SINCE")
    for s in rows:
        b = s.branch or ""
        if s.worktree:
            b = f"{b} [{s.worktree}]"
        since = datetime.fromtimestamp(s.started_at).strftime("%H:%M")
        ring = config.load().repo_ringtones.get(s.repo) or registry.ringtone(s.repo)
        print(f"{s.ext:<4} {s.repo[:22]:22} {b[:28]:28} {s.status:8} {ring:<5} {since}")


def cmd_vm(a) -> None:
    for v in registry.pending_voicemails():
        t = datetime.fromtimestamp(v.created_at).strftime("%H:%M")
        print(f"#{v.id} {t} {v.label}: {v.question}")


def cmd_hook(a) -> None:
    from . import hooks
    sys.exit(hooks.run(a.event))


def cmd_daemon(a) -> None:
    from . import daemon
    daemon.run()


def cmd_mcp(a) -> None:
    from . import mcp_server
    mcp_server.run()


def cmd_secret(a) -> None:
    print(keychain.get_or_create(a.name))


def cmd_smb(a) -> None:
    import getpass
    import json as _json
    from . import smb
    if a.action == "add":
        if not (a.name and a.address):
            sys.exit("usage: phone smb add NAME //server/share[/folder] -u USER [-d DOMAIN]")
        if a.password_stdin:
            password = sys.stdin.readline().rstrip("\n")
        else:
            password = getpass.getpass(f"Password for {a.user or 'guest'} on {a.address}: ")
        s = smb.add(a.name, a.address, a.user or "", password, a.domain or "", a.port)
        print(f"saved {s.name}: {s.address}")
        try:
            print(smb.test(s.name))
        except Exception as e:
            print(f"but the connection failed: {e.__class__.__name__}: {e}")
            sys.exit(1)
    elif a.action == "list":
        for n, s in sorted(smb.shares().items()):
            print(f"{n:16} {s.address}" + (f"  (user {s.domain + chr(92) if s.domain else ''}{s.username})" if s.username else ""))
    elif a.action == "test":
        print(smb.test(a.name))
    elif a.action == "rm":
        print("removed" if smb.remove(a.name) else f"no share named {a.name}")
    elif a.action == "ls":
        for e in smb.listdir(a.name, a.address or ""):
            print(f"{'d' if e['dir'] else '-'} {e['modified']} {e['size'] or '':>10} {e['name']}")
    elif a.action == "pull":
        print(_json.dumps(smb.pull(a.name, a.address or ""), indent=1))
    elif a.action == "push":
        print(_json.dumps(smb.push(a.name, a.address or "", force=a.force, delete=a.delete), indent=1, ensure_ascii=False))


def cmd_hold_music(a) -> None:
    from . import hold
    if a.reset:
        hold.reset()
        print("hold music: built-in tune")
    elif a.file or a.volume is not None:
        lufs = a.volume if a.volume is not None else hold.HOLD_LUFS
        print(hold.use_file(Path(a.file).expanduser() if a.file else None, lufs), f"({lufs} LUFS)")
    else:
        print(hold.generate(a.prompt or hold.DEFAULT_PROMPT, a.seconds))


def cmd_push(a) -> None:
    from . import push
    if a.action == "test":
        print("sent" if push.send("Claude Phone", "Test push: missed calls will show up here.") else "failed (see phone.log)")
        return
    t = push.create_topic()
    print(f"In the ntfy app, subscribe to this topic on {config.load().ntfy_server}:\n\n  {t}\n\n"
          "Treat it like a password. Then run: phone push test")


def cmd_safe_code(a) -> None:
    from . import safe
    try:
        safe.set_next_code(a.code)
    except ValueError as e:
        raise SystemExit(f"code must be {e}")
    print(f"The next Crack the Safe game uses {a.code}. Games after it are random again.")


def cmd_meeting_test(a) -> None:
    req = urllib.request.Request(f"{config.load().daemon_url}/meeting-test", data=b"{}", method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        print(json.loads(r.read()))


def cmd_lights(a) -> None:
    text = "lights " + " ".join(a.words)  # `phone lights on` reads as "lights on"
    req = urllib.request.Request(f"{config.load().daemon_url}/lights", data=json.dumps({"text": text}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(json.loads(r.read()))
    except urllib.error.HTTPError as e:
        raise SystemExit(json.loads(e.read()).get("error"))


def cmd_meetings(a) -> None:
    from datetime import datetime, timedelta
    from . import diary
    s = config.load()
    if not diary.access():
        print("Meeting alerts need the macOS Calendar app; they aren't available on Linux.")
        return
    print("calendars:", ", ".join(diary.calendars()))
    print("used:", ", ".join(s.meeting_calendars) or "all")
    now = datetime.now().astimezone()
    for m in diary.meetings(now, now + timedelta(days=2), s.meeting_calendars or None):
        title, text = diary.summary(m)
        print(f"{m.start:%a} {title} ({text.replace(chr(10), '; ')})")


def cmd_say(a) -> None:
    from . import tts
    print(tts.render(a.text))


# --- settings from the command line (config.toml keeps its comments) ---

CODECS = {"g722": "g722,ulaw,alaw", "opus": "opus", "ulaw": "ulaw", "alaw": "alaw", "g711": "ulaw,alaw"}


def apply_changes(keys: set[str]) -> None:
    """Make changed settings take effect: Asterisk config, the whisper service, then the daemon."""
    s = config.load()
    if keys & conftool.ASTERISK_KEYS:
        render_asterisk_config()
        if _asterisk_up():
            asterisk_rx("module reload res_pjsip.so")
            asterisk_rx("dialplan reload")
            print("asterisk: config reloaded")
    if keys & conftool.WHISPER_KEYS:
        ensure_model()
        if _managed("whisper"):
            write_unit("whisper", SERVICES["whisper"](s))
            _systemctl("daemon-reload")
            r = _systemctl("restart", _unit("whisper"))
            print(f"whisper: {'restarted' if r.returncode == 0 else 'FAILED ' + r.stderr.strip()}")
    if keys & conftool.POCKET_KEYS:
        sync_pocket()
    if _managed("daemon"):
        r = _systemctl("restart", _unit("daemon"))
        print(f"daemon: {'restarted' if r.returncode == 0 else 'FAILED ' + r.stderr.strip()}")


def _asterisk_up() -> bool:
    return bool(_pid("asterisk") or (_managed("asterisk") and _agent_pid("asterisk")))


def _set(pairs: dict, apply: bool = True) -> None:
    for k, v in pairs.items():
        conftool.set_key(k, v)
        print(f"{k} = {conftool.toml_value(v)}")
    if apply:
        apply_changes(set(pairs))


def cmd_config(a) -> None:
    if a.action in (None, "apply"):
        render_asterisk_config()
        if a.action == "apply":
            apply_changes(conftool.ASTERISK_KEYS | conftool.WHISPER_KEYS | conftool.POCKET_KEYS)
        return
    if a.action == "show":
        s, mine = config.load(), conftool.explicit()
        for k in sorted(conftool.types()):
            if a.key and a.key not in k:
                continue
            mark = "*" if k in mine else " "
            print(f"{mark} {k:22} {conftool.shown(k, getattr(s, k))}")
        print(f"\n* = set in {config.CONFIG_FILE}; the rest are defaults")
    elif a.action == "get":
        if not a.key:
            raise SystemExit("phone config get KEY")
        conftool.parse(a.key, "0" if conftool.types().get(a.key) in (int, float) else "x")  # unknown key -> error
        print(conftool.shown(a.key, getattr(config.load(), a.key)))
    elif a.action == "set":
        if not a.key or a.value is None:
            raise SystemExit("phone config set KEY VALUE   (lists: a,b,c)")
        _set({a.key: conftool.parse(a.key, a.value)}, apply=not a.no_apply)
    elif a.action == "unset":
        if not a.key:
            raise SystemExit("phone config unset KEY")
        print(f"{a.key}: back to its default" if conftool.unset_key(a.key) else f"{a.key} wasn't set")
        if not a.no_apply:
            apply_changes({a.key})
    elif a.action == "edit":
        editor = os.environ.get("EDITOR") or shutil.which("nano") or "vi"
        subprocess.call([editor, str(config.CONFIG_FILE)])
        apply_changes(conftool.ASTERISK_KEYS | conftool.WHISPER_KEYS | conftool.POCKET_KEYS)
    elif a.action == "path":
        print(config.CONFIG_FILE)


def cmd_codec(a) -> None:
    if not a.codec:
        s = config.load()
        print(f"codecs = {s.codecs}")
        print("choices: " + ", ".join(CODECS) + "  (or a list: g722,opus)")
        return
    want = CODECS.get(a.codec.lower(), a.codec.lower().replace(" ", ""))
    if "opus" in want.split(",") and _asterisk_up() and "codec_opus" not in asterisk_rx("module show like codec_opus"):
        raise SystemExit("codec_opus isn't loaded in Asterisk (scripts/build-asterisk.sh installs it)")
    _set({"codecs": want})
    print("set the phone to offer it too (Grandstream: Account > Audio Settings > Preferred Vocoder)")


def cmd_whisper(a) -> None:
    s = config.load()
    pairs = {}
    if a.model:
        name = a.model if a.model.endswith(".bin") else f"ggml-{a.model.removeprefix('ggml-')}.bin"
        pairs["whisper_model"] = name
    if a.beam is not None:
        pairs["whisper_beam"] = a.beam
    if a.threads is not None:
        pairs["whisper_threads"] = a.threads
    if not pairs:
        have = sorted(p.name for p in config.MODELS.glob("ggml-*.bin"))
        print(f"model   {s.whisper_model}\nbeam    {s.whisper_beam}\nthreads {s.whisper_threads}\n"
              f"language {s.whisper_language}\ndownloaded: {', '.join(have) or 'none'}\n"
              "e.g. phone whisper base-q8_0 | small-q8_0 | large-v3-turbo-q5_0   (downloads when needed)")
        return
    _set(pairs)


# who -> (provider setting, voice setting). Claude's Piper and Pocket voices are kept apart, so switching back
# and forth keeps both.
VOICE_KEYS = {"claude": ("tts_provider", "piper_voice"), "operator": ("operator_provider", "operator_voice"),
              "secretaire": ("operator_provider", "operator_voice"), "whisper": ("whisper_provider", "whisper_voice")}
POCKET_VOICES = ("estelle (French), alba, marius, javert, jean, fantine, cosette, eponine, azelma, anna, vera, "
                 "charles, paul, george, mary, jane, michael, eve; an audio file to clone (/path/voice.wav) needs "
                 "the terms accepted at huggingface.co/kyutai/pocket-tts and `hf auth login`")


def _voice_of(s, who: str) -> tuple[str, str]:
    pk, vk = VOICE_KEYS[who]
    provider = getattr(s, pk)
    if provider == "pocket":
        return provider, tts.pocket_voice(None if who == "claude" else getattr(s, vk), s)
    return provider, getattr(s, vk)


def cmd_voice(a) -> None:
    s = config.load()
    if not a.who:
        for who in ("claude", "operator", "whisper"):
            provider, voice = _voice_of(s, who)
            print(f"{who:9} {provider:7} {voice}")
        print("\nphone voice claude pocket [VOICE]   Kyutai Pocket TTS (installed on first use, ~1.2 GB)\n"
              f"   voices: {POCKET_VOICES}\n"
              "phone voice claude piper [VOICE]    Piper, e.g. fr_FR-upmc-medium:pierre "
              "(huggingface.co/rhasspy/piper-voices)\n"
              "same for operator and whisper")
        return
    if a.who not in VOICE_KEYS:
        raise SystemExit("who: claude, operator or whisper")
    args = [x for x in (a.voice, a.name) if x]
    provider = args.pop(0) if args and args[0] in ("piper", "pocket") else None
    voice = args[0] if args else None
    if not provider and not voice:
        print(" ".join(_voice_of(s, a.who)))
        return
    pk, vk = VOICE_KEYS[a.who]
    if not provider:  # a bare voice name: Piper's look like fr_FR-siwis-medium, anything else stays with the provider
        provider = "piper" if tts.PIPER_NAME.match(voice.partition(":")[0]) else getattr(s, pk)
        if provider not in ("piper", "pocket"):
            provider = "piper"
    if provider == "pocket":
        ensure_pocket()
    pairs = {pk: provider}
    if voice:
        pairs["pocket_voice" if provider == "pocket" and a.who == "claude" else vk] = voice
    _set(pairs, apply=False)
    if provider == "piper" and not voice and a.who != "claude" and not tts.PIPER_NAME.match(
            str(getattr(s, vk)).partition(":")[0]):
        conftool.unset_key(vk)  # a Pocket voice left in operator_voice: back to the language's Piper voice
    apply_changes(set(pairs))
    s = config.load()
    who_voice = tts.voice_for(None) if a.who == "claude" else (getattr(s, pk), getattr(s, vk))
    print(tts.render("Voilà ma nouvelle voix." if s.language == "fr" else "This is my new voice.", voice=who_voice))


def cmd_logs(a) -> None:
    logs = config.HOME / "logs"
    files = {"daemon": logs / "phone.log", "asterisk": logs / "asterisk" / "messages.log",
             "whisper": logs / "whisper.out", "pocket": logs / "pocket.out"}
    if a.service == "whisper" and _managed("whisper"):
        os.execvp("journalctl", ["journalctl", "--user", "-u", _unit("whisper"), "-n", str(a.lines)]
                  + (["-f"] if a.follow else ["--no-pager"]))
    os.execvp("tail", ["tail", "-n", str(a.lines)] + (["-F"] if a.follow else []) + [str(files[a.service])])


def cmd_attach(a) -> None:
    if not shutil.which("tmux"):
        raise SystemExit("tmux isn't installed")
    names = subprocess.run(["tmux", "ls", "-F", "#{session_name}"], capture_output=True, text=True).stdout.split()
    if not names:
        raise SystemExit("no tmux session: start one with  tmux new -s claude  then run claude in it")
    target = a.name or ("claude" if "claude" in names else names[0])
    os.execvp("tmux", ["tmux", "attach", "-t", target])


def cmd_link(a) -> None:
    """Put `phone` on the PATH of every shell (a link in /usr/local/bin, or ~/.local/bin without sudo)."""
    exe = Path(sys.argv[0]).resolve()
    if not exe.name.startswith("phone"):
        exe = Path(sys.executable).parent / "phone"
    for d in (Path("/usr/local/bin"), Path.home() / ".local" / "bin"):
        link = d / "phone"
        try:
            if d == Path("/usr/local/bin") and not os.access(d, os.W_OK):
                r = subprocess.run(["sudo", "-n", "ln", "-sf", str(exe), str(link)], capture_output=True, text=True)
                if r.returncode:
                    continue
            else:
                d.mkdir(parents=True, exist_ok=True)
                link.unlink(missing_ok=True)
                link.symlink_to(exe)
            print(f"{link} -> {exe}")
            return
        except OSError:
            continue
    raise SystemExit("couldn't write /usr/local/bin or ~/.local/bin")


# --- the command line ---

HELP_FR = """\
Ligne téléphonique entre toi et tes sessions Claude Code.

Services
  status                       état des services, du téléphone et des postes
  up | down | restart [svc]    démarrer, arrêter, redémarrer (asterisk, whisper, pocket, daemon)
  install-services             installer/mettre à jour les services systemd
  logs [svc] [-f]              journaux (daemon par défaut ; -f pour suivre)

Réglages
  config show [mot]            tous les réglages (* = changés dans config.toml)
  config get|set|unset CLÉ [VALEUR]   lire, changer, remettre par défaut (appliqué tout de suite)
  config edit                  ouvrir config.toml dans l'éditeur, puis appliquer
  codec [g722|opus|ulaw|…]     codec imposé au téléphone (sans argument : l'actuel)
  whisper [modèle] [--beam N]  modèle de reconnaissance vocale (base-q8_0, small-q8_0, …)
  voice [claude|operator|whisper] [piper|pocket] [VOIX]   voix (Piper, ou Pocket TTS de Kyutai)
  hold-music --file F | --volume -30 | --reset   musique d'attente (volume en LUFS, défaut -27)

Partages SMB (dossiers sur d'autres machines, pour Claude)
  smb add NOM //serveur/partage[/dossier] -u USER [-d DOMAINE]   (demande le mot de passe)
  smb list | test NOM | rm NOM | ls NOM [dossier]
  smb pull NOM [dossier] | push NOM [dossier] [--force] [--delete]

Sessions et appels
  list                         sessions Claude en ligne et leurs postes
  attach [session]             rejoindre Claude dans tmux (Ctrl-b d pour ressortir)
  vm                           questions laissées en messagerie
  say "texte"                  faire parler la voix (fichier son)
  safe-code CODE               code du prochain coffre-fort (démo)

Divers
  link                         rendre « phone » disponible partout (PATH)
  secret sip|ari               mot de passe SIP / ARI
  push [setup|test]            notifications d'appels manqués (ntfy)
  lights …  meetings  meeting-test

« phone COMMANDE -h » détaille une commande.
"""

HELP_EN = """\
A phone line between you and your Claude Code sessions.

Services:  status, up|down|restart [svc], install-services, logs [svc] [-f]
Settings:  config show|get|set|unset|edit, codec [g722|opus|...], whisper [model] [--beam N],
           voice [claude|operator|whisper] [piper|pocket] [VOICE], hold-music
SMB:       smb add NAME //server/share[/folder] -u USER, smb list|test|rm|ls|pull|push
Sessions:  list, attach [session], vm, say TEXT, safe-code CODE
Other:     link, secret sip|ari, push, lights, meetings, meeting-test

"phone COMMAND -h" for details.
"""


def main() -> None:
    try:
        fr = config.load().language == "fr"
    except Exception:
        fr = False
    p = argparse.ArgumentParser(prog="phone", description=HELP_FR if fr else HELP_EN,
                                formatter_class=argparse.RawDescriptionHelpFormatter, usage="phone COMMANDE ...")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMANDE" if fr else "COMMAND", title=None)
    hidden = None  # each command is described in the grouped help above, not listed again

    def add(name, fn, help=None, **kw):
        sp = sub.add_parser(name, help=help, **kw)
        sp.set_defaults(fn=fn)
        return sp

    for name, fn in (("up", cmd_up), ("down", cmd_down), ("restart", cmd_restart)):
        add(name, fn, hidden).add_argument("only", nargs="?", choices=list(SERVICES))
    add("status", cmd_status, hidden)
    add("install-services", cmd_install_services, hidden)
    add("uninstall-services", cmd_uninstall_services, hidden)
    sp = add("logs", cmd_logs, hidden)
    sp.add_argument("service", nargs="?", choices=list(SERVICES), default="daemon")
    sp.add_argument("-f", "--follow", action="store_true")
    sp.add_argument("-n", "--lines", type=int, default=50)

    sp = add("config", cmd_config, hidden, description="phone config show|get|set|unset|edit|apply|path")
    sp.add_argument("action", nargs="?", choices=["show", "get", "set", "unset", "edit", "apply", "path"])
    sp.add_argument("key", nargs="?")
    sp.add_argument("value", nargs="?")
    sp.add_argument("--no-apply", action="store_true", help="only write config.toml")
    add("codec", cmd_codec, hidden).add_argument("codec", nargs="?")
    sp = add("whisper", cmd_whisper, hidden)
    sp.add_argument("model", nargs="?")
    sp.add_argument("--beam", type=int)
    sp.add_argument("--threads", type=int)
    sp = add("voice", cmd_voice, hidden, description="phone voice [claude|operator|whisper] [piper|pocket] [VOICE]")
    sp.add_argument("who", nargs="?")
    sp.add_argument("voice", nargs="?")
    sp.add_argument("name", nargs="?")
    sp = add("hold-music", cmd_hold_music, hidden)
    sp.add_argument("prompt", nargs="?")
    sp.add_argument("--seconds", type=int, default=60)
    sp.add_argument("--file", help="any audio file ffmpeg reads (wav, mp3, ...)")
    sp.add_argument("--reset", action="store_true")
    sp.add_argument("--volume", type=float, help="loudness in LUFS, default -27; -30 is quieter, -24 louder")

    sp = add("smb", cmd_smb, hidden,
             description="phone smb add NAME //server/share[/folder] -u USER  (asks for the password)")
    sp.add_argument("action", choices=["add", "list", "test", "rm", "ls", "pull", "push"])
    sp.add_argument("name", nargs="?")
    sp.add_argument("address", nargs="?", help="add: //server/share[/folder]; ls/pull/push: folder inside the share")
    sp.add_argument("-u", "--user")
    sp.add_argument("-d", "--domain")
    sp.add_argument("--port", type=int, default=445)
    sp.add_argument("--password-stdin", action="store_true", help="read the password from stdin instead of asking")
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--delete", action="store_true")

    add("list", cmd_list, hidden)
    add("attach", cmd_attach, hidden).add_argument("name", nargs="?")
    add("vm", cmd_vm, hidden)
    add("say", cmd_say, hidden).add_argument("text")
    add("safe-code", cmd_safe_code, hidden).add_argument("code")

    add("link", cmd_link, hidden)
    add("secret", cmd_secret, hidden).add_argument("name", choices=["sip", "ari"])
    add("push", cmd_push, hidden).add_argument("action", nargs="?", choices=["setup", "test"], default="setup")
    add("lights", cmd_lights, hidden).add_argument("words", nargs="+")
    add("meetings", cmd_meetings, hidden)
    add("meeting-test", cmd_meeting_test, hidden)
    # Run by Claude Code and systemd, not by hand.
    add("hook", cmd_hook, hidden).add_argument("event", choices=["session-start", "session-end", "prompt", "stop"])
    add("daemon", cmd_daemon, hidden)
    add("mcp", cmd_mcp, hidden)

    if sys.argv[1:] in ([], ["-h"], ["--help"], ["help"], ["aide"]):
        print(f"usage: {p.usage}\n\n{p.description}")  # the grouped help, not argparse's flat list
        return
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
