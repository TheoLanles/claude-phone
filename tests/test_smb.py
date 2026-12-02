"""SMB shares, against a fake smbclient that maps \\\\srv\\share\\... onto a local folder."""

import os
from pathlib import Path

import pytest

from claude_phone import keychain, smb


class FakeSmb:
    def __init__(self, root: Path):
        self.root, self.sessions = root, []

    def _p(self, unc: str) -> Path:
        parts = unc.lstrip("\\").split("\\")
        assert parts[:2] == ["srv", "share"], unc
        return self.root.joinpath(*parts[2:])

    def register_session(self, server, username=None, password=None, port=445, connection_timeout=None):
        self.sessions.append((server, username, password))

    def scandir(self, unc):
        return os.scandir(self._p(unc))

    def open_file(self, unc, mode="rb"):
        return open(self._p(unc), mode)

    def stat(self, unc):
        return os.stat(self._p(unc))

    def makedirs(self, unc, exist_ok=False):
        os.makedirs(self._p(unc), exist_ok=exist_ok)

    def remove(self, unc):
        os.remove(self._p(unc))


@pytest.fixture
def remote(tmp_path, monkeypatch):
    root = tmp_path / "remote"
    (root / "site" / "src").mkdir(parents=True)
    (root / "site" / "index.html").write_text("<h1>v1</h1>")
    (root / "site" / "src" / "app.js").write_text("console.log(1)")
    (root / "site" / "node_modules").mkdir()
    (root / "site" / "node_modules" / "big.js").write_text("x")
    fake = FakeSmb(root)
    monkeypatch.setattr(smb, "smbclient", fake)
    smb.add("pc", r"\\srv\share", "theo", "s3cret", domain="HOME")
    yield root, fake
    smb.remove("pc")


def test_addresses():
    assert smb.parse_address("//pc/Projets/site/www") == ("pc", "Projets", "site/www")
    assert smb.parse_address(r"\\pc\Projets") == ("pc", "Projets", "")
    assert smb.parse_address("smb://192.168.1.10/D$/dev") == ("192.168.1.10", "D$", "dev")
    with pytest.raises(ValueError):
        smb.parse_address("//pc")
    with pytest.raises(ValueError):
        smb._rel("site/../../etc")


def test_password_stays_in_secrets(remote):
    root, fake = remote
    assert "s3cret" not in smb._registry().read_text()
    assert keychain.get("smb:pc") == "s3cret"
    smb.listdir("pc")
    assert fake.sessions[-1] == ("srv", "HOME\\theo", "s3cret")


def test_list_read_write(remote):
    root, _ = remote
    names = [e["name"] for e in smb.listdir("pc", "site")]
    assert names[:2] == ["node_modules", "src"] and "index.html" in names
    assert smb.read("pc", "site/index.html") == "<h1>v1</h1>"
    smb.write("pc", "site/new/notes.md", "salut")
    assert (root / "site" / "new" / "notes.md").read_text() == "salut"


def test_pull_edit_push_with_conflict(remote):
    root, _ = remote
    res = smb.pull("pc", "site")
    local = Path(res["local"])
    assert res["files"] == 2 and (local / "src" / "app.js").exists() and not (local / "node_modules").exists()
    assert smb.push("pc", "site")["sent"] == []  # nothing changed

    (local / "index.html").write_text("<h1>v2</h1>")
    (local / "src" / "new.js").write_text("new")
    (local / "src" / "app.js").write_text("mine")
    (root / "site" / "src" / "app.js").write_text("theirs, longer")  # changed on the PC meanwhile
    r = smb.push("pc", "site")
    assert sorted(r["sent"]) == ["site/index.html", "site/src/new.js"] and r["conflicts"] == ["site/src/app.js"]
    assert (root / "site" / "index.html").read_text() == "<h1>v2</h1>"
    assert (root / "site" / "src" / "app.js").read_text() == "theirs, longer"
    assert smb.push("pc", "site", force=True)["sent"] == ["site/src/app.js"]
    assert (root / "site" / "src" / "app.js").read_text() == "mine"

    (local / "index.html").unlink()
    assert smb.push("pc", "site")["deleted_locally_only"] == ["site/index.html"]
    assert (root / "site" / "index.html").exists()
    assert smb.push("pc", "site", delete=True)["deleted"] == ["site/index.html"]
    assert not (root / "site" / "index.html").exists()
