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

from . import config, keychain, registry, tts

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
    "daemon": lambda s: py_argv("daemon"),
}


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
    after = {"daemon": "claude-phone-asterisk.service claude-phone-whisper.service"}.get(name, "")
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
    changed = set()
    for n in SERVICES:
        _stop(n)  # anything started by hand
        before = _unit_file(n).read_text() if _managed(n) else None
        write_unit(n, SERVICES[n](s))
        if before is not None and before != _unit_file(n).read_text():
            changed.add(n)
    _systemctl("daemon-reload")
    for n in SERVICES:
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
    names = [a.only] if a.only else list(SERVICES)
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
    names = [a.only] if a.only else list(reversed(list(SERVICES)))
    for n in names:
        if _managed(n):
            _systemctl("stop", _unit(n))
            print(f"{n}: stopped (systemd; `phone up` to start)")
            continue
        _stop(n)


def cmd_restart(a) -> None:
    names = [a.only] if a.only else list(SERVICES)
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
    for n in SERVICES:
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
    elif a.file:
        print(hold.use_file(Path(a.file).expanduser()))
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


def main() -> None:
    p = argparse.ArgumentParser(prog="phone")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("up", cmd_up), ("down", cmd_down), ("restart", cmd_restart)):
        sp = sub.add_parser(name)
        sp.add_argument("only", nargs="?", choices=list(SERVICES))
        sp.set_defaults(fn=fn)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("install-services", help="run everything under systemd --user").set_defaults(fn=cmd_install_services)
    sub.add_parser("uninstall-services").set_defaults(fn=cmd_uninstall_services)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    sub.add_parser("vm", help="pending voicemail questions").set_defaults(fn=cmd_vm)
    sp = sub.add_parser("hook")
    sp.add_argument("event", choices=["session-start", "session-end", "prompt", "stop"])
    sp.set_defaults(fn=cmd_hook)
    sub.add_parser("daemon").set_defaults(fn=cmd_daemon)
    sub.add_parser("mcp").set_defaults(fn=cmd_mcp)
    sp = sub.add_parser("secret", help="print (creating if needed) a secret: sip | ari")
    sp.add_argument("name", choices=["sip", "ari"])
    sp.set_defaults(fn=cmd_secret)
    sp = sub.add_parser("hold-music", help="use an audio file as hold music (--file), go back to the built-in "
                                           "tune (--reset), or generate one with ElevenLabs Music")
    sp.add_argument("prompt", nargs="?")
    sp.add_argument("--seconds", type=int, default=60)
    sp.add_argument("--file", help="any audio file ffmpeg reads (wav, mp3, ...)")
    sp.add_argument("--reset", action="store_true")
    sp.set_defaults(fn=cmd_hold_music)
    sp = sub.add_parser("push", help="set up (or test) missed-call pushes to the ntfy app")
    sp.add_argument("action", nargs="?", choices=["setup", "test"], default="setup")
    sp.set_defaults(fn=cmd_push)
    sp = sub.add_parser("smb", help="SMB shares Claude can work on: add, list, test, rm, ls, pull, push",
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
    sp.set_defaults(fn=cmd_smb)
    sp = sub.add_parser("say", help="render text to speech, print the media URI")
    sp.add_argument("text")
    sp.set_defaults(fn=cmd_say)
    sp = sub.add_parser("safe-code", help="fix the code of the next Crack the Safe game (for demos)")
    sp.add_argument("code")
    sp.set_defaults(fn=cmd_safe_code)
    sub.add_parser("meeting-test", help="preview a meeting alert (whisper and screen)").set_defaults(fn=cmd_meeting_test)
    sub.add_parser("meetings", help="upcoming meetings the alerts will use").set_defaults(fn=cmd_meetings)
    sp = sub.add_parser("lights", help="Govee lights: on, off, red, 50 percent, focus, party... or find")
    sp.add_argument("words", nargs="+")
    sp.set_defaults(fn=cmd_lights)
    sub.add_parser("config", help="regenerate Asterisk config").set_defaults(fn=lambda a: render_asterisk_config())
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
