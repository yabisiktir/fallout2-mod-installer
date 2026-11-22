"""Wine runtimes (CrossOver or standalone Wine) for the original engine + sfall."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from .ui import InstallError, info, interactive, warn

CROSSOVER_APPS = ("/Applications/CrossOver.app", "~/Applications/CrossOver.app")
WINE_APPS = ("Wine Stable.app", "Wine Staging.app", "Wine Devel.app")  # Gcenx / WineHQ builds
# sfall replaces ddraw.dll; Wine must load the game's copy, not its own builtin.
DLL_OVERRIDES = "ddraw=n,b"


@dataclass
class Runtime:
    kind: str          # "crossover" | "wine"
    wine: str          # path to the wine executable (CrossOver: its wrapper script)
    label: str
    bottle: str = ""   # crossover
    prefix: str = ""   # wine

    def to_state(self) -> dict:
        return asdict(self)

    @classmethod
    def from_state(cls, d: dict) -> "Runtime":
        return cls(**d)


def _crossover() -> Runtime | None:
    for app in CROSSOVER_APPS:
        app = Path(app).expanduser()
        wine = app / "Contents/SharedSupport/CrossOver/bin/wine"
        if wine.exists():
            ver = subprocess.run(["defaults", "read", str(app / "Contents/Info.plist"), "CFBundleShortVersionString"],
                                 capture_output=True, text=True).stdout.strip()
            return Runtime("crossover", str(wine), f"CrossOver {ver}".strip())
    return None


def _standalone() -> Runtime | None:
    candidates: list[Path] = []
    for base in ("/Applications", "~/Applications"):
        for app in WINE_APPS:
            candidates.append(Path(base).expanduser() / app / "Contents/Resources/wine/bin/wine")
    for name in ("wine", "wine64"):
        if p := shutil.which(name):
            candidates.append(Path(p))
    for wine in candidates:
        if wine.exists():
            ver = subprocess.run([str(wine), "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
            return Runtime("wine", str(wine), ver or "wine")
    return None


def detect() -> list[Runtime]:
    return [r for r in (_crossover(), _standalone()) if r]


def choose(preference: str) -> Runtime:
    """preference: auto | crossover | wine | /path/to/wine"""
    if preference not in ("auto", "crossover", "wine"):
        p = Path(preference).expanduser()
        if not p.exists():
            raise InstallError(f"Wine executable not found: {p}")
        if "CrossOver.app" in str(p):
            return Runtime("crossover", str(p), "CrossOver")
        return Runtime("wine", str(p), p.name)

    found = detect()
    if preference != "auto":
        found = [r for r in found if r.kind == preference]
    if not found:
        hint = ("Install CrossOver, or standalone Wine from Gcenx's tap:\n"
                "    brew install --cask gcenx/wine/wine-stable\n"
                "  (Homebrew's own wine casks were disabled for failing Gatekeeper), "
                "or pass --wine /path/to/wine.")
        what = {"auto": "CrossOver or Wine", "crossover": "CrossOver", "wine": "a standalone Wine"}[preference]
        raise InstallError(f"Couldn't find {what}. {hint}")
    if len(found) == 1:
        return found[0]
    if not interactive():
        raise InstallError("Found both " + " and ".join(r.label for r in found) +
                           "; pick one with --wine crossover or --wine wine (or `f2install config wine ...`).")
    print("\nWhich Windows runtime should run the game?")
    for i, r in enumerate(found, 1):
        print(f"  {i}) {r.label}  ({r.wine})")
    while True:
        ans = input(f"Choose 1-{len(found)} [1]: ").strip() or "1"
        if ans.isdigit() and 1 <= int(ans) <= len(found):
            return found[int(ans) - 1]


def prepare(rt: Runtime, profile_id: str, prefixes_dir: Path) -> Runtime:
    """Create (or reuse) the CrossOver bottle / Wine prefix this profile runs in."""
    if rt.kind == "crossover":
        rt.bottle = f"f2install-{profile_id}"
        cxbottle = Path(rt.wine).with_name("cxbottle")
        bottles = Path("~/Library/Application Support/CrossOver/Bottles").expanduser()
        if (bottles / rt.bottle).is_dir():
            info(f"using existing CrossOver bottle '{rt.bottle}'")
            return rt
        info(f"creating CrossOver bottle '{rt.bottle}' (Windows 10, 64-bit)")
        r = subprocess.run([str(cxbottle), "--bottle", rt.bottle, "--create", "--template", "win10_64",
                            "--description", "Fallout 2 (created by f2install)"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise InstallError(f"cxbottle failed: {(r.stderr or r.stdout).strip()}")
        return rt

    prefix = prefixes_dir / profile_id
    rt.prefix = str(prefix)
    if (prefix / "system.reg").exists():
        info(f"using existing Wine prefix {prefix}")
        return rt
    info(f"creating Wine prefix {prefix}")
    prefix.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "WINEPREFIX": str(prefix), "WINEDEBUG": "-all", "WINEDLLOVERRIDES": "mscoree,mshtml="}
    r = subprocess.run([rt.wine, "wineboot", "--init"], env=env, capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not (prefix / "system.reg").exists():
        raise InstallError(f"wineboot failed: {(r.stderr or r.stdout).strip()[-500:]}")
    wineserver = Path(rt.wine).with_name("wineserver")
    if wineserver.exists():
        subprocess.run([str(wineserver), "-w"], env=env, timeout=120)
    return rt


def launch_command(rt: Runtime, game: Path, exe: str = "fallout2.exe") -> tuple[list[str], dict[str, str]]:
    """argv and extra environment that start the game with sfall's ddraw.dll."""
    if rt.kind == "crossover":
        # A plain argument is converted from a macOS path; --cx-app would look inside drive_c instead.
        argv = [rt.wine, "--bottle", rt.bottle, "--workdir", str(game), "--dll", DLL_OVERRIDES, str(game / exe)]
        return argv, {}
    env = {"WINEPREFIX": rt.prefix, "WINEDLLOVERRIDES": DLL_OVERRIDES, "WINEDEBUG": "-all"}
    return [rt.wine, str(game / exe)], env


def launch(rt: Runtime, game: Path) -> None:
    argv, env = launch_command(rt, game)
    subprocess.Popen(argv, cwd=game, env={**os.environ, **env}, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def write_launcher(rt: Runtime, game: Path, app: Path, title: str) -> Path:
    """A double-clickable .app (compiled AppleScript) that starts the game; Dock-friendly."""
    argv, env = launch_command(rt, game)
    cmd = " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
    cmd = f"cd {shlex.quote(str(game))} && {cmd} {' '.join(shlex.quote(a) for a in argv)} >/dev/null 2>&1 &"
    script = f'do shell script "{cmd.replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}"'
    if app.exists():
        shutil.rmtree(app)
    r = subprocess.run(["osacompile", "-o", str(app), "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        warn(f"could not create {app.name}: {r.stderr.strip()}; use `f2install play` instead")
    else:
        subprocess.run(["defaults", "write", str(app / "Contents/Info"), "CFBundleName", title], capture_output=True)
    return app
