"""Windows/Samba shares, for Claude to work on folders that live on another machine.

The container can't mount SMB (unprivileged LXC, no FUSE), so this speaks SMB itself (smbprotocol):
- `phone smb add` saves a share under a name; its password goes to secrets.json, never to Claude.
- Claude lists, reads and writes single files in place, or pulls a folder to a local copy
  (~/.claude-phone/smb/<name>/...), works on it with its usual tools, and pushes the changes back.
  A push skips any file that changed on the share since the pull, unless forced.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from . import config, keychain

try:  # imported lazily by tests that swap in a fake
    import smbclient
except ImportError:  # pragma: no cover - only without the dependency installed
    smbclient = None

SKIP_DIRS = {"node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".cache"}
MAX_PULL_FILES = 20000
MAX_PULL_BYTES = 2 * 1024**3
MAX_READ = 200_000
MANIFEST = ".smb-pull.json"


@dataclass
class Share:
    name: str
    server: str
    share: str
    path: str = ""  # folder inside the share, '/'-separated, may be empty
    username: str = ""
    domain: str = ""
    port: int = 445

    @property
    def unc(self) -> str:
        return "\\\\" + "\\".join(p for p in (self.server, self.share, *self.path.split("/")) if p)

    @property
    def address(self) -> str:
        return "//" + "/".join(p for p in (self.server, self.share, self.path) if p)


def _registry() -> Path:
    return config.HOME / "smb-shares.json"


def local_root(name: str) -> Path:
    return config.HOME / "smb" / name


def parse_address(address: str) -> tuple[str, str, str]:
    """'//pc/Projets/site', '\\\\pc\\Projets\\site' or 'smb://pc/Projets/site' -> ('pc', 'Projets', 'site')."""
    a = re.sub(r"^smb:", "", address.strip(), flags=re.I).replace("\\", "/").strip("/")
    parts = [p for p in a.split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"expected //server/share[/folder], got {address!r}")
    return parts[0], parts[1], "/".join(parts[2:])


def valid_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,40}", name):
        raise ValueError("share name: letters, digits, '-', '_' or '.', up to 41 characters")
    return name


def shares() -> dict[str, Share]:
    try:
        data = json.loads(_registry().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: Share(**v) for k, v in data.items()}


def _save(all_shares: dict[str, Share]) -> None:
    f = _registry()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump({k: asdict(v) for k, v in all_shares.items()}, out, indent=1)
    os.replace(tmp, f)


def add(name: str, address: str, username: str, password: str, domain: str = "", port: int = 445) -> Share:
    server, share, path = parse_address(address)
    s = Share(valid_name(name), server, share, path, username, domain, port)
    all_shares = shares()
    all_shares[name] = s
    _save(all_shares)
    keychain.put(f"smb:{name}", password)
    return s


def remove(name: str) -> bool:
    all_shares = shares()
    if all_shares.pop(name, None) is None:
        return False
    _save(all_shares)
    keychain.put(f"smb:{name}", "")
    return True


def get(name: str) -> Share:
    s = shares().get(name)
    if not s:
        known = ", ".join(sorted(shares())) or "none (phone smb add)"
        raise KeyError(f"no share named {name!r}; known: {known}")
    return s


def _connect(s: Share) -> None:
    if smbclient is None:
        raise RuntimeError("smbprotocol isn't installed: .venv/bin/pip install smbprotocol")
    user = f"{s.domain}\\{s.username}" if s.domain and s.username else s.username
    smbclient.register_session(s.server, username=user or None, password=keychain.get(f"smb:{s.name}") or None,
                               port=s.port, connection_timeout=10)


def _rel(path: str) -> str:
    """A path inside the share's folder, '/'-separated, without '..'."""
    p = PurePosixPath("/" + (path or "").replace("\\", "/"))
    parts = [x for x in p.parts[1:] if x not in ("", ".")]
    if ".." in parts:
        raise ValueError("'..' isn't allowed: paths stay inside the share's folder")
    return "/".join(parts)


def _remote(s: Share, rel: str) -> str:
    return s.unc + ("\\" + rel.replace("/", "\\") if rel else "")


def test(name: str) -> str:
    s = get(name)
    _connect(s)
    n = sum(1 for _ in smbclient.scandir(s.unc))
    return f"{s.address}: connected, {n} entries"


