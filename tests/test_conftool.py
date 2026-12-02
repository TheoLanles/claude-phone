"""phone config set/unset edit config.toml in place."""

import pytest

from claude_phone import config, conftool


@pytest.fixture
def toml():
    config.CONFIG_FILE.write_text(
        '# my phone\nowner_name = "Théo"\nlanguage = "fr"   # français\n\n[corrections]\n"tout doux" = "todo"\n',
        encoding="utf-8")
    yield config.CONFIG_FILE
    config.CONFIG_FILE.unlink(missing_ok=True)


def test_set_replaces_or_adds_top_level_keys(toml):
    conftool.set_key("codecs", conftool.parse("codecs", "opus"))
    conftool.set_key("language", "fr")
    conftool.set_key("whisper_beam", conftool.parse("whisper_beam", "3"))
    conftool.set_key("live_calls", conftool.parse("live_calls", "non"))
    conftool.set_key("whisper_words", conftool.parse("whisper_words", "Proxmox, Laters"))
    text = toml.read_text(encoding="utf-8")
    assert text.startswith("# my phone\n") and 'language = "fr"  # français' in text
    s = config.load()
    assert (s.codecs, s.whisper_beam, s.live_calls, s.whisper_words) == ("opus", 3, False, ["Proxmox", "Laters"])
    assert s.corrections == {"tout doux": "todo"}
    assert text.index("codecs") < text.index("[corrections]")


def test_unset_and_bad_values(toml):
    assert conftool.unset_key("language") and not conftool.unset_key("language")
    assert config.load().language == "en"
    with pytest.raises(SystemExit):
        conftool.parse("nope", "1")
    with pytest.raises(SystemExit):
        conftool.parse("corrections", "x")
    with pytest.raises(SystemExit):
        conftool.parse("live_calls", "maybe")
