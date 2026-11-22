"""Archive extraction and filesystem helpers."""

from __future__ import annotations

import fnmatch
import os
import shutil
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .ui import InstallError, Progress


def _matches(name: str, patterns: list[str]) -> bool:
    """Glob match against the full path and the basename, case-insensitively."""
    low = name.lower()
    base = PurePosixPath(low).name
    return any(fnmatch.fnmatch(low, p.lower()) or fnmatch.fnmatch(base, p.lower()) for p in patterns)


def extract_zip(
    archive: Path,
    dest: Path,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    lowercase: bool = False,
) -> list[Path]:
    """Extract a zip into `dest`, overwriting files. Refuses entries that escape `dest`."""
    dest = dest.resolve()
    written: list[Path] = []
    with zipfile.ZipFile(archive) as z:
        members = [m for m in z.infolist() if not m.is_dir()]
        if include:
            members = [m for m in members if _matches(m.filename, include)]
        if exclude:
            members = [m for m in members if not _matches(m.filename, exclude)]
        prog = Progress(f"extracting {archive.name}", sum(m.file_size for m in members))
        for m in members:
            rel = m.filename.replace("\\", "/")
            if lowercase:
                rel = rel.lower()
            target = (dest / rel).resolve()
            if not target.is_relative_to(dest):
                raise InstallError(f"{archive.name}: unsafe path in archive: {m.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            prog.update(m.file_size)
            written.append(target)
        prog.close()
    return written


def extract_archive(archive: Path, dest: Path, include=None, exclude=None) -> list[Path]:
    """Extract a .zip (natively) or a .rar/.7z (via macOS's bsdtar) into `dest`."""
    if zipfile.is_zipfile(archive):
        return extract_zip(archive, dest, include=include, exclude=exclude)
    with tempfile.TemporaryDirectory(prefix="f2install-x-", dir=dest.parent if dest.parent.exists() else None) as tmp:
        # bsdtar refuses absolute paths and ".." members unless -P is given.
        r = subprocess.run(["bsdtar", "-x", "-f", str(archive), "-C", tmp], capture_output=True, text=True)
        if r.returncode != 0:
            raise InstallError(f"Could not extract {archive.name}: {r.stderr.strip()}")
        dest = dest.resolve()
        written = []
        for src in sorted(Path(tmp).rglob("*")):
            if not src.is_file() or src.is_symlink():
                continue
            rel = src.relative_to(tmp).as_posix()
            if (include and not _matches(rel, include)) or (exclude and _matches(rel, exclude)):
                continue
            target = (dest / rel).resolve()
            if not target.is_relative_to(dest):
                raise InstallError(f"{archive.name}: unsafe path in archive: {rel}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
            written.append(target)
        return written


@contextmanager
def mounted_dmg(dmg: Path):
    """Mount a DMG read-only at a private mount point for the duration of the block."""
    mnt = Path(tempfile.mkdtemp(prefix="f2install-dmg-"))
    try:
        r = subprocess.run(
            ["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", str(mnt), str(dmg)],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise InstallError(f"Could not mount {dmg.name}: {r.stderr.strip()}")
        yield mnt
    finally:
        subprocess.run(["hdiutil", "detach", "-quiet", str(mnt)], capture_output=True)
        try:
            mnt.rmdir()
        except OSError:
            pass


def find_ci(directory: Path, name: str) -> Path | None:
    """Case-insensitive lookup of a direct child of `directory`."""
    if not directory.is_dir():
        return None
    low = name.lower()
    for child in directory.iterdir():
        if child.name.lower() == low:
            return child
    return None


def lowercase_tree(root: Path) -> None:
    """Recursively lowercase every name under `root` (works on case-insensitive APFS too)."""
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames + dirnames:
            low = name.lower()
            if low == name:
                continue
            src, dst = Path(dirpath) / name, Path(dirpath) / low
            if dst.exists() and not os.path.samefile(src, dst):
                raise InstallError(f"Cannot lowercase {src}: {dst} already exists")
            tmp = Path(dirpath) / (low + ".f2tmp")  # two-step rename for case-only changes
            src.rename(tmp)
            tmp.rename(dst)


def move_into(src: Path, dest_dir: Path) -> None:
    """Move `src` into `dest_dir`, replacing anything with the same name there."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / src.name
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    elif target.exists() or target.is_symlink():
        target.unlink()
    shutil.move(str(src), str(target))


def which(cmd: str) -> str | None:
    return shutil.which(cmd)
