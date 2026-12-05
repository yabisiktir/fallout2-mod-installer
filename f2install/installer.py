"""Profile definitions and the install / update workflows."""

from __future__ import annotations

import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import config, dat1, engine, gog, nexus, savegame, wine
from .dat2 import GameFiles
from .files import which
from .github import Asset, download, find_asset, find_repo_file, version_tuple
from .mods import Mod, apply_steps, load_manifest
from .ui import InstallError, confirm, human_size, info, interactive, ok, step, warn


@dataclass(frozen=True)
class Profile:
    id: str
    description: str
    engine: str                   # "ce" (fallout2-ce app) or "wine" (original exe + sfall under Wine)
    required_mods: tuple[str, ...]
    game_subdir: str = ""         # where the .app, its config and saves live, relative to the profile
    needs_f1: bool = False        # requires Fallout 1's master.dat


PROFILES = {
    "ce-rp": Profile("ce-rp", "fallout2-ce nightly + Restoration Project (+ optional CE-compatible mods)", "ce", ("rpu",)),
    "ce-fo1in2": Profile("ce-fo1in2", "fallout2-ce nightly + Fallout 1 in 2 (Fallout Et Tu)", "ce", ("fo1in2",),
                         game_subdir="Fallout1in2", needs_f1=True),
    "wine-rp": Profile("wine-rp", "original engine + sfall under CrossOver/Wine + Restoration Project (+ optional sfall mods)",
                       "wine", ("rpu",)),
}

LAUNCHER_APP = "Fallout 2 (Wine).app"


def resolve(m: Mod, optional: set[str] | None = None) -> list[Asset]:
    """The archive(s) a mod installs from. Nexus mods can have several files; optional
    ones are included only if named in `optional` ("<mod>:<key>") or "<mod>:*"."""
    if m.from_nexus:
        src = m.source
        files = nexus.mod_files(src["game"], src["mod_id"])
        out = []
        for f in src["files"]:
            if f.get("optional") and not (optional and ({f"{m.id}:{f['key']}", f"{m.id}:*"} & optional)):
                continue
            spec = nexus.FileSpec(f["name"], tuple(f.get("categories", nexus.FileSpec.categories)), f["key"])
            out.append(nexus.resolve(src["game"], src["mod_id"], spec, files))
        return out
    if m.source:
        return [find_repo_file(m.repo, m.source["path"], m.source.get("tag_pattern", ".*"))]
    return [find_asset(m.repo, m.asset)]


def fetch(asset: Asset, cache: Path) -> Path:
    return nexus.download(asset, cache) if asset.source == "nexus" else download(asset, cache)


def archives_for(assets: list[Asset], paths: list[Path]) -> dict[str, Path]:
    return {(a.meta or {}).get("key", "") or a.name: p for a, p in zip(assets, paths)}


@dataclass
class Plan:
    profile: Profile
    dest: Path
    cache: Path
    engine_asset: Asset | None        # fallout2-ce DMG (ce profiles only)
    mods: list[tuple[Mod, list[Asset]]]
    installer: Path | None
    game_dir: Path | None
    screen: engine.ScreenSettings
    f1_installer: Path | None = None
    f1_master_dat: Path | None = None
    fo1in2_extras: list[str] = field(default_factory=list)
    runtime: wine.Runtime | None = None  # wine profiles only

    @property
    def game(self) -> Path:
        return self.dest / self.profile.game_subdir


def choose_mods(manifest: dict, profile: Profile, requested: list[str] | None, all_mods: bool) -> list[Mod]:
    """Pick mods for a profile, then add whatever they require, in catalog order."""
    chosen = _pick(manifest, profile, requested, all_mods)
    catalog: dict[str, Mod] = {m.id: m for m in manifest["mods"]}
    wanted = {m.id for m in chosen}
    todo = list(chosen)
    while todo:
        m = todo.pop()
        for dep in m.requires:
            d = catalog.get(dep)
            if d is None or profile.id not in d.profiles:
                raise InstallError(f"{m.name} requires '{dep}', which isn't available for {profile.id}")
            if dep not in wanted:
                info(f"{m.name} requires {d.name}; adding it")
                wanted.add(dep)
                todo.append(d)
    return [m for m in manifest["mods"] if m.id in wanted]


