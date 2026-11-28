"""Nexus Mods downloads through the official API (https://api.nexusmods.com/v1).

Uses the person's own *personal API key* (nexusmods.com > Site preferences > API
keys), stored in the macOS Keychain by `f2install nexus login`, or NEXUS_API_KEY.

- Premium accounts get download links straight from the API.
- Free accounts need a `key`/`expires` pair that the website puts into an nxm://
  link when you click "Mod Manager Download" (the same flow Vortex uses). f2install
  registers a small nxm:// handler app; clicking the button hands the link to
  f2install, which then downloads the file itself. You pass any human check in your
  own browser; f2install never touches the website.

Every download is identified with the API's md5 search, so a file is only used if
Nexus says it is exactly the expected mod file.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .github import Asset
from .ui import InstallError, Progress, info, interactive, ok, step, warn

API = "https://api.nexusmods.com/v1"
SITE = "https://www.nexusmods.com"
KEYCHAIN_SERVICE = "f2install-nexus"
KEYCHAIN_ACCOUNT = "api-key"
HANDLER_APP = Path("~/Applications/f2install nxm handler.app").expanduser()
HANDLER_ID = "io.github.f2install.nxm"
QUEUE_DIR = Path(os.environ.get("F2INSTALL_NXM_QUEUE", "~/.config/f2install/nxm")).expanduser()
WAIT_SECONDS = 15 * 60


# --------------------------------------------------------------------------- api key


def api_key() -> str | None:
    if key := os.environ.get("NEXUS_API_KEY"):
        return key.strip()
    r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
                       capture_output=True, text=True)
    return r.stdout.strip() or None if r.returncode == 0 else None


def require_key() -> str:
    key = api_key()
    if not key:
        raise InstallError(
            "Nexus Mods needs your personal API key. Create one at "
            f"{SITE}/settings/api-keys (or Site preferences > API keys), then run "
            "`f2install nexus login` to store it in your Keychain (or export NEXUS_API_KEY)."
        )
    return key


def login() -> None:
    """Store the key in the Keychain. `security` prompts for it itself, so the key never
    appears in a command line, shell history or this program's output."""
    if not sys.stdin.isatty():
        raise InstallError("Run `f2install nexus login` in a terminal; it prompts for the key.")
    print(f"Create a personal API key at {SITE}/settings/api-keys, copy it, and paste it below.")
    print("(input is hidden; it's saved in your login Keychain as '" + KEYCHAIN_SERVICE + "')")
    r = subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT,
                        "-l", "f2install Nexus Mods API key", "-w"])
    if r.returncode != 0:
        raise InstallError("Could not save the key to the Keychain")
    user = validate()
    ok(f"signed in as {user['name']} ({'Premium' if user.get('is_premium') else 'free account'})")
    if not user.get("is_premium"):
        info("Free accounts click 'Mod Manager Download' per file; run `f2install nexus handler` once to set that up.")


