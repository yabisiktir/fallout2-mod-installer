"""f2install command-line interface."""

from __future__ import annotations

import argparse
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from . import __version__, config, installer, wine
from .files import which
from .mods import load_manifest
from .ui import InstallError, human_size, info, ok, step, warn


def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="f2install", description="Install Fallout 2 (+ Restoration Project, Fallout 1 in 2) on macOS, with fallout2-ce or CrossOver/Wine.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--root", help="folder for profiles and downloads (default from config: ~/Games/Fallout2)")
    sub = p.add_subparsers(dest="command", required=True)

    i = sub.add_parser("install", help="build a profile from the GOG installer(s)")
    src = i.add_mutually_exclusive_group()
    src.add_argument("--gog-installer", metavar="EXE", help="GOG offline installer, setup_fallout_2_*.exe")
    src.add_argument("--game-dir", metavar="DIR", help="existing *vanilla* Fallout 2 folder to copy instead")
    i.add_argument("--profile", choices=sorted(installer.PROFILES), default="ce-rp")
    mods = i.add_mutually_exclusive_group()
    mods.add_argument("--mods", type=_csv, metavar="ID,ID", help="optional mods to add (see `f2install mods`)")
    mods.add_argument("--all-mods", action="store_true", help="add every optional mod that works with the profile")
    mods.add_argument("--no-mods", dest="mods", action="store_const", const=[], help="only the profile's required mods")
    f1 = i.add_mutually_exclusive_group()
    f1.add_argument("--f1-installer", metavar="EXE", help="ce-fo1in2: Fallout 1 GOG offline installer, setup_fallout_*.exe")
    f1.add_argument("--f1-master-dat", metavar="FILE", help="ce-fo1in2: master.dat from an existing Fallout 1 install")
    i.add_argument("--fo1in2-extras", type=_csv, metavar="NAME,NAME",
                   help="ce-fo1in2: enable bundled mini-mods, e.g. InterfaceUpscaled,ShowLootWeight,fo1_robodog")
    i.add_argument("--wine", metavar="auto|crossover|wine|PATH",
                   help="wine-rp: which Windows runtime to use (default from config: auto, asks if both are installed)")
    i.add_argument("--resolution", metavar="WxH", help="window size, or 'auto' for the display's logical size")
    i.add_argument("--scale", type=int, choices=(1, 2, 3, 4), help="pixel scale (2 suits Retina MacBooks; wine-rp: 1 or 2)")
    i.add_argument("--windowed", type=int, choices=(0, 1, 2), help="0 fullscreen, 1 windowed, 2 borderless")
    i.add_argument("--force", action="store_true", help="reinstall over an existing profile (keeps saves and a backup)")
    i.add_argument("--dry-run", action="store_true", help="resolve versions and show the plan without changing anything")
    i.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")

    u = sub.add_parser("update", help="update fallout2-ce to the latest nightly (ce profiles); report mod updates")
    u.add_argument("--profile", choices=sorted(installer.PROFILES), default="ce-rp")
    u.add_argument("--check", action="store_true", help="only report what would change")

    pl = sub.add_parser("play", help="launch a profile")
    pl.add_argument("--profile", choices=sorted(installer.PROFILES), default="ce-rp")

    sub.add_parser("mods", help="list known mods, their profiles and engine compatibility")
    sub.add_parser("doctor", help="check that required tools are available")

    c = sub.add_parser("config", help="show or change settings")
    c.add_argument("key", nargs="?", choices=sorted(config.DEFAULTS))
    c.add_argument("value", nargs="?")
    return p