def listdir(name: str, path: str = "") -> list[dict]:
    s = get(name)
    _connect(s)
    out = []
    for e in smbclient.scandir(_remote(s, _rel(path))):
        st = e.stat()
        out.append({"name": e.name, "dir": e.is_dir(), "size": None if e.is_dir() else st.st_size,
                    "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))})
    return sorted(out, key=lambda x: (not x["dir"], x["name"].lower()))


def read(name: str, path: str) -> str:
    s = get(name)
    _connect(s)
    with smbclient.open_file(_remote(s, _rel(path)), mode="rb") as f:
        data = f.read(MAX_READ + 1)
    text = data[:MAX_READ].decode("utf-8", errors="replace")
    return text + ("\n[... truncated: pull the folder to work on the whole file]" if len(data) > MAX_READ else "")


def write(name: str, path: str, content: str) -> str:
    s = get(name)
    rel = _rel(path)
    if not rel:
        raise ValueError("give a file path")
    _connect(s)
    parent = rel.rpartition("/")[0]
    if parent:
        smbclient.makedirs(_remote(s, parent), exist_ok=True)
    data = content.encode("utf-8")
    with smbclient.open_file(_remote(s, rel), mode="wb") as f:
        f.write(data)
    return f"wrote {len(data)} bytes to {s.address}/{rel}"


def _walk(s: Share, rel: str):
    """(relative path, size, mtime) of every file under rel, skipping SKIP_DIRS."""
    for e in smbclient.scandir(_remote(s, rel)):
        child = f"{rel}/{e.name}" if rel else e.name
        if e.is_dir():
            if e.name not in SKIP_DIRS:
                yield from _walk(s, child)
        else:
            st = e.stat()
            yield child, st.st_size, st.st_mtime


def pull(name: str, path: str = "") -> dict:
    """Copy a folder of the share to local_root(name)/path. Returns the local folder and counts."""
    s = get(name)
    rel = _rel(path)
    _connect(s)
    root = local_root(name)
    dest = root / rel if rel else root
    files, total = [], 0
    for f, size, mtime in _walk(s, rel):
        files.append((f, size, mtime))
        total += size
        if len(files) > MAX_PULL_FILES or total > MAX_PULL_BYTES:
            raise RuntimeError(f"too big to pull at once (> {MAX_PULL_FILES} files or 2 GB): pull a subfolder")
    manifest = _load_manifest(name)
    for f, size, mtime in files:
        local = root / f
        local.parent.mkdir(parents=True, exist_ok=True)
        with smbclient.open_file(_remote(s, f), mode="rb") as src, open(local, "wb") as out:
            while chunk := src.read(1 << 20):
                out.write(chunk)
        os.utime(local, (mtime, mtime))
        manifest[f] = {"size": size, "mtime": mtime, "local": local.stat().st_mtime_ns}
    _save_manifest(name, manifest)
    return {"local": str(dest), "files": len(files), "bytes": total}


def push(name: str, path: str = "", force: bool = False, delete: bool = False) -> dict:
    """Send back what changed in the local copy under path since the pull. A file that also changed on the
    share is a conflict and stays as it is there unless force. Files deleted locally are deleted on the share
    only with delete."""
    s = get(name)
    rel = _rel(path)
    _connect(s)
    root = local_root(name)
    base = root / rel if rel else root
    if not base.exists():
        raise RuntimeError(f"nothing pulled at {base}: smb_pull first")
    manifest = _load_manifest(name)
    sent, conflicts, deleted, kept = [], [], [], []
    for local in sorted(p for p in base.rglob("*") if p.is_file() and p.name != MANIFEST):
        f = local.relative_to(root).as_posix()
        if any(part in SKIP_DIRS for part in f.split("/")):
            continue
        known = manifest.get(f)
        if known and local.stat().st_mtime_ns == known["local"]:
            continue  # untouched since the pull
        if known and not force and _changed_remotely(s, f, known):
            conflicts.append(f)
            continue
        if not known and not force and _exists(s, f):
            conflicts.append(f)  # new here, but someone created it there too
            continue
        parent = f.rpartition("/")[0]
        if parent:
            smbclient.makedirs(_remote(s, parent), exist_ok=True)
        with open(local, "rb") as src, smbclient.open_file(_remote(s, f), mode="wb") as out:
            while chunk := src.read(1 << 20):
                out.write(chunk)
        st = smbclient.stat(_remote(s, f))
        manifest[f] = {"size": st.st_size, "mtime": st.st_mtime, "local": local.stat().st_mtime_ns}
        sent.append(f)
    prefix = f"{rel}/" if rel else ""
    for f in [k for k in manifest if k.startswith(prefix) and not (root / k).exists()]:
        if delete:
            if not force and _changed_remotely(s, f, manifest[f]):
                conflicts.append(f)
                continue
            try:
                smbclient.remove(_remote(s, f))
            except FileNotFoundError:
                pass
            deleted.append(f)
            del manifest[f]
        else:
            kept.append(f)
    _save_manifest(name, manifest)
    return {"sent": sent, "conflicts": conflicts, "deleted": deleted, "deleted_locally_only": kept}


def _exists(s: Share, f: str) -> bool:
    try:
        smbclient.stat(_remote(s, f))
        return True
    except (FileNotFoundError, OSError):
        return False


def _changed_remotely(s: Share, f: str, known: dict) -> bool:
    try:
        st = smbclient.stat(_remote(s, f))
    except FileNotFoundError:
        return True  # deleted there
    return st.st_size != known["size"] or abs(st.st_mtime - known["mtime"]) > 1e-3  # same FILETIME both times


def _manifest_file(name: str) -> Path:
    return local_root(name) / MANIFEST


def _load_manifest(name: str) -> dict:
    try:
        return json.loads(_manifest_file(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_manifest(name: str, manifest: dict) -> None:
    f = _manifest_file(name)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(manifest, indent=0), encoding="utf-8")