def logout() -> None:
    subprocess.run(["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT],
                   capture_output=True)
    ok("removed the Nexus API key from the Keychain")


# --------------------------------------------------------------------------- api calls


def _get(path: str, key: str | None = None) -> dict | list:
    req = urllib.request.Request(API + path, headers={
        "APIKEY": key or require_key(),
        "Application-Name": "f2install",
        "Application-Version": __version__,
        "Accept": "application/json",
        "User-Agent": f"f2install/{__version__} (macOS)",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:300]
        if e.code == 401:
            raise InstallError("Nexus rejected the API key (401). Run `f2install nexus login` again.") from e
        if e.code == 403 and "download_link" in path:
            raise InstallError("Nexus requires Premium for direct download links; the free-account "
                               "'Mod Manager Download' flow is needed instead.") from e
        if e.code == 429:
            raise InstallError("Nexus API rate limit reached (personal keys get ~100 requests/hour after a "
                               "daily allowance). Try again later.") from e
        if e.code == 404:
            raise InstallError(f"Nexus: not found ({path})") from e
        raise InstallError(f"Nexus API error {e.code} on {path}: {body}") from e
    except urllib.error.URLError as e:
        raise InstallError(f"Cannot reach the Nexus API ({e.reason})") from e


def validate(key: str | None = None) -> dict:
    return _get("/users/validate.json", key)


def mod_files(game: str, mod_id: int) -> list[dict]:
    return _get(f"/games/{game}/mods/{mod_id}/files.json")["files"]


@dataclass(frozen=True)
class FileSpec:
    """Which file of a Nexus mod to take: newest current file whose name matches."""
    name: str                       # regex on the file's display name
    categories: tuple[str, ...] = ("MAIN", "OPTIONAL", "UPDATE", "MISCELLANEOUS")
    key: str = ""                   # how steps refer to this archive


def resolve(game: str, mod_id: int, spec: FileSpec, files: list[dict] | None = None) -> Asset:
    files = files if files is not None else mod_files(game, mod_id)
    rx = re.compile(spec.name, re.I)
    candidates = [f for f in files if rx.search(f.get("name", "")) and f.get("category_name") in spec.categories]
    if not candidates:
        names = ", ".join(sorted({f"{f.get('name')} [{f.get('category_name')}]" for f in files}))
        raise InstallError(f"Nexus {game}/{mod_id}: no current file matches /{spec.name}/ (files: {names})")
    f = max(candidates, key=lambda f: f.get("uploaded_timestamp", 0))
    return Asset(repo=f"nexus:{game}/{mod_id}", tag=str(f.get("version") or f["file_id"]), name=f["file_name"],
                 url="", size=int(f.get("size_in_bytes") or (f.get("size_kb") or 0) * 1024), sha256=None,
                 published=time.strftime("%Y-%m-%d", time.gmtime(f.get("uploaded_timestamp", 0))),
                 source="nexus", meta={"game": game, "mod_id": mod_id, "file_id": f["file_id"],
                                       "display": f.get("name", ""), "key": spec.key})


def files_page(asset: Asset) -> str:
    m = asset.meta
    return f"{SITE}/{m['game']}/mods/{m['mod_id']}?tab=files&file_id={m['file_id']}&nmm=1"


# --------------------------------------------------------------------------- nxm links


def parse_nxm(url: str) -> dict:
    """nxm://<game>/mods/<mod_id>/files/<file_id>?key=...&expires=...&user_id=..."""
    u = urllib.parse.urlparse(url)
    m = re.fullmatch(r"/mods/(\d+)/files/(\d+)", u.path)
    if u.scheme != "nxm" or not m:
        raise InstallError(f"Not a Nexus mod-file link: {url[:80]}")
    q = urllib.parse.parse_qs(u.query)
    return {"game": u.netloc.lower(), "mod_id": int(m[1]), "file_id": int(m[2]),
            "key": q.get("key", [""])[0], "expires": int(q.get("expires", ["0"])[0])}


def queue_nxm(url: str) -> Path:
    """Called by the handler app: remember the link's one-time key for the waiting install."""
    d = parse_nxm(url)
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    path = QUEUE_DIR / f"{d['game']}-{d['mod_id']}-{d['file_id']}.json"
    path.write_text(json.dumps(d))
    path.chmod(0o600)
    return path


def _queued(meta: dict) -> dict | None:
    path = QUEUE_DIR / f"{meta['game']}-{meta['mod_id']}-{meta['file_id']}.json"
    if not path.exists():
        return None
    d = json.loads(path.read_text())
    if d.get("expires", 0) < time.time() + 30:
        path.unlink(missing_ok=True)
        return None
    return d


def _consume(meta: dict) -> None:
    (QUEUE_DIR / f"{meta['game']}-{meta['mod_id']}-{meta['file_id']}.json").unlink(missing_ok=True)


def handler_installed() -> bool:
    return (HANDLER_APP / "Contents" / "Info.plist").exists()


def install_handler() -> Path:
    """Build the nxm:// handler app in ~/Applications and register it with LaunchServices."""
    app = build_handler_app(HANDLER_APP)
    lsregister = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework"
                  "/Support/lsregister")
    subprocess.run([lsregister, "-f", str(app)], capture_output=True)
    # Make it the nxm:// handler (asks LaunchServices; another mod manager can take it back later).
    jxa = f"ObjC.import('CoreServices'); $.LSSetDefaultHandlerForURLScheme($('nxm'), $('{HANDLER_ID}'));"
    subprocess.run(["osascript", "-l", "JavaScript", "-e", jxa], capture_output=True)
    return app


def build_handler_app(app: Path, python: str | None = None, package_parent: Path | None = None) -> Path:
    """A tiny compiled-AppleScript app that claims the nxm:// scheme.

    It only forwards the link to `python -m f2install nexus nxm <url>`, which stores
    the link's one-time key in ~/.config/f2install/nxm for the install that's waiting.
    """
    python = python or sys.executable
    package_parent = package_parent or Path(__file__).resolve().parents[1]
    q = lambda s: "'" + str(s).replace("'", "'\\''") + "'"  # noqa: E731  (POSIX shell quoting)
    cmd = f"PYTHONPATH={q(package_parent)} {q(python)} -m f2install nexus nxm "
    script = (
        'on open location theURL\n'
        f'  do shell script "{cmd}" & quoted form of theURL & " >/dev/null 2>&1"\n'
        'end open location\n'
        'on run\n'
        '  display dialog "This app lets f2install receive Nexus Mods \\"Mod Manager Download\\" links. '
        'You don\'t need to open it." buttons {"OK"} default button "OK"\n'
        'end run\n'
    )
    app.parent.mkdir(parents=True, exist_ok=True)
    if app.exists():
        shutil.rmtree(app)
    r = subprocess.run(["osacompile", "-o", str(app), "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        raise InstallError(f"osacompile failed: {r.stderr.strip()}")
    plist = app / "Contents" / "Info.plist"
    pb = "/usr/libexec/PlistBuddy"
    # osacompile apps have no CFBundleIdentifier; LaunchServices needs one to route nxm:// to us.
    if subprocess.run([pb, "-c", f"Set :CFBundleIdentifier {HANDLER_ID}", str(plist)], capture_output=True).returncode:
        subprocess.run([pb, "-c", f"Add :CFBundleIdentifier string {HANDLER_ID}", str(plist)], check=True,
                       capture_output=True)
    for cmd_ in (
        "Add :LSUIElement bool true",
        "Add :CFBundleURLTypes array",
        "Add :CFBundleURLTypes:0 dict",
        "Add :CFBundleURLTypes:0:CFBundleURLName string Nexus Mods download link",
        "Add :CFBundleURLTypes:0:CFBundleURLSchemes array",
        "Add :CFBundleURLTypes:0:CFBundleURLSchemes:0 string nxm",
    ):
        subprocess.run([pb, "-c", cmd_, str(plist)], capture_output=True)
    return app


# --------------------------------------------------------------------------- downloads


def _md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def identify(path: Path, game: str) -> list[dict]:
    """Ask Nexus which mod file(s) have this exact content (md5 search)."""
    try:
        res = _get(f"/games/{game}/mods/md5_search/{_md5(path)}.json")
    except InstallError as e:
        if "not found" in str(e):
            return []
        raise
    return [{"mod_id": r["mod"]["mod_id"], "file_id": r["file_details"]["file_id"],
             "name": r["file_details"].get("name"), "mod": r["mod"].get("name")} for r in res]


def _verified(path: Path, meta: dict) -> bool:
    return any(r["mod_id"] == meta["mod_id"] and r["file_id"] == meta["file_id"] for r in identify(path, meta["game"]))


def cache_path(asset: Asset, cache_dir: Path) -> Path:
    m = asset.meta
    return cache_dir / f"nexus__{m['game']}__{m['mod_id']}" / str(m["file_id"]) / asset.name


def _download_link(meta: dict, premium: bool) -> str:
    path = f"/games/{meta['game']}/mods/{meta['mod_id']}/files/{meta['file_id']}/download_link.json"
    if not premium:
        q = _queued(meta)
        if not q:
            return ""
        path += f"?key={urllib.parse.quote(q['key'])}&expires={q['expires']}"
    links = _get(path)
    if not links:
        raise InstallError(f"Nexus returned no download link for file {meta['file_id']}")
    return links[0]["URI"]


def _wait_for_click(asset: Asset, wait: bool = False) -> str:
    """Free accounts: open the file page in the default browser and wait for the nxm link."""
    if not handler_installed():
        raise InstallError("Free Nexus accounts need the nxm:// handler: run `f2install nexus handler` once, "
                           f"or download {asset.meta['display']!r} yourself from {files_page(asset)} "
                           "and run `f2install nexus import <file>`.")
    if not (wait or interactive()):
        raise InstallError(f"Click 'Mod Manager Download' for {asset.meta['display']!r} at {files_page(asset)} "
                           "(free accounts), then re-run.")
    info(f"opening {asset.meta['display']!r} in your browser: click 'Mod Manager Download' (then 'Slow download')")
    subprocess.run(["open", files_page(asset)])
    deadline = time.time() + WAIT_SECONDS
    while time.time() < deadline:
        link = _download_link(asset.meta, premium=False)
        if link:
            return link
        time.sleep(2)
    raise InstallError(f"Timed out waiting for the 'Mod Manager Download' click for {asset.meta['display']!r}")


_premium: bool | None = None


def download(asset: Asset, cache_dir: Path, wait: bool = False) -> Path:
    global _premium
    dest = cache_path(asset, cache_dir)
    marker = dest.with_name(dest.name + ".verified")
    if cached := find_cached(asset, cache_dir):
        info(f"using cached {cached.name}")
        return cached
    dest.parent.mkdir(parents=True, exist_ok=True)

    if _premium is None:
        _premium = bool(validate().get("is_premium"))
    link = _download_link(asset.meta, premium=True) if _premium else _wait_for_click(asset, wait)
    _consume(asset.meta)

    part = dest.with_name(dest.name + ".part")
    try:
        req = urllib.request.Request(link, headers={"User-Agent": f"f2install/{__version__} (macOS)"})
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0) or None
            prog = Progress(asset.name, total)
            while chunk := r.read(1 << 20):
                f.write(chunk)
                prog.update(len(chunk))
            prog.close()
    except urllib.error.URLError as e:
        part.unlink(missing_ok=True)
        raise InstallError(f"Download of {asset.name} failed ({e}); re-run to retry.") from e

    if not _verified(part, asset.meta):
        part.unlink(missing_ok=True)
        raise InstallError(f"{asset.name}: Nexus doesn't recognise the downloaded file (md5 mismatch); deleted.")
    part.rename(dest)
    marker.write_text("md5 verified against Nexus\n")
    return dest


def import_file(path: Path, cache_dir: Path, game: str = "fallout2") -> list[Path]:
    """Put a file you downloaded yourself into the cache, after Nexus identifies it."""
    path = path.expanduser().resolve()
    if not path.is_file():
        raise InstallError(f"Not a file: {path}")
    matches = identify(path, game)
    if not matches:
        raise InstallError(f"Nexus doesn't know {path.name} (no md5 match for {game}); is it an unmodified download?")
    out = []
    for m in matches:
        asset = Asset(repo=f"nexus:{game}/{m['mod_id']}", tag="", name=path.name, url="", size=path.stat().st_size,
                      sha256=None, published="", source="nexus",
                      meta={"game": game, "mod_id": m["mod_id"], "file_id": m["file_id"]})
        dest = cache_path(asset, cache_dir)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
        dest.with_name(dest.name + ".verified").write_text("md5 verified against Nexus\n")
        ok(f"{path.name}: {m['mod']} / {m['name']} (mod {m['mod_id']}, file {m['file_id']})")
        out.append(dest)
    return out


def find_cached(asset: Asset, cache_dir: Path) -> Path | None:
    """A verified copy of this file id, under any file name (imports keep the user's name)."""
    d = cache_path(asset, cache_dir).parent
    if not d.is_dir():
        return None
    for p in d.iterdir():
        if p.suffix != ".verified" and p.with_name(p.name + ".verified").exists():
            return p
    return None


def parse_download_name(path: Path, mod_id: int) -> tuple[str, str] | None:
    """(display name, version) from a Nexus manual-download file name, if it is for `mod_id`.

    Nexus names downloads "<display name>-<mod id>-<version>-<timestamp>.<ext>" (older
    style) or "<display name> <mod id> <version> <date> <tag>.<ext>".
    """
    m = re.search(rf"[- ]{mod_id}[- ]", path.name)
    if not m:
        return None
    name = path.name[:m.start()].strip()
    rest = path.name[m.end():]
    ver = re.match(r"([0-9][0-9.\-]*?)(?=[- ]\d{9,}|[- ]\d{4}-\d\d-\d\dT|\.[a-z0-9]+$)", rest)
    version = (ver.group(1) if ver else "").replace("-", ".").strip(".")
    return name, version


def match_local(game: str, mod_id: int, spec: FileSpec, files: list[Path]) -> tuple[Path, str] | None:
    """The newest file in `files` whose Nexus display name matches `spec`."""
    rx = re.compile(spec.name, re.I)
    hits = []
    for f in files:
        parsed = parse_download_name(f, mod_id)
        if parsed and rx.search(parsed[0]):
            hits.append((f.stat().st_mtime, f, parsed[1]))
    if not hits:
        return None
    _, f, version = max(hits)
    return f, version
