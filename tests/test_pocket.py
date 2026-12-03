"""Pocket TTS: settings, the request to its server, the fallback to Piper, and its service."""

import shutil
from pathlib import Path

import pytest

from claude_phone import cli, config, tts


@pytest.fixture
def toml():
    def write(text: str) -> None:
        config.CONFIG_FILE.write_text(text, encoding="utf-8")
    yield write
    config.CONFIG_FILE.unlink(missing_ok=True)
    shutil.rmtree(config.SOUNDS / "tts", ignore_errors=True)


def test_french_defaults_and_voice_names(toml):
    toml('language = "fr"\ntts_provider = "pocket"\n')
    s = config.load()
    assert (s.pocket_language, s.pocket_voice) == ("french", "estelle")
    assert tts.pocket_voice(None, s) == "estelle"
    assert tts.pocket_voice("fr_FR-siwis-medium", s) == "estelle"  # a Piper name left in operator_voice
    assert tts.pocket_voice("marius", s) == "marius"
    assert tts.pocket_used(s) and tts.pieces("Oui. " * 30, None) == tts.paced("Oui. " * 30)


def test_piper_by_default(toml):
    toml('language = "fr"\n')
    s = config.load()
    assert not tts.pocket_used(s) and tts.pieces("Oui. " * 30, None) == tts.sentences("Oui. " * 30)
    toml('language = "fr"\n[repo_voices.api]\nprovider = "pocket"\n')
    assert tts.pocket_used(config.load())


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_request_to_the_server(toml, monkeypatch):
    toml('language = "fr"\nowner_name = "Théo"\ntts_provider = "pocket"\n')
    sent = []

    def urlopen(req, timeout=None):
        sent.append((req.full_url, req.data))
        return FakeResponse(b"RIFFfake")
    monkeypatch.setattr(tts.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(tts, "_to_wav16", lambda src, dst: shutil.copy(src, dst))
    out = Path(config.HOME / "p.wav16")
    tts.PROVIDERS["pocket"].render("Salut Theo.", None, out)
    url, body = sent[-1]
    assert url == "http://127.0.0.1:8912/tts"
    assert "Salut Théo.".encode() in body and b"voice_url" not in body  # the server's own voice: precomputed
    assert out.read_bytes() == b"RIFFfake"
    tts.PROVIDERS["pocket"].render("Bonjour.", "marius", out)
    assert b'name="voice_url"\r\n\r\nmarius' in sent[-1][1]


def test_falls_back_to_piper_without_caching_it_as_pocket(toml, monkeypatch):
    toml('language = "fr"\ntts_provider = "pocket"\noperator_provider = "pocket"\n')
    rendered = []

    def down(text, voice, out):
        raise OSError("connection refused")

    def piper(text, voice, out):
        rendered.append(voice)
        out.write_bytes(b"piper")
    monkeypatch.setattr(tts.PROVIDERS["pocket"], "render", down)
    monkeypatch.setattr(tts.PROVIDERS["piper"], "render", piper)
    a = tts.render("Envoyé.")
    assert rendered == ["fr_FR-upmc-medium:pierre"] and Path(a.removeprefix("sound:") + ".wav16").read_bytes() == b"piper"
    tts.op("Autre chose ?")  # the operator keeps its own Piper voice when Pocket is down
    assert rendered[-1] == "fr_FR-siwis-medium"
    monkeypatch.setattr(tts.PROVIDERS["pocket"], "render", lambda text, voice, out: out.write_bytes(b"pocket"))
    b = tts.render("Envoyé.")
    assert b != a and Path(b.removeprefix("sound:") + ".wav16").read_bytes() == b"pocket"


def test_service_only_while_used_and_installed(toml, monkeypatch):
    toml('language = "fr"\n')
    assert "pocket" not in cli.services()
    toml('language = "fr"\ntts_provider = "pocket"\n')
    assert "pocket" not in cli.services()  # not installed yet
    monkeypatch.setattr(cli, "pocket_bin", lambda: Path(__file__))
    assert cli.services() == ["asterisk", "whisper", "pocket", "daemon"]
    argv = cli.SERVICES["pocket"](config.load())
    assert argv[1:] == ["serve", "--host", "127.0.0.1", "--port", "8912", "--language", "french",
                        "--default-voice", "estelle"]


def test_project_phrases_are_rendered_ahead(toml, monkeypatch):
    from claude_phone import registry
    toml('language = "fr"\n')
    said = []
    monkeypatch.setattr(tts, "render", lambda text, repo=None, voice=None: said.append((text, voice)) or "sound:x")
    registry.register("s1", "lemon-stand", "main", None, "/r", "tab")
    assert tts.prerender_projects() == 2  # the session, and its project for when it is offline
    assert ("Tu es en ligne avec lemon stand, main.", None) in said
    assert ("Je vous passe lemon stand, main. Ne quittez pas.", tts.operator_voice()) in said
    assert ("Tu as 2 questions en attente.", None) in said


def test_paced_pieces_start_short_then_follow_sentences():
    reply = ("C'est fait : le dossier leboncoin-scrapping existe dans le partage, avec le script et son README. "
             "J'ai lancé les tests, ils passent tous, et j'ai poussé la branche main sur le serveur. "
             "Tu veux que j'ouvre une pull request maintenant ?")
    parts = tts.paced(reply)
    assert " ".join(parts) == " ".join(reply.split())  # nothing lost or changed
    assert parts == ["C'est fait : le dossier", "leboncoin-scrapping existe dans le partage, avec le script et son README.",
                     "J'ai lancé les tests, ils passent tous, et j'ai poussé la branche main sur le serveur.",
                     "Tu veux que j'ouvre une pull request maintenant ?"]
    assert tts.paced("Au revoir, Théo !") == ["Au revoir, Théo !"]
    assert tts.paced("Oui, Théo, ça va, je vous entends bien. Le test est réussi.") == [
        "Oui, Théo, ça va, je vous entends bien.", "Le test est réussi."]
    long = "Il reste " + ", ".join(f"le point numéro {i}" for i in range(12)) + "."
    assert all(len(p) <= 140 for p in tts.paced(long)[1:])
