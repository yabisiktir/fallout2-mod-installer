"""Unpack the GOG offline installer and validate the resulting game files."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from .files import find_ci, lowercase_tree, which
from .ui import InstallError, info

REQUIRED = ("master.dat", "critter.dat")
# GOG/installer leftovers that have no place in a game directory.
JUNK = ("goggame-*", "webcache.zip", "gog.ico", "support.ico", "unins*", "__redist", "commonappdata", "tmp")


def find_game_root(tree: Path) -> Path | None:
    """Return the directory under `tree` that holds master.dat (shallowest match)."""
    candidates = sorted(
        (p.parent for p in tree.rglob("*") if p.is_file() and p.name.lower() == "master.dat"),
        key=lambda p: len(p.parts),
    )
    return candidates[0] if candidates else None


def validate_game_dir(d: Path) -> None:
    missing = [f for f in REQUIRED if not find_ci(d, f)]
    if not find_ci(d, "data"):
        missing.append("data/")
    if missing:
        raise InstallError(f"{d} is not a Fallout 2 directory (missing: {', '.join(missing)})")


def extract_installer(installer: Path, dest: Path) -> None:
    """Unpack a GOG `setup_fallout_2_*.exe` into `dest` (which must not exist)."""
    if not installer.is_file():
        raise InstallError(f"Installer not found: {installer}")
    if not which("innoextract"):
        raise InstallError("innoextract is required: brew install innoextract")

    with tempfile.TemporaryDirectory(prefix="f2install-gog-", dir=dest.parent) as tmp:
        cmd = ["innoextract", "--lowercase", "--exclude-temp", "--progress=1", "-d", tmp]
        # Newer GOG installers split data into setup_*.bin parts next to the exe.
        if any(installer.parent.glob(installer.stem + "*.bin")):
            cmd.append("--gog")
        info("unpacking " + installer.name + " with innoextract")
        r = subprocess.run(cmd + [str(installer)])
        if r.returncode != 0:
            raise InstallError(
                "innoextract failed. If it reports an unsupported Inno Setup version, try "
                "`brew install --HEAD innoextract`, or install the game elsewhere and pass "
                "--game-dir instead. Make sure you used GOG's *offline backup* installer."
            )
        root = find_game_root(Path(tmp))
        if not root:
            raise InstallError(f"{installer.name} did not contain master.dat. Is this the Fallout 2 installer?")
        for pattern in JUNK:
            for p in root.glob(pattern):
                shutil.rmtree(p) if p.is_dir() else p.unlink()
        shutil.move(str(root), str(dest))
    validate_game_dir(dest)


def copy_game_dir(src: Path, dest: Path) -> None:
    """Use an existing, unmodded Fallout 2 folder as the base instead of the installer."""
    validate_game_dir(src)
    if find_ci(src, "mods") and any(find_ci(src, "mods").glob("*.dat")):
        raise InstallError(f"{src} already contains mods. RPU must be installed on a vanilla game.")
    info(f"copying game files from {src}")
    shutil.copytree(src, dest, symlinks=True)
    lowercase_tree(dest)
    validate_game_dir(dest)


def extract_f1_master_dat(installer: Path, workdir: Path) -> Path:
    """Unpack a Fallout 1 GOG installer into `workdir` and return its master.dat."""
    from . import dat1  # local import: only needed for the Fo1in2 profile

    if not installer.is_file():
        raise InstallError(f"Fallout 1 installer not found: {installer}")
    if not which("innoextract"):
        raise InstallError("innoextract is required: brew install innoextract")
    cmd = ["innoextract", "--lowercase", "--exclude-temp", "--progress=1", "-d", str(workdir)]
    if any(installer.parent.glob(installer.stem + "*.bin")):
        cmd.append("--gog")
    info("unpacking " + installer.name + " with innoextract")
    if subprocess.run(cmd + [str(installer)]).returncode != 0:
        raise InstallError("innoextract failed on the Fallout 1 installer. Use GOG's offline backup installer, "
                           "or pass --f1-master-dat with a master.dat from an existing Fallout 1 install.")
    root = find_game_root(workdir)
    if not root:
        raise InstallError(f"{installer.name} did not contain master.dat. Is this the Fallout 1 installer?")
    master = root / "master.dat"
    dat1.read_index(master)  # raises if it is a Fallout 2 DAT or not a DAT at all
    return master
