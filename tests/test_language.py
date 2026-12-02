"""language = "fr": French prompts, voices and whisper language unless config.toml sets them."""

import pytest

from claude_phone import config, tts


@pytest.fixture
def toml(monkeypatch):
    def write(text: str) -> None:
        config.CONFIG_FILE.write_text(text, encoding="utf-8")
    yield write
    config.CONFIG_FILE.unlink(missing_ok=True)


def test_english_by_default(toml):
    toml('owner_name = "Sam"\n')
    s = config.load()
    assert (s.language, s.piper_voice, s.whisper_language) == ("en", "en_GB-alan-medium", "en")
    assert tts.PHRASES["sent"] == "Sent." and tts.OPERATOR["else"] == "Anything else?"
    assert tts.plural(2, "session") == "sessions"


def test_french_switches_everything(toml):
    toml('language = "fr"\n')
    s = config.load()
    assert (s.piper_voice, s.operator_voice, s.whisper_language) == (
        "fr_FR-upmc-medium:pierre", "fr_FR-siwis-medium", "fr")
    assert tts.PHRASES["sent"] == "Envoyé."
    assert tts.OPERATOR["greeting"] == "Secrétariat, j'écoute ?"
    assert tts.WORDS["transfer_to"].format(label="api") == "Je te passe api."
    assert set(tts.PHRASES) == set(tts.PHRASES.tables["fr"]) and set(tts.OPERATOR) == set(tts.OPERATOR.tables["fr"])


def test_explicit_settings_win_over_language(toml):
    toml('language = "fr"\npiper_voice = "fr_FR-upmc-medium"\nwhisper_language = "auto"\n')
    s = config.load()
    assert (s.piper_voice, s.whisper_language, s.operator_voice) == ("fr_FR-upmc-medium", "auto", "fr_FR-siwis-medium")


def test_unknown_language_falls_back_to_english(toml):
    toml('language = "de"\n')
    assert config.load().language == "en" and tts.PHRASES["busy"] == "The line's busy."


def test_mcp_tools_ask_for_french(toml, monkeypatch):
    toml('owner_name = "Theo"\nlanguage = "fr"\n')
    from claude_phone import mcp_server
    monkeypatch.setattr(mcp_server, "S", config.load())
    d = mcp_server.describe(mcp_server.call_owner)
    assert "Theo speaks French" in d and "les détails sont sur ton écran" in d
    n = mcp_server.describe(mcp_server.notify_owner)
    assert '"[Au téléphone]" was said by Theo on the phone' in n and "notify_theo" in n
    monkeypatch.setattr(mcp_server, "S", config.load().__class__(owner_name="Sam"))
    assert "French" not in mcp_server.describe(mcp_server.call_owner)


def test_whisper_prompt_is_french_without_english_words(toml):
    from claude_phone import registry, stt
    toml('owner_name = "Theo"\nlanguage = "fr"\n')
    registry.register("s", "todo-app", "main", None, "/r", "tab")
    prompt = stt.vocabulary("lights on, lights off, red")
    assert prompt.startswith("Salut Claude, c'est Theo.") and "todo app" in prompt and "lights" not in prompt


def test_subtitle_credits_are_dropped():
    from claude_phone import stt
    assert stt._CREDITS.sub(" ", "Ça va, Claude ? *Sous-titres par la communauté d'Amara.org*").strip() == "Ça va, Claude ?"
    assert stt._NOISE.match("Sous-titres réalisés par la communauté d'Amara.org")


def test_line_names_and_grandstream_phonebook(toml):
    from claude_phone import daemon, registry
    toml('language = "fr"\n')
    s = config.load()
    registry.register("s", "todo", "main", None, "/r", "tab")
    assert daemon.line_name("0", s) == "Secrétaire"
    assert daemon.line_name("500", s) == "Messagerie"
    assert daemon.line_name("301", s) == "todo/main"
    assert daemon.line_name("302", s) is None
    xml = daemon.grandstream_xml(registry.all_sessions(), s)
    assert "<FirstName>Secrétaire</FirstName>" in xml and "<phonenumber>0</phonenumber>" in xml
    assert "<FirstName>todo/main</FirstName>" in xml


def test_short_clips_get_a_small_audio_context(tmp_path):
    import array
    import wave
    from claude_phone import stt
    assert (stt.audio_ctx(3), stt.audio_ctx(12), stt.audio_ctx(40)) == (512, 768, 0)
    rate = 16000
    loud = array.array("h", [3000, -3000] * (rate // 2))  # 1 s of speech-level signal
    quiet = array.array("h", [0] * (rate * 4))  # 4 s of silence
    f = tmp_path / "x.wav16"
    with wave.open(str(f), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes((quiet + loud + quiet).tobytes())
    audio, seconds, voiced = stt.trimmed(f)
    assert 1.4 < seconds < 1.8 and 0.9 < voiced < 1.1 and audio[:4] == b"RIFF"



def test_accented_owner_name(toml):
    toml('owner_name = "Théo"\nlanguage = "fr"\n')
    s = config.load()
    assert s.owner_slug == "theo"  # tools stay call_theo / notify_theo
    assert tts.pronounce("Salut Theo, c'est fait. THEO ?", "fr_FR-upmc-medium") == "Salut Théo, c'est fait. Théo ?"
    assert tts.pronounce("Theodore", "fr_FR-upmc-medium") == "Theodore"


def test_english_words_in_french_speech(toml):
    from claude_phone import stt
    toml('language = "fr"\n[corrections]\n"laterre" = "Laters"\n')
    fix = stt.corrected
    assert fix("Ajoute ça à la tout doux de la ouèbe app.") == "Ajoute ça à la todo de la web app."
    assert fix("Préviens la time et fais une poule request.") == "Préviens la team et fais une pull request."
    assert fix("Ouvre Laterre.") == "Ouvre Laters."
    assert fix("Salut coud, tu es là ? Merci clode.") == "Salut Claude, tu es là ? Merci Claude."
    assert fix("Déploie sur le cloud, il coude.") == "Déploie sur le cloud, il coude."
    assert fix("Fais un commis et un pouche du frontant et du baccaine.") == \
        "Fais un commit et un push du frontend et du backend."
    assert fix("Le buid, puis le de poids.") == "Le build, puis le deploy."
    assert fix("Il est temps, c'est le comité du time code.") == "Il est temps, c'est le comité du time code."
    assert "web app" in stt.vocabulary() and "pull request" in stt.vocabulary()
