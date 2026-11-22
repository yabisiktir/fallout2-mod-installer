"""GitHub release lookup and cached, resumable, checksum-verified downloads."""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .ui import InstallError, Progress, info

API = "https://api.github.com"
USER_AGENT = f"f2install/{__version__}"


@dataclass
class Asset:
    repo: str
    tag: str
    name: str
    url: str
    size: int
    sha256: str | None  # from GitHub's asset digest, when the release has one
    published: str
    git_sha1: str | None = None  # git blob id, for files fetched from a repo instead of a release
    source: str = "github"       # "github" | "nexus"
    meta: dict | None = None     # source-specific ids (nexus: game, mod_id, file_id)


def _request(url: str, accept: str = "application/vnd.github+json", **headers) -> urllib.request.Request:
    h = {"User-Agent": USER_AGENT, "Accept": accept, **headers}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and url.startswith(API):
        h["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=h)


def _api(path: str) -> dict:
    try:
        with urllib.request.urlopen(_request(API + path), timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 403 and e.headers.get("X-RateLimit-Remaining") == "0":
            raise InstallError(
                "GitHub API rate limit reached. Wait an hour, or export GITHUB_TOKEN "
                "(e.g. `export GITHUB_TOKEN=$(gh auth token)`)."
            ) from e
        raise
    except urllib.error.URLError as e:
        raise InstallError(f"Cannot reach GitHub ({e.reason}). Check your connection.") from e


def find_asset(repo: str, pattern: str, tag: str | None = None, fallback_latest: bool = False) -> Asset:
    """Find the release asset matching `pattern` in `tag` (or the latest release)."""
    rel = None
    if tag:
        try:
            rel = _api(f"/repos/{repo}/releases/tags/{tag}")
        except urllib.error.HTTPError as e:
            if e.code != 404 or not fallback_latest:
                raise InstallError(f"{repo}: release '{tag}' not found") from e
            info(f"{repo}: release '{tag}' not found, falling back to latest release")
    if rel is None:
        try:
            rel = _api(f"/repos/{repo}/releases/latest")
        except urllib.error.HTTPError as e:
            raise InstallError(f"{repo}: no releases found ({e.code})") from e

    rx = re.compile(pattern)
    for a in rel.get("assets", []):
        if rx.search(a["name"]):
            digest = a.get("digest") or ""
            return Asset(
                repo=repo,
                tag=rel["tag_name"],
                name=a["name"],
                url=a["browser_download_url"],
                size=a["size"],
                sha256=digest.removeprefix("sha256:") if digest.startswith("sha256:") else None,
                published=a.get("updated_at") or rel.get("published_at") or "",
            )
    names = ", ".join(a["name"] for a in rel.get("assets", [])) or "none"
    raise InstallError(f"{repo} {rel['tag_name']}: no asset matches /{pattern}/ (assets: {names})")


def find_repo_file(repo: str, path_template: str, tag_pattern: str = ".*") -> Asset:
    """A file committed in a repo (some mods publish archives that way), at the newest
    tag matching `tag_pattern`. `path_template` may contain {tag}."""
    rx = re.compile(tag_pattern)
    tags = [t["name"] for t in _api(f"/repos/{repo}/tags?per_page=100") if rx.search(t["name"])]
    if not tags:
        raise InstallError(f"{repo}: no tags match /{tag_pattern}/")
    tag = max(tags, key=version_tuple)
    path = path_template.format(tag=tag)
    try:
        meta = _api(f"/repos/{repo}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(tag)}")
    except urllib.error.HTTPError as e:
        raise InstallError(f"{repo}@{tag}: {path} not found ({e.code})") from e
    return Asset(repo=repo, tag=tag, name=Path(path).name, url=meta["download_url"], size=meta["size"],
                 sha256=None, published="", git_sha1=meta["sha"])


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(asset: Asset, cache_dir: Path) -> Path:
    """Download `asset` into the cache (resuming partial downloads) and verify it.

    Cached files are keyed by repo/tag/name. The nightly tag is reused for new
    builds, so a cached file is only trusted if its size and checksum still match
    what GitHub reports now.
    """
    dest = cache_dir / asset.repo.replace("/", "__") / asset.tag / asset.name
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.exists() and _valid(dest, asset):
        info(f"using cached {asset.name}")
        return dest
    dest.unlink(missing_ok=True)

    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    if have > asset.size:
        part.unlink()
        have = 0

    headers = {"Range": f"bytes={have}-"} if have else {}
    req = _request(asset.url, accept="application/octet-stream", **headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            if have and r.status != 206:  # server ignored the range: start over
                have = 0
            prog = Progress(asset.name, asset.size)
            prog.update(have)
            with open(part, "ab" if have else "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    prog.update(len(chunk))
            prog.close()
    except urllib.error.URLError as e:
        raise InstallError(f"Download of {asset.name} failed ({e}). Re-run to resume.") from e

    if not _valid(part, asset):
        part.unlink(missing_ok=True)
        raise InstallError(f"{asset.name}: size or checksum mismatch after download; deleted, re-run to retry.")
    part.rename(dest)
    return dest


def _valid(path: Path, asset: Asset) -> bool:
    if path.stat().st_size != asset.size:
        return False
    if asset.git_sha1:
        h = hashlib.sha1(f"blob {asset.size}\0".encode())
        h.update(path.read_bytes())
        if h.hexdigest() != asset.git_sha1:
            return False
    return asset.sha256 is None or _sha256(path) == asset.sha256


def version_tuple(tag: str) -> tuple[int, ...]:
    """'v2.4.34' -> (2, 4, 34); non-numeric parts are ignored."""
    return tuple(int(x) for x in re.findall(r"\d+", tag))