def _pick(manifest: dict, profile: Profile, requested: list[str] | None, all_mods: bool) -> list[Mod]:
    catalog: dict[str, Mod] = {m.id: m for m in manifest["mods"]}
    chosen = [catalog[i] for i in profile.required_mods]
    optional = [m for m in manifest["mods"] if m.id not in profile.required_mods and profile.id in m.profiles]

    if requested is not None:
        for mid in requested:
            if mid not in catalog:
                raise InstallError(f"Unknown mod '{mid}'. See `f2install mods`.")
            m = catalog[mid]
            if profile.id not in m.profiles:
                raise InstallError(f"{m.name} isn't available for the {profile.id} profile (only: {', '.join(m.profiles)})")
            if not m.ok_for(profile.engine):
                raise InstallError(f"{m.name} does not work with the {profile.id} profile: {m.notes}")
            if m.compat(profile.engine) == "partial":
                warn(f"{m.name} may not fully work here (not confirmed for this engine): {m.notes}")
            if m not in chosen:
                chosen.append(m)
        return chosen

    for m in optional:
        if not m.ok_for(profile.engine):
            continue
        partial = m.compat(profile.engine) == "partial"
        if all_mods and m.from_nexus:
            continue  # needs a Nexus account and can be large: only when asked for by name
        if all_mods:
            if partial:
                warn(f"{m.name} may not fully work here (not confirmed for this engine): {m.notes}")
            chosen.append(m)
        elif interactive():
            tag = (" (partial support)" if partial else "") + (" [Nexus Mods]" if m.from_nexus else "")
            print(f"\n{m.name}{tag}\n  {m.notes}")
            if confirm(f"Install {m.name}?", default=False):
                chosen.append(m)
    return chosen


def _f1_inputs(args, profile: Profile) -> tuple[Path | None, Path | None]:
    f1_inst = getattr(args, "f1_installer", None)
    f1_dat = getattr(args, "f1_master_dat", None)
    if not profile.needs_f1:
        if f1_inst or f1_dat or getattr(args, "fo1in2_extras", None):
            raise InstallError("--f1-* and --fo1in2-extras only apply to --profile ce-fo1in2")
        return None, None
    if f1_inst:
        p = Path(f1_inst).expanduser().resolve()
        if not p.is_file():
            raise InstallError(f"Fallout 1 installer not found: {p}")
        return p, None
    if f1_dat:
        p = Path(f1_dat).expanduser().resolve()
        if not p.is_file():
            raise InstallError(f"Fallout 1 master.dat not found: {p}")
        dat1.read_index(p)  # fail now, not after an hour of downloads, if it's the wrong file
        return None, p
    raise InstallError("The ce-fo1in2 profile needs Fallout 1: pass --f1-installer setup_fallout_*.exe "
                       "(GOG offline installer) or --f1-master-dat /path/to/Fallout1/master.dat")


def make_plan(args, cfg: dict) -> Plan:
    profile = PROFILES[args.profile]
    root = config.root_dir(cfg, args.root)
    dest = root / profile.id

    if args.gog_installer:
        installer, game_dir = Path(args.gog_installer).expanduser().resolve(), None
        if not installer.is_file():
            raise InstallError(f"Installer not found: {installer}")
    elif args.game_dir:
        installer, game_dir = None, Path(args.game_dir).expanduser().resolve()
        gog.validate_game_dir(game_dir)
    else:
        raise InstallError("Pass --gog-installer setup_fallout_2_*.exe (or --game-dir for an existing vanilla install)")
    f1_installer, f1_master_dat = _f1_inputs(args, profile)

    if dest.exists() and not args.force:
        raise InstallError(f"{dest} already exists. Use `f2install update`, or --force to reinstall (the old folder is kept as a backup).")

    manifest = load_manifest()
    runtime = None
    if profile.engine == "wine":
        runtime = wine.choose(getattr(args, "wine", None) or str(cfg.get("wine", "auto")))
        info(f"runtime: {runtime.label} ({runtime.wine})")
    step("Resolving releases")
    engine_asset = None
    if profile.engine == "ce":
        e = manifest["engine"]
        engine_asset = find_asset(e["repo"], e["asset"], tag=e["tag"], fallback_latest=e.get("fallback") == "latest")
        info(f"{e['name']}: {engine_asset.name} ({engine_asset.tag}, built {engine_asset.published[:10]})")

    mods = choose_mods(manifest, profile, args.mods, args.all_mods)
    if any(m.from_nexus for m in mods):
        nexus.require_key()
    optional = set(getattr(args, "nexus_optional", None) or [])
    resolved = []
    for m in mods:
        assets = resolve(m, optional)
        a = assets[0]
        if m.min_version and version_tuple(a.tag) < version_tuple(m.min_version):
            raise InstallError(f"{m.name} {a.tag} is older than the CE-compatible minimum {m.min_version}")
        for a in assets:
            label = f" [{a.meta['display']}]" if a.source == "nexus" else ""
            info(f"{m.name}{label}: {a.name} ({a.tag}, {human_size(a.size)})")
        resolved.append((m, assets))

    screen = engine.ScreenSettings.parse(
        args.resolution or str(cfg["resolution"]),
        args.scale if args.scale is not None else int(cfg["scale"]),
        args.windowed if args.windowed is not None else int(cfg["windowed"]),
    )
    return Plan(profile, dest, root / "downloads", engine_asset, resolved, installer, game_dir, screen,
                f1_installer, f1_master_dat, list(getattr(args, "fo1in2_extras", None) or []), runtime)


