"""fallout2-ce engine install and configuration."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .cfgfile import CfgFile
from .files import find_ci, mounted_dmg
from .ui import InstallError, info, warn


def install_app(dmg: Path, game: Path, app_name: str) -> Path:
    """Copy the CE .app out of its DMG into the game directory.

    The app's Info.plist sets SDL_FILESYSTEM_BASE_DIR_TYPE=parent, so CE reads
    master.dat etc. from the folder that contains the .app; ce.dat ships inside
    the bundle's Resources.
    """
    target = game / app_name
    with mounted_dmg(dmg) as mnt:
        src = mnt / app_name
        if not src.is_dir():
            apps = [p.name for p in mnt.glob("*.app")]
            if len(apps) != 1:
                raise InstallError(f"{dmg.name}: expected {app_name}, found {apps or 'no apps'}")
            src = mnt / apps[0]
            target = game / apps[0]
        if target.exists():
            shutil.rmtree(target)
        # ditto keeps the code signature, extended attributes and symlinks intact.
        r = subprocess.run(["ditto", str(src), str(target)], capture_output=True, text=True)
        if r.returncode != 0:
            raise InstallError(f"Copying {src.name} failed: {r.stderr.strip()}")
    # Files fetched by urllib aren't quarantined, but clear it in case the cache was
    # filled by a browser download.
    subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(target)], capture_output=True)
    return target


def app_version(app: Path) -> str:
    plist = app / "Contents" / "Info.plist"
    r = subprocess.run(
        ["/usr/libexec/PlistBuddy", "-c", "Print :CFBundleShortVersionString", str(plist)],
        capture_output=True, text=True,
    )
    return r.stdout.strip() or "unknown"


@dataclass
class ScreenSettings:
    width: int
    height: int
    scale: int = 2
    windowed: int = 2  # 0 fullscreen, 1 windowed, 2 borderless fullscreen

    @classmethod
    def parse(cls, resolution: str | None, scale: int | None, windowed: int | None) -> "ScreenSettings":
        if resolution in (None, "auto"):
            w, h = detect_resolution()
        else:
            m = re.fullmatch(r"(\d+)x(\d+)", resolution)
            if not m:
                raise InstallError(f"Resolution must look like 1710x1107, got '{resolution}'")
            w, h = int(m[1]), int(m[2])
        s = cls(w, h)
        if scale is not None:
            s.scale = scale
        if windowed is not None:
            s.windowed = windowed
        if s.width // s.scale < 640 or s.height // s.scale < 480:
            warn(
                f"{s.width}x{s.height} at scale {s.scale} renders at {s.width // s.scale}x{s.height // s.scale}, "
                "below the game's 640x480 minimum; using scale 1"
            )
            s.scale = 1
        return s


def detect_resolution() -> tuple[int, int]:
    """Logical ("looks like") resolution of the main display, e.g. 1710x1107 on a Retina MacBook."""
    try:
        out = subprocess.run(
            ["system_profiler", "SPDisplaysDataType", "-json"], capture_output=True, text=True, timeout=20
        ).stdout
        for gpu in json.loads(out).get("SPDisplaysDataType", []):
            for d in gpu.get("spdisplays_ndrvs", []):
                if d.get("spdisplays_main") == "spdisplays_yes":
                    m = re.match(r"(\d+)\s*x\s*(\d+)", d.get("_spdisplays_resolution", ""))
                    if m:
                        return int(m[1]), int(m[2])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    warn("could not detect display resolution; using 1280x960")
    return 1280, 960


def configure(game: Path, screen: ScreenSettings) -> None:
    cfg_path = find_ci(game, "fallout2.cfg") or game / "fallout2.cfg"
    cfg = CfgFile(cfg_path)
    cfg.set("screen", "resolution_x", screen.width)
    cfg.set("screen", "resolution_y", screen.height)
    cfg.set("screen", "scale", screen.scale)
    cfg.set("screen", "windowed", screen.windowed)
    cfg.save()
    info(
        f"screen: {screen.width}x{screen.height}, scale {screen.scale} "
        f"(game renders at {screen.width // screen.scale}x{screen.height // screen.scale}), "
        f"{['fullscreen', 'windowed', 'borderless'][screen.windowed]}"
    )


def configure_hrp(game: Path, screen: ScreenSettings) -> None:
    """Screen settings for the original engine: Mash's hi-res patch (f2_res.ini, shipped by RPU).

    DX9 mode (GRAPHICS_MODE=2) is what Inventory Filter recommends and what Wine renders
    most reliably; sfall's own graphics modes stay off (ddraw.ini [Graphics] Mode=0) so the
    hi-res patch owns the screen. Scaling is only 1x or 2x (SCALE_2X), which needs at
    least 1280x960.
    """
    ini = find_ci(game, "f2_res.ini")
    if ini is None:
        raise InstallError("f2_res.ini not found; the hi-res patch (shipped with RPU) is missing")
    scale2x = 1 if screen.scale >= 2 else 0
    if screen.scale > 2:
        warn(f"the hi-res patch only scales 1x or 2x; using 2x instead of {screen.scale}x")
    if scale2x and (screen.width < 1280 or screen.height < 960):
        warn(f"{screen.width}x{screen.height} is below the 1280x960 that SCALE_2X needs; using 1x")
        scale2x = 0
    cfg = CfgFile(ini)
    cfg.set("MAIN", "GRAPHICS_MODE", 2)
    cfg.set("MAIN", "SCR_WIDTH", screen.width)
    cfg.set("MAIN", "SCR_HEIGHT", screen.height)
    cfg.set("MAIN", "SCALE_2X", scale2x)
    cfg.set("MAIN", "WINDOWED", 1 if screen.windowed else 0)
    cfg.set("MAIN", "WINDOWED_FULLSCREEN", 1 if screen.windowed == 2 else 0)
    cfg.save()
    if (ddraw := find_ci(game, "ddraw.ini")) is not None:
        d = CfgFile(ddraw)
        d.set("Graphics", "Mode", 0)
        d.save()
    f = 2 if scale2x else 1
    info(
        f"screen: {screen.width}x{screen.height}, scale {f} (game renders at {screen.width // f}x{screen.height // f}), "
        f"{['fullscreen', 'windowed', 'borderless'][screen.windowed]}, DirectX 9"
    )
