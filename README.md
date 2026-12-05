# f2install

Builds ready-to-play **Fallout 2** (and **Fallout 1 in 2**) setups on macOS from your GOG installers.

There are three profiles, each in its own folder:

| profile | engine | what you get |
|---|---|---|
| `ce-rp` (default) | fallout2-ce (native) | Fallout 2 + Restoration Project + optional mods |
| `ce-fo1in2` | fallout2-ce (native) | Fallout 1, rebuilt in the Fallout 2 engine (Fallout Et Tu) |
| `wine-rp` | original `fallout2.exe` + sfall, under CrossOver or Wine | Fallout 2 + Restoration Project + every sfall mod, including ones CE can't run |

The `ce-rp` profile includes:

- Fallout 2 game data, unpacked from GOG's offline installer with `innoextract` (no Wine)
- **Restoration Project, updated** (RPU, BGforge), which includes the Unofficial Patch, HQ music, Party Orders, NPC Armor and Hero Appearance
- **fallout2-ce**, the latest nightly ("Continuous Build"): a native, universal app (Intel and Apple Silicon)
- optional mods that work on CE: **FO2tweaks**, **Lossless music (WAV)**

You need to own the games. Use GOG's **offline backup installers** (`setup_fallout_2_*.exe`, and `setup_fallout_*.exe` for Fallout 1), not the Galaxy installer.

## Setup

```bash
brew install innoextract
```

```bash
pipx install -e ~/Downloads/fallout2-mod-installer
```

`pipx` puts `f2install` on your PATH. You can also skip installing and run it from the folder with `python3 -m f2install …`. It needs Python 3.11+ and has no other dependencies.

```bash
f2install doctor
```

## Install

```bash
f2install install --gog-installer ~/Downloads/setup_fallout_2_*.exe
```

The tool asks about each optional mod. To choose up front, pass `--all-mods`, `--no-mods`, or `--mods fo2tweaks,music-lossless`. Add `--dry-run` to see the versions and the plan without changing anything.

Then play:

```bash
f2install play
```

The profile is a self-contained folder:

```
~/Games/Fallout2/
├── downloads/                         cached archives (re-runs and updates reuse them)
└── ce-rp/
    ├── Fallout II Community Edition.app
    ├── master.dat, critter.dat, data/   game files (CE reads them from the .app's folder)
    ├── mods/                          RPU + mod .dat files and their .ini settings
    ├── data/savegame/                 your saves
    ├── backup/                        vanilla files that RPU replaced
    └── fallout2.cfg                   game + CE settings
```

## Fallout 1 in 2

