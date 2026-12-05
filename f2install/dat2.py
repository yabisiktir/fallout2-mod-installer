"""Read Fallout 2 DAT2 archives, and look files up the way the engine does.

DAT2 layout: file data, then a directory tree, then two little-endian u32s at the
very end (tree size, archive size). The tree is a u32 entry count followed by entries
of (u32 name length, name, u8 compressed, u32 unpacked size, u32 packed size,
u32 offset); compressed entries are zlib streams. Names use backslashes.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Entry:
    compressed: bool
    size: int
    packed: int
    offset: int


def read_index(path: Path) -> dict[str, Entry]:
    """Map lowercased backslash names to entries."""
    with open(path, "rb") as f:
        f.seek(-8, 2)
        tree_size, archive_size = struct.unpack("<II", f.read(8))
        f.seek(archive_size - 8 - tree_size)
        (count,) = struct.unpack("<I", f.read(4))
        out = {}
        for _ in range(count):
            (n,) = struct.unpack("<I", f.read(4))
            name = f.read(n).decode("latin-1")
            c, size, packed, off = struct.unpack("<BIII", f.read(13))
            out[name.lower()] = Entry(bool(c), size, packed, off)
    return out


def read_entry(path: Path, e: Entry) -> bytes:
    with open(path, "rb") as f:
        f.seek(e.offset)
        data = f.read(e.packed)
    return zlib.decompress(data) if e.compressed else data


class GameFiles:
    """The game's file lookup: patches dir, then mods (last line of mods_order.txt
    first), then patch000.dat, ce.dat, f2_res.dat, critter.dat, master.dat.

    That is the order fallout2-ce opens them in (each dbOpen goes in front).
    Mods that are folders named *.dat are searched like the data folder.
    """

    def __init__(self, game: Path, extra_dats: list[Path] | None = None):
        self.game = game
        self.sources: list[Path] = [game / "data"]
        order = game / "mods" / "mods_order.txt"
        if order.exists():
            names = []
            for line in order.read_text(encoding="latin-1").splitlines():
                if ";" in line or "#" in line or not line.strip():
                    continue
                names.append(line.strip())
            self.sources += [game / "mods" / n for n in reversed(names) if (game / "mods" / n).exists()]
        self.sources += [game / "patch000.dat", *(extra_dats or []), game / "mods" / "f2_res.dat",
                         game / "critter.dat", game / "master.dat"]
        self._index: dict[Path, dict[str, Entry]] = {}

    def _lookup(self, src: Path, name: str) -> bytes | None:
        if src.is_dir():
            p = src.joinpath(*name.lower().split("\\"))
            if p.is_file():
                return p.read_bytes()
            # Case-insensitive fallback for folders that keep original case.
            cur = src
            for part in name.split("\\"):
                hit = next((c for c in cur.iterdir() if c.name.lower() == part.lower()), None) if cur.is_dir() else None
                if hit is None:
                    return None
                cur = hit
            return cur.read_bytes() if cur.is_file() else None
        if not src.is_file():
            return None
        if src not in self._index:
            try:
                self._index[src] = read_index(src)
            except (OSError, struct.error, ValueError):
                self._index[src] = {}
        e = self._index[src].get(name.lower())
        return read_entry(src, e) if e else None

    def read(self, name: str) -> bytes | None:
        """The bytes the game would load for `name` (backslash path), or None."""
        for src in self.sources:
            data = self._lookup(src, name)
            if data is not None:
                return data
        return None
