"""Console output helpers: steps, warnings, prompts and a download progress bar."""

from __future__ import annotations

import os
import sys

_COLOR = sys.stderr.isatty() and os.environ.get("NO_COLOR") is None


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


class InstallError(Exception):
    """A user-facing failure; the CLI prints the message without a traceback."""


def step(msg: str) -> None:
    print(_c("1;36", "==> ") + _c("1", msg), file=sys.stderr)


def info(msg: str) -> None:
    print("    " + msg, file=sys.stderr)


def warn(msg: str) -> None:
    print(_c("1;33", "warning: ") + msg, file=sys.stderr)


def ok(msg: str) -> None:
    print(_c("1;32", "==> ") + msg, file=sys.stderr)


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def confirm(question: str, default: bool = False) -> bool:
    """Ask a yes/no question. Non-interactive sessions get the default."""
    if not interactive():
        return default
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        ans = input(f"{question} {hint} ").strip().lower()
        if not ans:
            return default
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


class Progress:
    """Single-line progress bar on stderr; silent when stderr is not a terminal."""

    def __init__(self, label: str, total: int | None):
        self.label, self.total, self.done = label, total, 0
        self.enabled = sys.stderr.isatty()
        self._last = -1

    def update(self, n: int) -> None:
        self.done += n
        if not self.enabled:
            return
        if self.total:
            pct = int(self.done * 100 / self.total)
            if pct == self._last:
                return
            self._last = pct
            bar = "#" * (pct // 4)
            line = f"    {self.label} [{bar:<25}] {pct:3d}% of {human_size(self.total)}"
        else:
            line = f"    {self.label} {human_size(self.done)}"
        print("\r" + line, end="", file=sys.stderr, flush=True)

    def close(self) -> None:
        if self.enabled:
            print(file=sys.stderr)
