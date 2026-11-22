"""Minimal editor for Fallout's INI-style files (fallout2.cfg, ddraw.ini).

configparser would drop comments and choke on duplicate keys, so this edits
lines in place: comments, ordering, unrelated lines and CRLF endings survive.
"""

from __future__ import annotations

import re
from pathlib import Path

_SECTION = re.compile(r"^\s*\[([^\]]+)\]")
_KEY = re.compile(r"^\s*([^;#=\s][^=]*?)\s*=")


class CfgFile:
    def __init__(self, path: Path):
        self.path = path
        raw = path.read_bytes().decode("latin-1") if path.exists() else ""
        self.newline = "\r\n" if "\r\n" in raw else "\n"
        self.lines = raw.splitlines()

    def _section_bounds(self, section: str) -> tuple[int, int] | None:
        start = None
        for i, line in enumerate(self.lines):
            m = _SECTION.match(line)
            if not m:
                continue
            if start is not None:
                return start, i
            if m.group(1).strip().lower() == section.lower():
                start = i
        return (start, len(self.lines)) if start is not None else None

    def get(self, section: str, key: str) -> str | None:
        bounds = self._section_bounds(section)
        if not bounds:
            return None
        for line in self.lines[bounds[0] + 1 : bounds[1]]:
            m = _KEY.match(line)
            if m and m.group(1).strip().lower() == key.lower():
                return line.split("=", 1)[1].split(";", 1)[0].strip()
        return None

    def set(self, section: str, key: str, value: str | int) -> None:
        value = str(value)
        bounds = self._section_bounds(section)
        if not bounds:
            if self.lines and self.lines[-1].strip():
                self.lines.append("")
            self.lines += [f"[{section}]", f"{key}={value}"]
            return
        start, end = bounds
        for i in range(start + 1, end):
            m = _KEY.match(self.lines[i])
            if m and m.group(1).strip().lower() == key.lower():
                self.lines[i] = f"{m.group(1).strip()}={value}"
                return
        # Insert after the section's last non-blank line.
        insert = end
        while insert > start + 1 and not self.lines[insert - 1].strip():
            insert -= 1
        self.lines.insert(insert, f"{key}={value}")

    def save(self) -> None:
        self.path.write_bytes((self.newline.join(self.lines) + self.newline).encode("latin-1"))