def preflight(plan: Plan) -> None:
    tools = ("hdiutil", "ditto", "xattr") if plan.profile.engine == "ce" else ("bsdtar", "osacompile")
    missing = [t for t in tools if not which(t)]
    if (plan.installer or plan.f1_installer) and not which("innoextract"):
        missing.append("innoextract (brew install innoextract)")
    if missing:
        raise InstallError("Missing required tools: " + ", ".join(missing))

    downloads = sum(a.size for _, assets in plan.mods for a in assets) + (plan.engine_asset.size if plan.engine_asset else 0)
    # Cached archives + the extracted game (~600 MB base + roughly the archive sizes again),
    # plus a temporary Fallout 1 unpack when installing from its installer.
    need = downloads * 2 + 700 * 1024**2 + (700 * 1024**2 if plan.f1_installer else 0)
    plan.dest.parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(plan.dest.parent).free
    info(f"needs up to {human_size(need)}, {human_size(free)} free")
    if free < need:
        raise InstallError(f"Not enough disk space in {plan.dest.parent}")


def check_fo1in2_extras(archive: Path, extras: list[str]) -> None:
    """Validate mini-mod names against the release's mods_order.txt before building anything."""
    if not extras:
        return
    with zipfile.ZipFile(archive) as z:
        name = next((n for n in z.namelist() if n.lower() == "fallout1in2/mods/mods_order.txt"), None)
        if name is None:
            raise InstallError(f"{archive.name} has no Fallout1in2/mods/mods_order.txt")
        listed = [l.strip().lstrip(";").strip() for l in z.read(name).decode("latin-1").splitlines() if l.strip()]
    unknown = [x for x in extras if x.lower() not in {l.lower() for l in listed}]
    if unknown:
        raise InstallError(f"Unknown Fo1in2 mini-mod(s): {', '.join(unknown)}. Available: {', '.join(listed)}")


