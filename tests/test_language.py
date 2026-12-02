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
        "fr_FR-tom-medium", "fr_FR-siwis-medium", "fr")
    assert tts.PHRASES["sent"] == "Envoyé."
    assert tts.OPERATOR["greeting"] == "Standard, j'écoute ?"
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