def cmd_install(args, cfg) -> None:
    plan = installer.make_plan(args, cfg)
    step("Plan")
    info(f"profile:  {plan.profile.id} ({plan.profile.description})")
    info(f"target:   {plan.dest}")
    info(f"base:     {plan.installer or plan.game_dir}")
    if plan.profile.needs_f1:
        info(f"fallout1: {plan.f1_installer or plan.f1_master_dat}")
    if plan.engine_asset:
        info(f"engine:   {plan.engine_asset.name} @ {plan.engine_asset.tag}")
    else:
        info(f"engine:   fallout2.exe + sfall (from RPU) on {plan.runtime.label}")
    info("mods:     " + ", ".join(f"{m.id} {a.tag}" for m, a in plan.mods))
    if args.dry_run:
        ok("dry run: nothing changed")
        return
    if not args.yes and sys.stdin.isatty():
        from .ui import confirm
        if not confirm("Proceed?", default=True):
            return
    app = installer.install(plan)
    ok(f"Installed to {plan.dest}")
    info(f"play:   f2install play --profile {plan.profile.id}   (or open \"{app}\")")
    info(f"saves:  {plan.game / 'data' / 'savegame'}")
    if plan.profile.engine == "wine":
        info(f"tweak:  {plan.dest / 'mods'}/*.ini, {plan.dest / 'ddraw.ini'} (sfall), {plan.dest / 'f2_res.ini'} (screen)")
        info("Dock:   drag the launcher app to the Dock; it can live anywhere.")
    elif plan.profile.id == "ce-fo1in2":
        info(f"tweak:  {plan.game / 'config' / 'fo1_settings.ini'} (before starting a game), {plan.game / 'Fallout2.cfg'}")
    else:
        info(f"tweak:  {plan.dest / 'mods'}/*.ini, {plan.dest / 'fallout2.cfg'}")
    if any(m.id == "rpu" for m, _ in plan.mods):
        info("RPU needs a NEW game; saves from vanilla won't carry its restored content.")


def cmd_mods(_args, _cfg) -> None:
    m = load_manifest()
    label = {"full": "yes", "partial": "partial", "unsupported": "no"}
    print(f"{'id':<18} {'kind':<6} {'CE':<8} {'Wine':<8} {'profiles':<26} name")
    for mod in m["mods"]:
        print(f"{mod.id:<18} {mod.kind:<6} {label.get(mod.ce, mod.ce):<8} {label.get(mod.wine, mod.wine):<8} "
              f"{','.join(mod.profiles):<26} {mod.name}")
        print(f"{'':<69} {mod.notes}")


def cmd_doctor(_args, cfg) -> None:
    good = True
    info(f"macOS {platform.mac_ver()[0]} on {platform.machine()}, Python {platform.python_version()}")
    for tool, hint in [("innoextract", "brew install innoextract"), ("hdiutil", "part of macOS"),
                       ("ditto", "part of macOS"), ("xattr", "part of macOS")]:
        path = which(tool)
        if path:
            ver = ""
            if tool == "innoextract":
                ver = subprocess.run([tool, "--version"], capture_output=True, text=True).stdout.splitlines()[0]
            info(f"ok       {tool} {ver}")
        else:
            good = False
            warn(f"missing  {tool} ({hint})")
    runtimes = wine.detect()
    for rt in runtimes:
        info(f"ok       {rt.label} ({rt.wine})")
    if not runtimes:
        info("none     CrossOver/Wine (only needed for the wine-rp profile)")
    root = config.root_dir(cfg)
    probe = root if root.exists() else root.parent if root.parent.exists() else root.home()
    info(f"root     {root} ({human_size(shutil.disk_usage(probe).free)} free)")
    (ok if good else warn)("ready" if good else "fix the items above before installing")


def cmd_config(args, _cfg) -> None:
    if args.key and args.value is not None:
        config.save_value(args.key, args.value)
        ok(f"{args.key} = {args.value}  ({config.CONFIG_PATH})")
        return
    cfg = config.load()
    for k, v in cfg.items():
        if not args.key or k == args.key:
            print(f"{k} = {v}")


def cmd_play(args, cfg) -> None:
    dest = config.root_dir(cfg, args.root) / args.profile
    state = config.read_state(dest)
    if not state:
        raise InstallError(f"Profile {args.profile} is not installed in {dest.parent}")
    if state.get("engine", {}).get("kind") == "wine":
        game = dest / Path(state["app"]).parent
        wine.launch(wine.Runtime.from_state(state["engine"]["runtime"]), game)
        ok("starting Fallout 2 under " + state["engine"]["runtime"]["label"])
        return
    subprocess.run(["open", str(dest / state["app"])], check=True)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if sys.platform != "darwin" and args.command in ("install", "update", "play"):
        print("f2install targets macOS.", file=sys.stderr)
        return 2
    cfg = config.load()
    try:
        if args.command == "install":
            cmd_install(args, cfg)
        elif args.command == "update":
            installer.update(config.root_dir(cfg, args.root) / args.profile, check_only=args.check)
        elif args.command == "play":
            cmd_play(args, cfg)
        elif args.command == "mods":
            cmd_mods(args, cfg)
        elif args.command == "doctor":
            cmd_doctor(args, cfg)
        elif args.command == "config":
            cmd_config(args, cfg)
    except InstallError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted; partial downloads resume on the next run", file=sys.stderr)
        return 130
    return 0