def install(plan: Plan) -> Path:
    preflight(plan)

    step("Downloading")
    engine_file = download(plan.engine_asset, plan.cache) if plan.engine_asset else None
    archives = [(m, assets, archives_for(assets, [fetch(a, plan.cache) for a in assets])) for m, assets in plan.mods]
    for m, _, paths in archives:
        if m.id == "fo1in2":
            check_fo1in2_extras(next(iter(paths.values())), plan.fo1in2_extras)

    staging = plan.dest.with_name(f".{plan.dest.name}.staging")
    staged_game = staging / plan.profile.game_subdir
    if staging.exists():
        shutil.rmtree(staging)
    f1_tmp = None
    try:
        step("Installing base game")
        if plan.installer:
            gog.extract_installer(plan.installer, staging)
        else:
            gog.copy_game_dir(plan.game_dir, staging)

        ctx: dict = {"profile": plan.profile.id, "fo1in2_extras": plan.fo1in2_extras}
        if plan.profile.needs_f1:
            if plan.f1_installer:
                step("Unpacking Fallout 1")
                f1_tmp = Path(tempfile.mkdtemp(prefix=".f2install-f1-", dir=plan.dest.parent))
                ctx["f1_master_dat"] = gog.extract_f1_master_dat(plan.f1_installer, f1_tmp)
            else:
                ctx["f1_master_dat"] = plan.f1_master_dat

        for m, assets, paths in archives:
            step(f"Installing {m.name} {assets[0].tag}")
            apply_steps(m, paths, staging, ctx)

        staged_game.mkdir(parents=True, exist_ok=True)
        state = {
            "profile": plan.profile.id,
            "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mods": {m.id: {"tag": assets[0].tag, "asset": assets[0].name,
                            "files": [a.name for a in assets]} for m, assets in plan.mods},
        }
        if plan.profile.engine == "ce":
            step("Installing fallout2-ce")
            app = engine.install_app(engine_file, staged_game, load_manifest()["engine"]["app_name"])
            engine.configure(staged_game, plan.screen)
            state["app"] = str(app.relative_to(staging))
            state["engine"] = {"tag": plan.engine_asset.tag, "asset": plan.engine_asset.name,
                               "sha256": plan.engine_asset.sha256, "version": engine.app_version(app)}
        else:
            step(f"Setting up {plan.runtime.label}")
            engine.configure_hrp(staged_game, plan.screen)
            rt = wine.prepare(plan.runtime, plan.profile.id, plan.dest.parent / "prefixes")
            state["app"] = str(Path(plan.profile.game_subdir) / LAUNCHER_APP)
            state["engine"] = {"kind": "wine", "runtime": rt.to_state()}
        config.write_state(staging, state)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        if f1_tmp:
            shutil.rmtree(f1_tmp, ignore_errors=True)

    if plan.dest.exists():
        saves = plan.game / "data" / "savegame"
        if saves.is_dir() and any(saves.iterdir()):
            shutil.copytree(saves, staged_game / "data" / "savegame", dirs_exist_ok=True)
            info("copied save games from the previous install")
        backup = plan.dest.with_name(f"{plan.dest.name}.old-{time.strftime('%Y%m%d-%H%M%S')}")
        plan.dest.rename(backup)
        info(f"previous install kept at {backup}")
    staging.rename(plan.dest)
    if plan.profile.engine == "wine":
        # The launcher embeds absolute paths, so write it only once the profile is in place.
        wine.write_launcher(wine.Runtime.from_state(state["engine"]["runtime"]), plan.game,
                            plan.dest / state["app"], "Fallout 2 (Wine)")
    return plan.dest / state["app"]


def update(dest: Path, check_only: bool = False) -> None:
    state = config.read_state(dest)
    if not state:
        raise InstallError(f"No f2install profile at {dest}")
    manifest = load_manifest()
    e = manifest["engine"]

    if state.get("engine", {}).get("kind") == "wine":
        rt = wine.Runtime.from_state(state["engine"]["runtime"])
        step("Checking runtime")
        info(f"{rt.label}: Wine itself is updated by CrossOver/Homebrew, not by f2install")
        _check_mods(manifest, state)
        return

    step("Checking fallout2-ce")
    a = find_asset(e["repo"], e["asset"], tag=e["tag"], fallback_latest=e.get("fallback") == "latest")
    current = state["engine"]
    if a.sha256 and a.sha256 == current.get("sha256"):
        info(f"up to date ({current.get('version')}, {a.tag})")
    elif check_only:
        info(f"new build available: {a.name} built {a.published[:10]}")
    else:
        path = download(a, dest.parent / "downloads")
        app_rel = Path(state.get("app", e["app_name"]))
        app = engine.install_app(path, dest / app_rel.parent, app_rel.name)
        state["engine"] = {"tag": a.tag, "asset": a.name, "sha256": a.sha256, "version": engine.app_version(app)}
        config.write_state(dest, state)
        ok(f"fallout2-ce updated to {state['engine']['version']} (built {a.published[:10]}); saves untouched")

    _check_mods(manifest, state)


def _check_mods(manifest: dict, state: dict) -> None:
    step("Checking mods")
    catalog = {m.id: m for m in manifest["mods"]}
    for mid, info_ in state.get("mods", {}).items():
        m = catalog.get(mid)
        if not m or not m.downloadable:
            continue
        if m.from_nexus and not nexus.api_key():
            info(f"{m.name}: skipped (no Nexus API key)")
            continue
        latest = resolve(m)[0]
        if version_tuple(latest.tag) > version_tuple(info_["tag"]):
            warn(f"{m.name}: {latest.tag} is available (installed {info_['tag']}). "
                 "Mod updates need a reinstall: `f2install install --force ...` (saves are carried over).")
        else:
            info(f"{m.name}: up to date ({info_['tag']})")


