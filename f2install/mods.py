"""Mod catalog and the install steps the catalog can use."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from . import dat1
from .cfgfile import CfgFile
from .files import extract_archive, find_ci, move_into
from .ui import InstallError, info, warn


@dataclass
class Mod:
    id: str
    name: str
    kind: str
    repo: str
    ce: str
    notes: str = ""
    wine: str = "full"            # compatibility with the original engine + sfall under Wine
    asset: str | None = None      # release-asset regex
    # Instead of `asset`: a file committed in the repo {"path": "...{tag}...", "tag_pattern": "..."},
    # or Nexus Mods {"type": "nexus", "game": "fallout2", "mod_id": 176, "page": url,
    #                 "files": [{"key": "main", "name": "^VOCK Fallout 2$"}, ...]}
    source: dict | None = None
    requires: list[str] = field(default_factory=list)  # other catalog mods this one needs
    min_version: str | None = None
    profiles: list[str] = field(default_factory=lambda: ["ce-rp"])
    steps: list[dict] = field(default_factory=list)

    @property
    def from_nexus(self) -> bool:
        return bool(self.source and self.source.get("type") == "nexus")

    @property
    def downloadable(self) -> bool:
        return self.asset is not None or self.source is not None

    def compat(self, engine: str) -> str:
        return self.ce if engine == "ce" else self.wine

    def ok_for(self, engine: str) -> bool:
        return self.compat(engine) in ("full", "partial") and self.downloadable

    @property
    def ce_ok(self) -> bool:
        return self.ok_for("ce")


def load_manifest(path: Path | None = None) -> dict:
    text = path.read_text() if path else resources.files(__package__).joinpath("manifest.json").read_text()
    data = json.loads(text)
    data["mods"] = [Mod(**{k: v for k, v in m.items() if not k.startswith("_")}) for m in data["mods"]]
    return data


# --------------------------------------------------------------------------- steps


def apply_steps(mod: Mod, archives: Path | dict[str, Path], game: Path, ctx: dict | None = None) -> None:
    """Run a mod's manifest steps. `archives` maps file keys to downloaded archives (a mod
    can have several, e.g. a main file plus optional ones); steps pick one with "from".
    `ctx` carries profile inputs (profile id, Fallout 1's master.dat).

    A step with "profiles": [...] only runs for those profiles.
    """
    if isinstance(archives, Path):
        archives = {"": archives}
    ctx = ctx or {}
    for s in mod.steps:
        if "profiles" in s and ctx.get("profile") not in s["profiles"]:
            continue
        op = s["op"]
        key = s.get("from")
        if key is None:
            if len(archives) > 1 and op == "extract":
                raise InstallError(f"{mod.id}: extract step needs \"from\" (one of {', '.join(archives)})")
            archive = next(iter(archives.values()), None)
        elif key in archives:
            archive = archives[key]
        elif s.get("optional"):
            continue  # an optional file that wasn't selected
        else:
            raise InstallError(f"{mod.id}: step refers to unknown file '{key}'")
        if op == "extract":
            extract_archive(archive, game / s.get("to", "."), include=s.get("include"), exclude=s.get("exclude"))
        elif op == "install_dats":
            install_dats(archive, game, s.get("order", True), before=s.get("before"))
        elif op == "ini_set":
            ini_set(game, s["file"], s["section"], s["key"], s["value"])
        elif op == "rpu_postinstall":
            rpu_postinstall(game)
        elif op == "mods_order_add":
            mods_order_add(game, s["entry"], before=s.get("before"))
        elif op == "prefer_wav_music":
            prefer_wav_music(game, s["dir"])
        elif op == "fo1in2_postinstall":
            fo1in2_postinstall(game / s.get("dir", "Fallout1in2"), ctx.get("f1_master_dat"), ctx.get("fo1in2_extras", []))
        else:
            raise InstallError(f"{mod.id}: unknown step '{op}' in manifest")


def install_dats(archive: Path, game: Path, add_to_order: bool = True, before: str | None = None) -> list[str]:
    """Put every .dat (and .ini) in the archive into mods/, wherever it sits inside the
    archive, and add the .dat names to mods/mods_order.txt in archive order: at the end,
    or just ahead of `before` (e.g. Talking Heads must load before fo2tweaks.dat).

    Many Nexus mods are "drop the .dat into mods": some archives hold it at the root,
    others under mods/ or a version folder, so the layout isn't trusted.
    """
    import tempfile
    mods_dir = game / "mods"
    mods_dir.mkdir(exist_ok=True)
    names, placed = [], []
    with tempfile.TemporaryDirectory(prefix="f2install-dats-", dir=game) as tmp:
        written = extract_archive(archive, Path(tmp), include=["*.dat", "*.ini"])
        for f in written:
            if f.is_file():
                target = mods_dir / f.name
                if target.exists() and f.suffix.lower() == ".ini" and target.read_bytes() != f.read_bytes():
                    keep = game / "backup" / "replaced-ini"
                    keep.mkdir(parents=True, exist_ok=True)
                    if not (keep / f.name).exists():  # keep the first (original) version
                        shutil.copyfile(target, keep / f.name)
                    info(f"replacing mods/{f.name} (previous copy kept in backup/replaced-ini/)")
                shutil.move(str(f), str(target))
                placed.append(f.name)
                if f.suffix.lower() == ".dat":
                    names.append(f.name)
    if not placed:
        raise InstallError(f"{archive.name} contains no .dat or .ini files")
    if add_to_order:
        for n in names:
            mods_order_add(game, n, before=before)
    info(f"installed {', '.join(placed)} into mods/")
    return names


def ini_set(game: Path, file: str, section: str, key: str, value: str | int) -> None:
    path = find_ci(game, file)
    if path is None:
        raise InstallError(f"{file} not found in the game folder")
    cfg = CfgFile(path)
    cfg.set(section, key, value)
    cfg.save()
    info(f"{file}: [{section}] {key}={value}")


def mods_order_add(game: Path, entry: str, before: str | None = None) -> None:
    """Add `entry` to mods/mods_order.txt if missing: just ahead of `before` when that's
    listed (so a group added one by one keeps its order), otherwise at the end."""
    order = game / "mods" / "mods_order.txt"
    if not order.exists():
        return  # without a load order file, every mods/*.dat is loaded anyway
    lines = order.read_text(errors="replace").splitlines()
    names = [l.strip().lower() for l in lines]
    if entry.lower() in names:
        return
    if before and before.lower() in names:
        lines.insert(names.index(before.lower()), entry)
        where = f"before {before}"
    else:
        lines.append(entry)
        where = "at the end"
    order.write_text("\n".join(lines) + "\n")
    info(f"added {entry} to mods/mods_order.txt ({where})")

def prefer_wav_music(game: Path, music_dir: str) -> None:
    """CE looks for .acm before .wav, so move .acm tracks that have a .wav twin aside."""
    music, backup = game / music_dir, game / "backup" / "music-acm"
    moved = 0
    for wav in music.glob("*.wav"):
        acm = find_ci(music, wav.stem + ".acm")
        if acm:
            move_into(acm, backup)
            moved += 1
    info(f"moved {moved} .acm tracks to {backup.relative_to(game)} so the .wav versions play")


def rpu_postinstall(game: Path) -> None:
    """Python port of RPU's release/rpu-install.command (run after extracting rpu_*.zip).

    Moves vanilla loose files that RPU replaces into backup/rpu, keeping saves,
    character files and music, then fixes the music paths in fallout2.cfg.
    """
    if not find_ci(game, "master.dat"):
        raise InstallError("master.dat not found; not a Fallout 2 directory")
    if (game / "up-changelog.txt").exists() and not (game / "rp-changelog.txt").exists():
        raise InstallError("Unofficial Patch (UP) detected; RPU needs a fresh Fallout 2 installation")
    if (game / "mods" / "upu.dat").exists():
        raise InstallError("UPU detected; RPU needs a fresh Fallout 2 installation")

    bdir = game / "backup" / "rpu"
    (bdir / "data" / "sound").mkdir(parents=True, exist_ok=True)

    for name in ("patch000.dat", "f2_res.dat"):
        if p := find_ci(game, name):
            move_into(p, bdir)

    data = game / "data"
    for p in list(data.iterdir()):
        low = p.name.lower()
        if low in ("savegame", "sound") or low.endswith((".txt", ".gcd")):
            continue
        move_into(p, bdir / "data")
    if (sound := find_ci(data, "sound")) is not None:
        for p in list(sound.iterdir()):
            if p.name.lower() != "music":
                move_into(p, bdir / "data" / "sound")

    (data / "scripts").mkdir(parents=True, exist_ok=True)
    if (ammo := find_ci(game, "gl_ammomod.int")) is not None:
        move_into(ammo, data / "scripts")

    if (appearance := find_ci(game, "appearance")) is not None:
        for p in list(appearance.iterdir()):
            if p.is_dir():
                move_into(p, bdir)

    mods = game / "mods"
    if (old := find_ci(mods, "mods_order.txt")) is not None:
        move_into(old, bdir)
    if (new := find_ci(game, "mods_order.txt")) is not None:
        move_into(new, mods)
    else:
        warn("RPU archive had no mods_order.txt; all mods/*.dat will load in name order")

    for name in ("camlrt.dll", "initool.exe", "rpu-install.bat", "rpu-install.command", "rpu-install.sh"):
        if p := find_ci(game, name):
            p.unlink()

    cfg_path = find_ci(game, "fallout2.cfg")
    if cfg_path is None:
        raise InstallError("fallout2.cfg not found in the game directory")
    copy_into(cfg_path, bdir)
    cfg = CfgFile(cfg_path)
    cfg.set("sound", "music_path1", "data\\sound\\music\\")
    cfg.set("sound", "music_path2", "sound\\music\\")
    cfg.save()
    info(f"RPU installed; replaced vanilla files are in {bdir.relative_to(game)}")


def copy_into(src: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    (dest_dir / src.name).write_bytes(src.read_bytes())



def fo1in2_postinstall(mod_dir: Path, f1_master_dat: Path | None, extras: list[str]) -> None:
    """What Fo1in2's undat.sh does, without running its bundled dat3 binary.

    Unpacks the Fallout 1 files listed in undat_files.txt into Fallout1in2/data,
    moves Fo1in2's bundled ce.dat aside (CE loads a local ce.dat before the one
    inside the app, and Fo1in2 ships an older copy of the generic file), and
    enables any requested mini-mods in mods/mods_order.txt.
    """
    if f1_master_dat is None:
        raise InstallError("Fo1in2 needs Fallout 1's master.dat (--f1-installer or --f1-master-dat)")
    listing = find_ci(mod_dir, "undat_files.txt")
    if listing is None:
        raise InstallError(f"{mod_dir}/undat_files.txt not found; is this Fo1in2 v2.0+?")
    names = listing.read_text(errors="replace").splitlines()
    n = dat1.extract(f1_master_dat, names, mod_dir / "data")
    info(f"unpacked {n} Fallout 1 files into {mod_dir.name}/data")

    if (ce_dat := find_ci(mod_dir, "ce.dat")) is not None:
        move_into(ce_dat, mod_dir / "backup")
        info("moved Fo1in2's bundled ce.dat to backup/ so the engine's own ce.dat is used")
    for name in ("undat.exe", "undat.bat", "undat.sh"):
        if (p := find_ci(mod_dir, name)) is not None:
            p.unlink()
    if (utils := find_ci(mod_dir, "utils")) is not None:
        shutil.rmtree(utils)  # dat2/dat3 helper binaries, no longer needed

    if extras:
        enable_mods_order_entries(mod_dir / "mods" / "mods_order.txt", extras)


def available_fo1in2_extras(mod_dir: Path) -> list[str]:
    """Mini-mods that ship disabled (commented out) in Fo1in2's mods_order.txt."""
    order = mod_dir / "mods" / "mods_order.txt"
    if not order.exists():
        return []
    return [l.strip()[1:].strip() for l in order.read_text(errors="replace").splitlines() if l.strip().startswith(";")]


def enable_mods_order_entries(order: Path, entries: list[str]) -> None:
    """Uncomment `;name` lines in a mods_order.txt; error on names that aren't listed."""
    lines = order.read_text(errors="replace").splitlines()
    want = {e.lower(): e for e in entries}
    found: dict[str, str] = {}
    for i, l in enumerate(lines):
        name = l.strip().lstrip(";").strip()
        if name.lower() in want:
            lines[i] = name
            found[name.lower()] = name
    missing = [want[k] for k in want if k not in found]
    if missing:
        options = ", ".join(l.strip().lstrip(";").strip() for l in lines if l.strip())
        raise InstallError(f"Unknown Fo1in2 mini-mod(s): {', '.join(missing)}. Available: {options}")
    order.write_text("\r\n".join(lines) + "\r\n")
    info("enabled " + ", ".join(found.values()) + " in mods_order.txt")
