"""Linux fork: tmux injection, file secrets, systemd units, IP detection, Piper voice names."""

import os
import shutil
import subprocess
import time
import uuid

import pytest

from claude_phone import cli, config, inject, keychain, tts
from claude_phone.registry import Session

needs_tmux = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux not installed")


@pytest.fixture
def tmux_pane(tmp_path):
    sock = f"cp-test-{uuid.uuid4().hex[:8]}"
    out = tmp_path / "typed.txt"
    # A pane running `cat` echoes typed lines into a file, standing in for Claude Code's prompt.
    subprocess.run(["tmux", "-L", sock, "new-session", "-d", "-x", "120", "-y", "30",
                    f"cat > {out}"], check=True)
    info = subprocess.run(["tmux", "-L", sock, "display-message", "-p", "#{socket_path},#{pid},0 #{pane_id}"],
                          capture_output=True, text=True, check=True).stdout.split()
    env = {"TMUX": info[0], "TMUX_PANE": info[1]}
    yield sock, env, out
    subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True)


@needs_tmux
def test_tmux_round_trip(tmux_pane, monkeypatch):
    sock, env, out = tmux_pane
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    real = inject._tmux
    monkeypatch.setattr(inject, "_tmux", lambda *a, **kw: real("-L", sock, *a, **kw))
    monkeypatch.setattr(inject.registry, "log_injection", lambda *a: None)
    tid = inject.current_id()
    assert tid and tid.endswith(env["TMUX_PANE"])
    assert tid in inject.live_iterm_ids()
    s = Session(session_id="s", ext=301, repo="r", branch="main", worktree=None, cwd=None, iterm_id=tid,
                status="idle", started_at=0, updated_at=0)
    # The pane runs `cat`, not Claude Code: nothing is typed into a program that isn't Claude.
    assert inject.type_into(s, "ls", "test") == "notrunning"
    shown = real("-L", sock, "display-message", "-p", "-t", env["TMUX_PANE"], "#{pane_current_command}").strip()
    monkeypatch.setattr(inject, "CLAUDE_COMMANDS", {shown})  # stand-in for "claude"
    assert inject.type_into(s, "hello\nfrom the  phone", "test") == "sent"
    for _ in range(30):
        if out.exists() and out.read_text():
            break
        time.sleep(0.1)
    assert out.read_text() == "hello from the phone\n"
    assert "hello from the phone" in inject.read_screen(tid)
    stale = Session(**{**s.__dict__, "iterm_id": "1%999"})
    assert inject.type_into(stale, "x", "test") == "notfound"


def test_no_tmux_env_means_no_id(monkeypatch):
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    assert inject.current_id() is None


def test_secrets_file_is_private(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.delenv("CLAUDE_PHONE_SIP", raising=False)
    a = keychain.get_or_create("sip")
    assert keychain.get_or_create("sip") == a
    assert oct((tmp_path / "secrets.json").stat().st_mode & 0o777) == "0o600"
    monkeypatch.setenv("CLAUDE_PHONE_SIP", "override")
    assert keychain.get("sip") == "override"


def test_systemd_unit(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "UNITS", tmp_path)
    monkeypatch.setattr(config, "LOGS", tmp_path / "logs")
    cli.write_unit("daemon", ["/x/python", "-m", "claude_phone", "daemon", "50%"])
    u = (tmp_path / "claude-phone-daemon.service").read_text()
    assert 'ExecStart="/x/python" "-m" "claude_phone" "daemon" "50%%"' in u
    assert "Restart=always" in u and "After=network-online.target claude-phone-asterisk.service" in u


def test_install_services_restarts_only_changed_units(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "UNITS", tmp_path)
    monkeypatch.setattr(config, "LOGS", tmp_path / "logs")
    for name in ("render_asterisk_config", "ensure_model", "_stop"):
        monkeypatch.setattr(cli, name, lambda *a: None)
    monkeypatch.setattr(cli, "_no_systemd", lambda: None)
    calls = []
    monkeypatch.setattr(cli, "_systemctl", lambda *a: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    argv = {"asterisk": ["/a"], "whisper": ["/w", "-m", "small.bin"], "daemon": ["/d"]}
    monkeypatch.setattr(cli, "SERVICES", {n: (lambda s, n=n: argv[n]) for n in argv})
    cli.cmd_install_services(None)
    assert not [c for c in calls if c[0] == "restart"]  # first install: `enable --now` starts them
    calls.clear()
    argv["whisper"] = ["/w", "-m", "base.bin"]
    cli.cmd_install_services(None)
    assert [c for c in calls if c[0] == "restart"] == [("restart", "claude-phone-whisper.service")]


def test_lan_ip_detection_is_ipv4():
    ip = config.detect_lan_ip()
    assert ip is None or ip.count(".") == 3


def test_piper_ignores_mac_voice_names(monkeypatch):
    seen = []
    monkeypatch.setattr(tts, "_piper", lambda v: seen.append(v) or (_ for _ in ()).throw(RuntimeError("stop")))
    with pytest.raises(RuntimeError):
        tts.PROVIDERS["piper"].render("hi", "Shelley (English (UK))", None)
    with pytest.raises(RuntimeError):
        tts.PROVIDERS["piper"].render("hi", "fr_FR-siwis-medium", None)
    assert seen == [config.load().piper_voice, "fr_FR-siwis-medium"]


def test_piper_speaker_suffix(monkeypatch, tmp_path):
    calls = []

    class Voice:
        class config:
            speaker_id_map = {"jessica": 0, "pierre": 1}

        def synthesize_wav(self, text, w, syn_config=None):
            calls.append(syn_config.speaker_id if syn_config else None)
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)  # so the wave file can close
            raise RuntimeError("stop")
    loaded = []
    monkeypatch.setattr(tts, "_piper", lambda v: loaded.append(v) or Voice())
    for voice in ("fr_FR-upmc-medium:pierre", "fr_FR-upmc-medium:0", "fr_FR-upmc-medium"):
        with pytest.raises(RuntimeError):
            tts.PROVIDERS["piper"].render("salut", voice, tmp_path / "x.wav")
    assert loaded == ["fr_FR-upmc-medium"] * 3 and calls == [1, 0, None]
    with pytest.raises(ValueError, match="jessica, pierre"):
        tts.PROVIDERS["piper"].render("salut", "fr_FR-upmc-medium:bob", tmp_path / "x.wav")



def test_french_y_is_not_read_as_the_letter():
    assert tts.pronounce("Vas-y, essaie. Allez-Y ! Il y a un souci.", "fr_FR-upmc-medium") == \
        "Vas-zi, essaie. Allez-zi ! Il y a un souci."
    assert tts.pronounce("Vas-y", "en_GB-alan-medium") == "Vas-y"