[Fo1in2](https://github.com/rotators/Fo1in2) (Fallout Et Tu) plays Fallout 1 in the Fallout 2 engine. It needs a Fallout 2 install for the engine data, and Fallout 1's `master.dat` for the game content:

```bash
f2install install --profile ce-fo1in2 --gog-installer ~/Downloads/setup_fallout2_*.exe --f1-installer ~/Downloads/setup_fallout_*.exe
```

```bash
f2install play --profile ce-fo1in2
```

- **Fallout 1 from an existing install:** if you already have Fallout 1 installed somewhere else (Steam, CD, another Mac), pass `--f1-master-dat /path/to/master.dat` instead of `--f1-installer`.
- **Mini-mods:** Fo1in2 bundles optional mini-mods that ship turned off. Turn them on with, for example, `--fo1in2-extras InterfaceUpscaled,ShowLootWeight,fo1_robodog`. An unknown name fails before anything is built and lists the available ones.
- **Settings:** `Fallout1in2/config/fo1_settings.ini` holds the mod's own settings. Change it *before* starting a game, because changing it mid-game can break saves.

The resulting layout:

```
ce-fo1in2/
├── master.dat, critter.dat, ...       Fallout 2 base (read via ..\master.dat)
└── Fallout1in2/
    ├── Fallout II Community Edition.app
    ├── Fallout2.cfg                   active config (screen settings go here)
    ├── data/                          Fallout 1 files unpacked from its master.dat + saves
    ├── mods/, config/                 Fo1in2 itself and its settings
    └── backup/ce.dat                  Fo1in2's bundled ce.dat, set aside (see below)
```

Two things differ from Fo1in2's own instructions:

- **Unpacking `master.dat`:** Fo1in2's `undat.sh` runs a bundled `dat3` binary for this. f2install unpacks the same file list (`undat_files.txt`) with a built-in Python reader for Fallout 1's DAT format instead, so no downloaded binary runs. The reader is ported from fallout1-ce.
- **`ce.dat`:** CE loads a `ce.dat` next to the app before the one inside it. The copy bundled with Fo1in2 is an older snapshot of CE's generic file, so it's moved to `backup/` and the nightly's matching copy is used.

## Wine / sfall (`wine-rp`)

This profile runs the original game with sfall (the engine extender that RPU ships) inside CrossOver or Wine. Every sfall feature works, so it can also install mods CE can't run, such as **Inventory Filter**. It also installs RPU, FO2tweaks and lossless music.

```bash
f2install install --profile wine-rp --gog-installer ~/Downloads/setup_fallout2_*.exe --all-mods
```

```bash
f2install play --profile wine-rp
```

- **Launcher:** the install also creates `~/Games/Fallout2/wine-rp/Fallout 2 (Wine).app`, which you can double-click or drag to the Dock.
- **Choosing a runtime:** with `--wine auto` (the default), f2install uses CrossOver or standalone Wine, whichever it finds. If both are installed, it asks; when it can't ask, it tells you to pick. `--wine crossover`, `--wine wine` or `--wine /path/to/wine` choose directly, and `f2install config wine crossover` makes the choice permanent.
- **CrossOver:** the game runs in its own bottle, `f2install-wine-rp` (Windows 10, 64-bit). Your other bottles aren't touched.
- **Standalone Wine:** the game gets its own prefix in `~/Games/Fallout2/prefixes/wine-rp`. f2install finds `Wine Stable/Staging/Devel.app` in `/Applications` or `~/Applications`, or `wine` on PATH. Homebrew's own Wine casks were disabled in September 2026 for failing Gatekeeper; Gcenx's tap still provides the WineHQ builds:

  ```bash
  brew install --cask gcenx/wine/wine-stable
  ```

- **ddraw override:** the game always starts with `ddraw=n,b`. Without it, Wine uses its own ddraw.dll instead of sfall's, and RPU doesn't apply.
- **Screen:** settings go to the hi-res patch's `f2_res.ini`: DirectX 9 mode, your resolution, `SCALE_2X` for 2× (only 1× and 2× exist, and 2× needs at least 1280×960), and borderless or windowed. sfall's own graphics modes stay off.
- **Lossless music:** on this profile, the WAV files play through sfall's DirectShow support (`AllowDShowSound=1`), and the `.acm` files stay as a fallback.
- **Inventory Filter:** sets `AllowUnsafeScripting=1` in `ddraw.ini`, which it requires. F11 toggles it, and its settings are in `mods/InventoryFilter.dat/InvenFilter.ini`.
- **Updates:** CrossOver or Wine is updated by its own app or Homebrew. `f2install update --profile wine-rp` reports mod updates.

## Nexus Mods (voice acting and other non-GitHub mods)

Some mods are published only on Nexus Mods. The catalog has the V.O.C.K. voice-acting chain:

| mod | Nexus | what it adds |
|---|---|---|
| `talking-heads` | #45 | 160+ animated NPC portraits |
| `that` | #67 | the first voice lines (alpha) |
| `talking-heads-that-rpu-patch` | #45 | patch for RPU 2.4.34's updated maps |
| `companion-expansion` | #70 | 9 new companions, including Angela Bishop with a relationship system and the restored Doc Jones. Beta, by GoatBoy11. |
| `vock` | #176 | V.O.C.K. voice acting. Optional files: `vock:floats` (voiced floating text) and `vock:pipboy` (holodisk narration). |

f2install downloads them through the **official Nexus Mods API** with your own personal API key. It never scrapes the website. One-time setup:

1. Create a personal API key at <https://www.nexusmods.com/settings/api-keys>, then store it:

   ```bash
   f2install nexus login
   ```

   This prompts for the key with hidden input and keeps it in your login Keychain. `NEXUS_API_KEY` works too.

2. **Free accounts only.** Nexus gives direct download links to Premium accounts only. Free accounts get them through the "Mod Manager Download" button (the same flow Vortex uses), so install the link handler:

   ```bash
   f2install nexus handler
   ```

   This adds `~/Applications/f2install nxm handler.app`, which claims `nxm://` links.

Then name the mods you want. Dependencies are added automatically:

```bash
f2install install --profile wine-rp --gog-installer ~/Downloads/setup_fallout2_*.exe --all-mods --mods vock --nexus-optional vock:*
```

- **Premium accounts:** everything downloads by itself.
- **Free accounts:** f2install opens each file's page in your browser (where you pass any check Nexus shows), you click **Mod Manager Download** → **Slow download**, and the download continues in the terminal.
- **Your own downloads:** files you downloaded yourself can be added with `f2install nexus import FILE…`.
- **Adding to a profile you already have, no API key needed:** download the files with **Manual download**, then run

  ```bash
  f2install add vock --profile ce-rp --files ~/Downloads/*.zip
  ```

  It also uses files already in the cache (`~/Games/Fallout2/downloads/nexus__fallout2__<mod id>/<file id>/`), so a reinstall needs no `--files`. It recognises each file by the name Nexus gives downloads (display name + mod id), adds the mods it requires, backs up `mods/mods_order.txt`, and skips mods the profile already has. Without an API key the files can't be checked against Nexus, and it says so.
- **Replaced settings files:** if a mod's `.ini` replaces an existing one (Companion Expansion ships its own `npcarmor.ini`, as its readme says), the original is kept in `backup/replaced-ini/`.
- **Existing saves when a mod adds companions:** a save sizes some of its data by the number of party members in `data/party.txt`. That data is perk ranks, AI packets and level-up info, plus a copy of each companion's proto in the slot folder. So when a mod such as Companion Expansion adds companions, older saves fail with "unable to load game" or crash. `f2install add` notices the party list growing and updates every save slot. It backs up `data/savegame/` to `backup/savegame-<time>/` first. The new companions get the values a new game starts with: zero perks and level-ups, their AI packet from `ai.txt`, and their protos. Your existing companions keep everything. Every slot is checked again after the change, and a slot that doesn't match the expected layout is left as it was and named. Mods that reorder or remove party members can't be followed this way; you get a warning to start a new game. A new companion placed on a map you already visited may not appear in that playthrough, because the save keeps its own copy of visited maps.
- **Load order:** Talking Heads, THAT's `talking_heads_audio.dat`, the RPU patch and the V.O.C.K. files go in that order just ahead of `fo2tweaks.dat`, as the Talking Heads and patch readmes require.
- **Verification:** every file is checked with Nexus's MD5 search, so an archive is used only if Nexus confirms it is exactly that mod file.
- **Other commands:** `f2install nexus status` shows the account and setup, `f2install nexus files 176` lists a mod's files, and `f2install nexus logout` removes the key.
- **`--all-mods`:** it never includes Nexus mods, because they need your account and can be large. Name them with `--mods`.
- **Archive contents:** Talking Heads and THAT have no content previews on Nexus. Their files are installed by putting every `.dat`/`.ini` from the archive into `mods/` and appending the `.dat` names to `mods_order.txt` in order.

## Dock

To add the game to your Dock, drag the `.app` there from Finder. Don't move it out of the folder: it reads the game files from the folder it sits in.

## Options

| flag | default | |
|---|---|---|
| `--root DIR` | `~/Games/Fallout2` | where profiles and downloads live |
| `--resolution WxH` | `auto` | window size; `auto` uses the main display's logical size |
| `--scale N` | `2` | pixel scale (1710×1107 at scale 2 renders the game at 855×553) |
| `--windowed 0/1/2` | `2` | fullscreen / windowed / borderless |
| `--game-dir DIR` | | copy an existing *vanilla* Fallout 2 install instead of using the GOG installer |
| `--profile` | `ce-rp` | `ce-rp`, `ce-fo1in2` or `wine-rp` (also for `play` and `update`) |
| `--f1-installer EXE` / `--f1-master-dat FILE` | | `ce-fo1in2` only: where Fallout 1 comes from |
| `--fo1in2-extras A,B` | | `ce-fo1in2` only: turn on bundled mini-mods |
| `--wine auto\|crossover\|wine\|PATH` | `auto` | `wine-rp` only: which runtime to use |
| `--nexus-optional MOD:FILE,…` | | also install optional Nexus files, e.g. `vock:floats,vock:pipboy` or `vock:*` |
| `--force` | | rebuild an existing profile; saves are carried over and the old folder is kept as `ce-rp.old-<date>` |

To save defaults:

```bash
f2install config root ~/Games/Fallout2
```

```bash
f2install config scale 3
```

Settings are stored in `~/.config/f2install/config.toml`.

## Updating

```bash
f2install update
```

```bash
f2install update --check
```

`update` replaces only the CE app, using the latest nightly. Your saves and settings aren't touched. It also tells you when RPU or a mod has a new release. Updating those means rebuilding with `install --force`, which keeps your saves.

## Mods and CE compatibility

```bash
f2install mods
```

| mod | profiles | notes |
|---|---|---|
| RPU | ce-rp, wine-rp | CE lists it as fully supported. Start a new game after installing. |
| Fo1in2 | ce-fo1in2 | CE lists it as fully supported (v2.0+). |
| FO2tweaks | ce-rp, wine-rp | CE needs v14.5+. | Choose components in `mods/fo2tweaks.ini`. The sfall `ddraw.dll` it ships isn't extracted. |
| Lossless music (WAV) | ce-rp, wine-rp | ~1 GB. CE prefers `.acm` over `.wav`, so the matching HQ `.acm` tracks are moved to `backup/music-acm`. FLAC/WavPack need Windows codecs. |
| Talking Heads, THAT, RPU patch, V.O.C.K. | ce-rp, wine-rp | From Nexus Mods (see above). CE lists Talking Heads and V.O.C.K. as supported; THAT isn't named there. |
| Inventory Filter | wine-rp | sfall only: needs direct memory access, which CE can't do. It's published as a `.rar` file inside its repo (no releases), so f2install downloads it from the newest `v2.*` tag, checks its git SHA-1, and extracts it with macOS's `bsdtar`. |

Mods are defined in [`f2install/manifest.json`](f2install/manifest.json). Each entry names its source: a GitHub release-asset regex (`asset`), a file committed in a repo, or Nexus Mods files (`source`). A Nexus mod can have several files, selected by name regex, and some can be optional. Entries can also list the other mods they need (`requires`). It also has a compatibility value per engine (`ce`, `wine`), the `profiles` it applies to, and a list of install steps. A step with its own `profiles` list runs only for those profiles.

| step | does |
|---|---|
| `extract` | unpack a `.zip` (or `.rar`/`.7z` via `bsdtar`) into `to` (default: the game folder), keeping names as they are; optional `include` / `exclude` globs |
| `ini_set` | set `[section] key=value` in `file` (e.g. `ddraw.ini`), keeping comments |
| `install_dats` | put every `.dat`/`.ini` in the archive into `mods/` and append the `.dat` names to `mods_order.txt` |

Steps for a mod with several archives choose one with `"from": "<file key>"`. A step marked `"optional": true` is skipped when its file wasn't selected.
| `mods_order_add` | append `entry` to `mods/mods_order.txt` if it's missing |
| `prefer_wav_music` | move `.acm` tracks that have a `.wav` twin out of `dir` |
| `rpu_postinstall` | RPU's `rpu-install.command`, ported to Python |
| `fo1in2_postinstall` | Fo1in2's `undat.sh` in Python, plus the `ce.dat` swap and mini-mod switches |

## How it works

1. Looks up every release on GitHub first, so a missing asset fails before anything large downloads.
2. Downloads into `downloads/`, resuming partial files and checking the size plus GitHub's SHA-256 digest when the release provides one.
3. Builds the profile in `.ce-rp.staging/` and renames it into place only when everything has succeeded. A failed or interrupted run never leaves a half-built profile.
4. RPU is installed the way its own macOS script does it: extract the zip over the game, then run the post-install step (back up the vanilla files it replaces, set `mods_order.txt` and the music paths).
5. The CE app is copied out of its DMG with `ditto`, which keeps its signature intact. Screen settings are written to `[screen]` in `fallout2.cfg`.

## Troubleshooting

- **innoextract says the Inno Setup version is unsupported**: newer GOG builds can need innoextract's development version:

  ```bash
  brew uninstall innoextract && brew install --HEAD innoextract
  ```

- **"App can't be opened"**: this only happens if the app got quarantined, for example because you downloaded the DMG with a browser and copied it in:

  ```bash
  xattr -dr com.apple.quarantine ~/Games/Fallout2/ce-rp/*.app
  ```

- **GitHub rate limit**: `export GITHUB_TOKEN=$(gh auth token)` before running.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests run offline. They cover the config editor, safe extraction, the RPU post-install port, the mod steps, the Fallout 1 DAT reader (against hand-encoded LZSS data), the Wine runtime choice and launch commands, the compiled launcher app, the Nexus client (with the API mocked: premium and free-account downloads, nxm links, md5 verification, imports, the handler app), dependency resolution, and full `ce-rp`, `ce-fo1in2` and `wine-rp` installs, updates and launches. The full installs use a fake game and a real (tiny) DMG built with `hdiutil`.