def add_mods(dest: Path, mod_ids: list[str], files: list[Path]) -> None:
    """Install catalog mods into an existing profile, in place.

    Nexus mods come from `files` you downloaded yourself (matched by the names Nexus
    gives downloads); other mods are downloaded as usual. mods/mods_order.txt is backed
    up first. Mods the profile already has are skipped.
    """
    state = config.read_state(dest)
    if not state:
        raise InstallError(f"No f2install profile at {dest}")
    profile = PROFILES[state["profile"]]
    game = dest / profile.game_subdir
    manifest = load_manifest()
    have = set(state.get("mods", {}))
    todo = [m for m in choose_mods(manifest, profile, mod_ids, False) if m.id not in have]
    if not todo:
        ok("nothing to add: the profile already has " + ", ".join(mod_ids))
        return

    # Downloads already in the cache (nexus__<game>__<mod>/<file id>/) count too.
    cache = dest.parent / "downloads"
    files = list(files) + [p for p in cache.glob("nexus__*/*/*") if p.is_file() and p.suffix not in (".verified", ".part")]
    plan = []
    for m in todo:
        if m.from_nexus:
            src, archives, versions = m.source, {}, []
            for f in src["files"]:
                spec = nexus.FileSpec(f["name"], key=f["key"])
                hit = nexus.match_local(src["game"], src["mod_id"], spec, files)
                if hit:
                    archives[f["key"]], v = hit
                    versions.append(v)
                elif not f.get("optional"):
                    raise InstallError(
                        f"{m.name}: no downloaded file matches {f['name']!r}. Download it from "
                        f"https://www.nexusmods.com/{src['game']}/mods/{src['mod_id']}?tab=files (Manual download)")
            plan.append((m, archives, versions[0] if versions else ""))
        else:
            assets = resolve(m)
            plan.append((m, archives_for(assets, [fetch(a, dest.parent / "downloads") for a in assets]), assets[0].tag))

    order = game / "mods" / "mods_order.txt"
    if order.exists():
        backup = game / "backup" / f"mods_order-{time.strftime('%Y%m%d-%H%M%S')}.txt"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(order, backup)
        info(f"backed up mods_order.txt to {backup.relative_to(dest)}")
    party_before = _party(game)
    for m, archives, version in plan:
        step(f"Adding {m.name} {version}".rstrip())
        for key, path in archives.items():
            info(f"{key or 'file'}: {path.name}" + ("  (not checked with Nexus: no API key)" if m.from_nexus and not nexus.api_key() else ""))
        apply_steps(m, archives, game, {"profile": profile.id})
        state.setdefault("mods", {})[m.id] = {"tag": version, "asset": next(iter(archives.values())).name,
                                              "files": [p.name for p in archives.values()], "added": True}
    config.write_state(dest, state)
    ok(f"added {', '.join(m.id for m, _, _ in plan)} to {profile.id}")
    _update_saves(game, party_before, _party(game), dest)


def _party(game: Path) -> savegame.PartyInfo | None:
    ce_dats = [game / "ce.dat", *sorted(game.glob("*.app/Contents/Resources/ce.dat"))]
    try:
        return savegame.read_party(GameFiles(game, [p for p in ce_dats if p.exists()]))
    except (OSError, ValueError) as e:
        warn(f"couldn't read the party member list: {e}")
        return None


def _update_saves(game: Path, before: savegame.PartyInfo | None, after: savegame.PartyInfo | None, dest: Path) -> None:
    """Saves size some data by the number of party members; carry them over when mods add some."""
    if before is None or after is None or [m.pid for m in before.members] == [m.pid for m in after.members]:
        return
    slots = savegame.slots(game)
    if not slots:
        return
    if after.count < before.count or [m.pid for m in after.members[:before.count]] != [m.pid for m in before.members]:
        warn(f"the party member list changed in a way existing saves can't follow ({before.count} -> {after.count} "
             "entries, not just added at the end). Saves made before this won't load; start a new game.")
        return
    step(f"Updating {len(slots)} save(s): party members {before.count} -> {after.count}")
    result = savegame.migrate(game, before, after)
    if result.backup:
        info(f"saves backed up to {result.backup.relative_to(dest)}")
    if result.migrated:
        ok(f"updated {', '.join(result.migrated)}")
    for name, why in result.skipped.items():
        warn(f"{name} left as it was ({why}); it won't load with these mods. The backup has it.")
    if result.migrated:
        info("New companions on maps you've already visited may not appear in these saves.")
