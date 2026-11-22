"""Reader for Fallout 1 DAT archives (DAT1), used to unpack Fallout 1's master.dat.

Ported from fallout1-ce (src/plib/db/db.cc, assoc.cc, lzss.cc). Layout, all
integers big-endian uint32:

    root table:  count, max, datasize, (ptr)
                 count x [u8 len][dir name][datasize bytes]
    per dir:     count, max, datasize=16, (ptr)
                 count x [u8 len][file name][flags][offset][length][packed]

flags & 0xF0: 0/16 = whole file LZSS (`packed` input bytes), 32 = stored,
64 = chunked: u16 headers, high bit set = stored chunk, else an LZSS chunk.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable

from .ui import InstallError, Progress


@dataclass(frozen=True)
class Entry:
    path: str      # upper-case, backslash-separated, e.g. ART\CRITTERS\HANPWR.FRM
    flags: int
    offset: int
    length: int
    packed: int


def _u32(f: BinaryIO) -> int:
    b = f.read(4)
    if len(b) != 4:
        raise InstallError("Truncated DAT1 index")
    return struct.unpack(">I", b)[0]


def _name(f: BinaryIO) -> str:
    n = f.read(1)
    if not n:
        raise InstallError("Truncated DAT1 index")
    return f.read(n[0]).decode("latin-1")


def looks_like_dat2(path: Path) -> bool:
    """Fallout 2 DATs end with [tree size][file size] (little-endian)."""
    size = path.stat().st_size
    if size < 8:
        return False
    with open(path, "rb") as f:
        f.seek(-4, 2)
        return struct.unpack("<I", f.read(4))[0] == size


def read_index(path: Path) -> dict[str, Entry]:
    if looks_like_dat2(path):
        raise InstallError(f"{path} is a Fallout 2 DAT; Fo1in2 needs Fallout 1's master.dat")
    size = path.stat().st_size
    entries: dict[str, Entry] = {}
    with open(path, "rb") as f:
        count, _max, datasize, _ptr = (_u32(f) for _ in range(4))
        if count > 10000 or datasize > 64:
            raise InstallError(f"{path.name} is not a Fallout 1 DAT file")
        dirs = []
        for _ in range(count):
            dirs.append(_name(f))
            f.read(datasize)
        for d in dirs:
            n, _max, dsize, _ptr = (_u32(f) for _ in range(4))
            if dsize != 16:
                raise InstallError(f"{path.name}: unexpected DAT1 entry size {dsize}")
            for _ in range(n):
                name = _name(f)
                flags, offset, length, packed = (_u32(f) for _ in range(4))
                if offset + (packed if flags & 0xF0 in (0, 16, 64) else length) > size:
                    raise InstallError(f"{path.name}: entry {name} points past the end of the file")
                full = name if d in (".", "") else f"{d}\\{name}"
                entries[full.upper()] = Entry(full.upper(), flags, offset, length, packed)
    return entries


def lzss_decode(data: bytes | memoryview) -> bytearray:
    """Fallout's LZSS: 4 KB ring buffer starting at 4078, prefilled with spaces;
    flag bits LSB-first, 1 = literal, 0 = (12-bit offset, 4-bit length + 3)."""
    ring = bytearray(b" " * 4078 + b"\0" * 18)
    r = 4078
    out = bytearray()
    append = out.append
    i, n = 0, len(data)
    while i < n:
        flags = data[i]
        i += 1
        for bit in range(8):
            if i >= n:
                break
            if flags & (1 << bit):
                c = data[i]
                i += 1
                append(c)
                ring[r] = c
                r = (r + 1) & 0xFFF
            else:
                if i + 1 >= n:
                    i = n
                    break
                lo, hi = data[i], data[i + 1]
                i += 2
                off = lo | ((hi & 0xF0) << 4)
                for k in range((hi & 0x0F) + 3):
                    c = ring[(off + k) & 0xFFF]
                    append(c)
                    ring[r] = c
                    r = (r + 1) & 0xFFF
    return out


def read_entry(f: BinaryIO, e: Entry) -> bytes:
    f.seek(e.offset)
    kind = e.flags & 0xF0
    if kind == 32:
        data = f.read(e.length)
    elif kind in (0, 16):
        data = bytes(lzss_decode(f.read(e.packed)))
    elif kind == 64:
        raw = memoryview(f.read(e.packed))
        out = bytearray()
        i = 0
        while len(out) < e.length and i + 2 <= len(raw):
            (hdr,) = struct.unpack_from(">H", raw, i)
            i += 2
            if hdr & 0x8000:
                n = hdr & 0x7FFF
                out += raw[i : i + n]
            else:
                n = hdr
                out += lzss_decode(raw[i : i + n])
            i += n
        data = bytes(out)
    else:
        raise InstallError(f"{e.path}: unknown DAT1 compression flags {e.flags:#x}")
    if len(data) != e.length:
        raise InstallError(f"{e.path}: decoded {len(data)} bytes, expected {e.length}")
    return data


def extract(dat: Path, names: Iterable[str], dest: Path) -> int:
    """Extract `names` (DAT paths, any case, either slash) into `dest`, lowercased.

    Returns the number of files written; raises if any requested file is missing.
    """
    index = read_index(dat)
    wanted = [n.strip().replace("/", "\\").upper() for n in names if n.strip()]
    missing = [n for n in wanted if n not in index]
    if missing:
        raise InstallError(
            f"{dat.name} is missing {len(missing)} files Fo1in2 needs (e.g. {missing[0]}). "
            "Use an unmodified Fallout 1 master.dat."
        )
    dest = dest.resolve()
    prog = Progress(f"unpacking {dat.name}", sum(index[n].length for n in wanted))
    with open(dat, "rb") as f:
        for n in wanted:
            e = index[n]
            target = (dest / n.replace("\\", "/").lower()).resolve()
            if not target.is_relative_to(dest):
                raise InstallError(f"unsafe path in {dat.name}: {n}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(read_entry(f, e))
            prog.update(e.length)
    prog.close()
    return len(wanted)
