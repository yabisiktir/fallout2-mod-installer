"""Offline tests. Run with: python3 -m unittest discover -s tests"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from f2install import config, dat1, dat2, engine, files, github, installer, mods, nexus, savegame, wine  # noqa: E402
from f2install.cfgfile import CfgFile  # noqa: E402
from f2install.files import extract_zip, lowercase_tree  # noqa: E402
from f2install.ui import InstallError  # noqa: E402

VANILLA_CFG = "[sound]\r\nmusic_path1=sound\\music\\\r\nmusic_volume=22118\r\n\r\n[system]\r\nmaster_dat=master.dat\r\n"


def make_vanilla(d: Path) -> Path:
    """A fake vanilla Fallout 2 install with the files RPU's install script touches."""
    for f in ("master.dat", "critter.dat", "patch000.dat", "fallout2.exe"):
        (d / f).parent.mkdir(parents=True, exist_ok=True)
        (d / f).write_text(f)
    (d / "fallout2.cfg").write_bytes(VANILLA_CFG.encode())
    for f in ("data/savegame/slot01/save.dat", "data/premade.gcd", "data/readme.txt",
              "data/maps/old.map", "data/proto/items.lst", "data/sound/music/01hub.acm",
              "data/sound/sfx/boom.acm"):
        (d / f).parent.mkdir(parents=True, exist_ok=True)
        (d / f).write_text(f)
    return d


def make_rpu_zip(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, body in {
            "mods/rpu.dat": "rpu", "mods/f2_res.dat": "hires", "mods_order.txt": "rpu.dat\r\n",
            "gl_ammomod.int": "ammo", "ddraw.dll": "sfall",
            "ddraw.ini": "[Main]\r\n[Graphics]\r\nMode=0\r\n[Sound]\r\nAllowDShowSound=0\r\n[Debugging]\r\nAllowUnsafeScripting=0\r\n",
            "f2_res.ini": "[MAIN]\r\nGRAPHICS_MODE=2\r\nSCALE_2X=0\r\nSCR_WIDTH=1024\r\nSCR_HEIGHT=768\r\nWINDOWED=0\r\nWINDOWED_FULLSCREEN=0\r\n",
            "data/sound/music/01hub.acm": "hq", "rpu-install.command": "#!/bin/bash",
            "rpu-install.sh": "", "rpu-install.bat": "", "appearance/hmr00s01.dat": "x",
        }.items():
            z.writestr(name, body)
    return path


class CfgFileTest(unittest.TestCase):
    def test_edit_preserves_crlf_and_other_lines(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "fallout2.cfg"
            p.write_bytes(VANILLA_CFG.encode())
            c = CfgFile(p)
            c.set("sound", "music_path1", "data\\sound\\music\\")
            c.set("sound", "music_path2", "sound\\music\\")
            c.set("screen", "scale", 2)
            c.save()
            raw = p.read_bytes().decode()
            self.assertNotIn("\n", raw.replace("\r\n", ""))
            c2 = CfgFile(p)
            self.assertEqual(c2.get("sound", "music_path1"), "data\\sound\\music\\")
            self.assertEqual(c2.get("sound", "music_path2"), "sound\\music\\")
            self.assertEqual(c2.get("sound", "music_volume"), "22118")
            self.assertEqual(c2.get("system", "master_dat"), "master.dat")
            self.assertEqual(c2.get("screen", "scale"), "2")
            # music_path2 was inserted into [sound], not appended to [system]
            self.assertLess(raw.index("music_path2"), raw.index("[system]"))


class FilesTest(unittest.TestCase):
    def test_zip_slip_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            z = Path(t) / "evil.zip"
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("../../escape.txt", "x")
            with self.assertRaises(InstallError):
                extract_zip(z, Path(t) / "out")
            self.assertFalse((Path(t).parent / "escape.txt").exists())

    def test_include_exclude_and_lowercase(self):
        with tempfile.TemporaryDirectory() as t:
            z = Path(t) / "m.zip"
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("ddraw.dll", "x")
                zf.writestr("mods/FO2Tweaks.dat", "x")
                zf.writestr("README.md", "x")
            out = Path(t) / "out"
            extract_zip(z, out, exclude=["ddraw.dll"], lowercase=True)
            self.assertFalse((out / "ddraw.dll").exists())
            self.assertTrue((out / "mods" / "fo2tweaks.dat").exists())
            out2 = Path(t) / "out2"
            extract_zip(z, out2, include=["*.dat"])
            self.assertEqual([p.name for p in out2.rglob("*") if p.is_file()], ["FO2Tweaks.dat"])  # names kept by default

    def test_lowercase_tree(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "DATA" / "Sound").mkdir(parents=True)
            (Path(t) / "DATA" / "Sound" / "X.ACM").write_text("x")
            lowercase_tree(Path(t))
            self.assertEqual(sorted(p.name for p in Path(t).iterdir()), ["data"])
            self.assertTrue((Path(t) / "data" / "sound" / "x.acm").is_file())
            self.assertEqual([p.name for p in (Path(t) / "data" / "sound").iterdir()], ["x.acm"])


class RpuPostinstallTest(unittest.TestCase):
    def test_matches_rpu_install_script(self):
        with tempfile.TemporaryDirectory() as t:
            game = make_vanilla(Path(t) / "game")
            extract_zip(make_rpu_zip(Path(t) / "rpu.zip"), game)
            mods.rpu_postinstall(game)
            b = game / "backup" / "rpu"
            # moved to backup
            self.assertTrue((b / "patch000.dat").exists())
            self.assertTrue((b / "data" / "maps" / "old.map").exists())
            self.assertTrue((b / "data" / "sound" / "sfx" / "boom.acm").exists())
            self.assertTrue((b / "fallout2.cfg").exists())
            self.assertFalse((game / "patch000.dat").exists())
            self.assertFalse((game / "data" / "maps").exists())
            # kept
            self.assertTrue((game / "data" / "savegame" / "slot01" / "save.dat").exists())
            self.assertTrue((game / "data" / "premade.gcd").exists())
            self.assertTrue((game / "data" / "readme.txt").exists())
            self.assertEqual((game / "data" / "sound" / "music" / "01hub.acm").read_text(), "hq")
            self.assertTrue((game / "mods" / "f2_res.dat").exists())
            # placed
            self.assertTrue((game / "data" / "scripts" / "gl_ammomod.int").exists())
            self.assertTrue((game / "mods" / "mods_order.txt").exists())
            self.assertFalse((game / "mods_order.txt").exists())
            self.assertFalse((game / "rpu-install.command").exists())
            cfg = CfgFile(game / "fallout2.cfg")
            self.assertEqual(cfg.get("sound", "music_path1"), "data\\sound\\music\\")

    def test_refuses_upu(self):
        with tempfile.TemporaryDirectory() as t:
            game = make_vanilla(Path(t))
            (game / "mods").mkdir()
            (game / "mods" / "upu.dat").write_text("")
            with self.assertRaises(InstallError):
                mods.rpu_postinstall(game)


class ModStepsTest(unittest.TestCase):
    def test_mods_order_add_is_idempotent(self):
        with tempfile.TemporaryDirectory() as t:
            g = Path(t)
            (g / "mods").mkdir()
            (g / "mods" / "mods_order.txt").write_text("rpu.dat\r\n")
            mods.mods_order_add(g, "fo2tweaks.dat")
            mods.mods_order_add(g, "FO2tweaks.dat")
            lines = (g / "mods" / "mods_order.txt").read_text().split()
            self.assertEqual(lines, ["rpu.dat", "fo2tweaks.dat"])

    def test_prefer_wav_music(self):
        with tempfile.TemporaryDirectory() as t:
            g = Path(t)
            music = g / "data" / "sound" / "music"
            music.mkdir(parents=True)
            for f in ("01hub.acm", "01hub.wav", "99only.acm"):
                (music / f).write_text(f)
            mods.prefer_wav_music(g, "data/sound/music")
            self.assertEqual(sorted(p.name for p in music.iterdir()), ["01hub.wav", "99only.acm"])
            self.assertTrue((g / "backup" / "music-acm" / "01hub.acm").exists())

    def test_manifest_loads_and_unsupported_mods_are_rejected(self):
        m = mods.load_manifest()
        ids = {x.id for x in m["mods"]}
        self.assertIn("rpu", ids)
        prof = installer.PROFILES["ce-rp"]
        with self.assertRaises(InstallError):
            installer.choose_mods(m, prof, ["inventory-filter"], False)
        chosen = installer.choose_mods(m, prof, None, True)
        self.assertEqual(chosen[0].id, "rpu")
        self.assertNotIn("inventory-filter", [c.id for c in chosen])


class ScreenTest(unittest.TestCase):
    def test_parse_and_minimum(self):
        s = engine.ScreenSettings.parse("1710x1107", 2, 2)
        self.assertEqual((s.width, s.height, s.scale), (1710, 1107, 2))
        s = engine.ScreenSettings.parse("1024x768", 2, 1)
        self.assertEqual(s.scale, 1)  # 512x384 would be below 640x480
        with self.assertRaises(InstallError):
            engine.ScreenSettings.parse("big", None, None)


# ----------------------------------------------------------------------------- Fallout 1 / Fo1in2

# Hand-encoded LZSS streams (from the decoder rules in fallout1-ce lzss.cc):
#  flags 0x07 = literal, literal, literal, back-reference.
#  ref (0xEE, 0xF3): offset = 0xEE | (0xF0 << 4) = 4078 (where the first literal landed),
#  length = 3 + 3 = 6, copying while writing, so "ABC" + "ABCABC".
LZSS_ABC = bytes([0x07, ord("A"), ord("B"), ord("C"), 0xEE, 0xF3])
#  flags 0x00 = back-reference first: offset 0, length 3 -> three of the prefilled spaces.
LZSS_SPACES = bytes([0x00, 0x00, 0x00])


def write_dat1(path: Path, files: dict[str, tuple[int, bytes, int]]) -> None:
    """Write a DAT1 archive. files: 'DIR\\NAME' -> (flags, stored bytes, unpacked length)."""
    dirs: dict[str, list[tuple[str, int, bytes, int]]] = {}
    for full, (flags, blob, length) in files.items():
        d, _, name = full.rpartition("\\")
        dirs.setdefault(d or ".", []).append((name, flags, blob, length))

    def u32(n):
        return n.to_bytes(4, "big")

    def name(s):
        return bytes([len(s)]) + s.encode()

    head = u32(len(dirs)) + u32(len(dirs)) + u32(0) + u32(0) + b"".join(name(d) for d in dirs)
    # Two passes: index size first, then real offsets.
    index_len = len(head) + sum(16 + sum(1 + len(n) + 16 for n, *_ in fs) for fs in dirs.values())
    body, idx, off = b"", b"", index_len
    for d, fs in dirs.items():
        idx += u32(len(fs)) + u32(len(fs)) + u32(16) + u32(0)
        for n, flags, blob, length in fs:
            idx += name(n) + u32(flags) + u32(off) + u32(length) + u32(len(blob))
            body += blob
            off += len(blob)
    path.write_bytes(head + idx + body)


def make_f1_master(path: Path) -> Path:
    chunked = (0x8000 | 3).to_bytes(2, "big") + b"xyz" + len(LZSS_ABC).to_bytes(2, "big") + LZSS_ABC
    write_dat1(path, {
        "MAPS\\V13ENT.MAP": (32, b"stored-map", 10),
        "ART\\CRITTERS\\HANPWR.FRM": (16, LZSS_ABC, 9),
        "TEXT\\ENGLISH\\GAME\\SPACES.MSG": (0, LZSS_SPACES, 3),
        "SOUND\\MUSIC\\01HUB.ACM": (64, chunked, 12),
        "README.TXT": (32, b"root", 4),
    })
    return path


class Dat1Test(unittest.TestCase):
    def test_lzss_vectors(self):
        self.assertEqual(bytes(dat1.lzss_decode(LZSS_ABC)), b"ABCABCABC")
        self.assertEqual(bytes(dat1.lzss_decode(LZSS_SPACES)), b"   ")

    def test_extract_all_compression_kinds(self):
        with tempfile.TemporaryDirectory() as t:
            dat = make_f1_master(Path(t) / "master.dat")
            names = ["MAPS\\V13ENT.MAP", "art/critters/hanpwr.frm", "TEXT\\ENGLISH\\GAME\\SPACES.MSG",
                     "SOUND\\MUSIC\\01HUB.ACM", "README.TXT"]
            n = dat1.extract(dat, names, Path(t) / "out")
            self.assertEqual(n, 5)
            out = Path(t) / "out"
            self.assertEqual((out / "maps" / "v13ent.map").read_bytes(), b"stored-map")
            self.assertEqual((out / "art" / "critters" / "hanpwr.frm").read_bytes(), b"ABCABCABC")
            self.assertEqual((out / "text" / "english" / "game" / "spaces.msg").read_bytes(), b"   ")
            self.assertEqual((out / "sound" / "music" / "01hub.acm").read_bytes(), b"xyzABCABCABC")
            self.assertEqual((out / "readme.txt").read_bytes(), b"root")

    def test_missing_file_and_wrong_format(self):
        with tempfile.TemporaryDirectory() as t:
            dat = make_f1_master(Path(t) / "master.dat")
            with self.assertRaises(InstallError):
                dat1.extract(dat, ["MAPS\\NOPE.MAP"], Path(t) / "out")
            # A Fallout 2 DAT (ends with its own size) is refused with a clear message.
            f2 = Path(t) / "f2.dat"
            body = b"\0" * 20
            f2.write_bytes(body + (4).to_bytes(4, "little") + (len(body) + 8).to_bytes(4, "little"))
            with self.assertRaisesRegex(InstallError, "Fallout 2 DAT"):
                dat1.read_index(f2)


FO1IN2_ORDER = "fo1_base\r\nfo1_interface\r\n;InterfaceUpscaled\r\n;fo1_robodog\r\n"
FO1IN2_CFG = ("[screen]\r\nresolution_x=1280\r\nresolution_y=720\r\nscale=1\r\nwindowed=0\r\n"
              "[system]\r\nmaster_dat=..\\master.dat\r\ncritter_dat=..\\critter.dat\r\n")


def make_fo1in2_zip(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Fallout1in2/Fallout2.cfg", FO1IN2_CFG)
        z.writestr("Fallout1in2/ce.dat", "old ce.dat")
        z.writestr("Fallout1in2/undat_files.txt", "MAPS\\V13ENT.MAP\r\nART\\CRITTERS\\HANPWR.FRM\r\n\r\n")
        z.writestr("Fallout1in2/undat.sh", "#!/bin/bash")
        z.writestr("Fallout1in2/utils/dat3-macos", "binary")
        z.writestr("Fallout1in2/mods/mods_order.txt", FO1IN2_ORDER)
        z.writestr("Fallout1in2/mods/fo1_base/scripts/x.int", "x")
        z.writestr("Fallout1in2/config/fo1_settings.ini", "[Main]\r\n")
    return path


class Fo1in2Test(unittest.TestCase):
    def test_enable_extras(self):
        with tempfile.TemporaryDirectory() as t:
            order = Path(t) / "mods_order.txt"
            order.write_text(FO1IN2_ORDER)
            mods.enable_mods_order_entries(order, ["interfaceupscaled"])
            self.assertEqual(order.read_text().split(), ["fo1_base", "fo1_interface", "InterfaceUpscaled", ";fo1_robodog"])
            with self.assertRaises(InstallError):
                mods.enable_mods_order_entries(order, ["NotAMod"])

    def test_check_extras_against_release(self):
        with tempfile.TemporaryDirectory() as t:
            z = make_fo1in2_zip(Path(t) / "Fallout1in2.zip")
            installer.check_fo1in2_extras(z, ["fo1_robodog"])
            with self.assertRaisesRegex(InstallError, "Available: fo1_base"):
                installer.check_fo1in2_extras(z, ["robodog"])

    def test_profile_rejects_other_profiles_mods(self):
        m = mods.load_manifest()
        with self.assertRaisesRegex(InstallError, "isn't available"):
            installer.choose_mods(m, installer.PROFILES["ce-fo1in2"], ["fo2tweaks"], False)
        self.assertEqual([x.id for x in installer.choose_mods(m, installer.PROFILES["ce-fo1in2"], None, True)], ["fo1in2"])
        self.assertNotIn("fo1in2", [x.id for x in installer.choose_mods(m, installer.PROFILES["ce-rp"], None, True)])


# ----------------------------------------------------------------------------- Wine / sfall


class WineTest(unittest.TestCase):
    CX = wine.Runtime("crossover", "/Applications/CrossOver.app/Contents/SharedSupport/CrossOver/bin/wine", "CrossOver 26.1")
    WN = wine.Runtime("wine", "/Applications/Wine Stable.app/Contents/Resources/wine/bin/wine", "wine-11.0")

    def test_choose(self):
        with mock.patch.object(wine, "detect", return_value=[self.CX]):
            self.assertEqual(wine.choose("auto").kind, "crossover")
            with self.assertRaisesRegex(InstallError, "standalone Wine"):
                wine.choose("wine")
        with mock.patch.object(wine, "detect", return_value=[]):
            with self.assertRaisesRegex(InstallError, "gcenx/wine/wine-stable"):
                wine.choose("auto")
        with mock.patch.object(wine, "detect", return_value=[self.CX, self.WN]):
            self.assertEqual(wine.choose("wine").kind, "wine")
            with mock.patch.object(wine, "interactive", return_value=False):
                with self.assertRaisesRegex(InstallError, "pick one"):
                    wine.choose("auto")
            with mock.patch.object(wine, "interactive", return_value=True), \
                 mock.patch("builtins.input", return_value="2"), mock.patch("builtins.print"):
                self.assertEqual(wine.choose("auto").kind, "wine")

    def test_launch_commands_override_ddraw(self):
        game = Path("/Games/wine-rp")
        cx = wine.Runtime(**{**wine.asdict(self.CX), "bottle": "f2install-wine-rp"})
        argv, env = wine.launch_command(cx, game)
        self.assertEqual(argv[1:5], ["--bottle", "f2install-wine-rp", "--workdir", str(game)])
        self.assertIn("ddraw=n,b", argv)
        self.assertEqual(argv[-1], str(game / "fallout2.exe"))
        wn = wine.Runtime(**{**wine.asdict(self.WN), "prefix": "/p"})
        argv, env = wine.launch_command(wn, game)
        self.assertEqual(env["WINEDLLOVERRIDES"], "ddraw=n,b")
        self.assertEqual(env["WINEPREFIX"], "/p")

    def test_configure_hrp(self):
        with tempfile.TemporaryDirectory() as t:
            g = Path(t)
            extract_zip(make_rpu_zip(g / "rpu.zip"), g)
            engine.configure_hrp(g, engine.ScreenSettings(1710, 1107, 2, 2))
            c = CfgFile(g / "f2_res.ini")
            self.assertEqual([c.get("MAIN", k) for k in ("SCR_WIDTH", "SCR_HEIGHT", "SCALE_2X", "WINDOWED", "WINDOWED_FULLSCREEN", "GRAPHICS_MODE")],
                             ["1710", "1107", "1", "1", "1", "2"])
            engine.configure_hrp(g, engine.ScreenSettings(1024, 768, 2, 0))  # too small for SCALE_2X
            c = CfgFile(g / "f2_res.ini")
            self.assertEqual((c.get("MAIN", "SCALE_2X"), c.get("MAIN", "WINDOWED")), ("0", "0"))
            self.assertEqual(CfgFile(g / "ddraw.ini").get("Graphics", "Mode"), "0")

    def test_launcher_app_compiles(self):
        if not shutil.which("osacompile"):
            self.skipTest("needs osacompile")
        with tempfile.TemporaryDirectory() as t:
            rt = wine.Runtime(**{**wine.asdict(self.CX), "bottle": "b"})
            app = wine.write_launcher(rt, Path(t) / "game dir", Path(t) / "Fallout 2 (Wine).app", "Fallout 2 (Wine)")
            self.assertTrue((app / "Contents" / "Resources" / "Scripts" / "main.scpt").exists())
            src = subprocess.run(["osadecompile", str(app)], capture_output=True, text=True).stdout
            self.assertIn("--dll ddraw=n,b", src)
            self.assertIn("game dir", src)


class SfallModStepsTest(unittest.TestCase):
    def test_non_zip_archive_and_profile_filtered_steps(self):
        if not shutil.which("bsdtar"):
            self.skipTest("needs bsdtar")
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            src = t / "src" / "mods" / "InventoryFilter.dat"
            src.mkdir(parents=True)
            (src / "InvenFilter.ini").write_text("x")
            (t / "src" / "readme.txt").write_text("r")
            arc = t / "if.7z"
            subprocess.run(["bsdtar", "--format", "7zip", "-cf", str(arc), "-C", str(t / "src"), "."], check=True)
            g = make_vanilla(t / "game")
            extract_zip(make_rpu_zip(t / "rpu.zip"), g)
            mods.rpu_postinstall(g)
            m = {x.id: x for x in mods.load_manifest()["mods"]}
            mods.apply_steps(m["inventory-filter"], arc, g, {"profile": "wine-rp"})
            self.assertTrue((g / "mods" / "InventoryFilter.dat" / "InvenFilter.ini").exists())
            self.assertFalse((g / "readme.txt").exists())  # include=["mods/*"]
            self.assertEqual(CfgFile(g / "ddraw.ini").get("Debugging", "AllowUnsafeScripting"), "1")
            self.assertIn("InventoryFilter.dat", (g / "mods" / "mods_order.txt").read_text())

            # lossless music: wine keeps .acm and turns on DirectShow; ce moves .acm away
            wavzip = t / "music.zip"
            with zipfile.ZipFile(wavzip, "w") as z:
                z.writestr("01hub.wav", "w")
            mods.apply_steps(m["music-lossless"], wavzip, g, {"profile": "wine-rp"})
            self.assertTrue((g / "data" / "sound" / "music" / "01hub.acm").exists())
            self.assertEqual(CfgFile(g / "ddraw.ini").get("Sound", "AllowDShowSound"), "1")
            mods.apply_steps(m["music-lossless"], wavzip, g, {"profile": "ce-rp"})
            self.assertFalse((g / "data" / "sound" / "music" / "01hub.acm").exists())

    def test_git_blob_checksum(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "x.rar"
            f.write_bytes(b"hello")
            good = hashlib.sha1(b"blob 5\0hello").hexdigest()
            a = github.Asset("r", "v1", "x.rar", "", 5, None, "", git_sha1=good)
            self.assertTrue(github._valid(f, a))
            a.git_sha1 = "0" * 40
            self.assertFalse(github._valid(f, a))

    def test_wine_profile_mod_selection(self):
        m = mods.load_manifest()
        prof = installer.PROFILES["wine-rp"]
        self.assertEqual([x.id for x in installer.choose_mods(m, prof, None, True)],
                         ["rpu", "fo2tweaks", "music-lossless", "inventory-filter"])
        with self.assertRaises(InstallError):
            installer.choose_mods(m, installer.PROFILES["ce-rp"], ["inventory-filter"], False)


# ----------------------------------------------------------------------------- Nexus Mods


class FakeNexus:
    """Stands in for the Nexus API: files are served from local file:// URLs."""

    def __init__(self, t: Path, premium: bool):
        self.t, self.premium, self.calls = t, premium, []
        self.blobs: dict[int, Path] = {}   # file_id -> file

    def add(self, file_id: int, name: str, data: bytes) -> Path:
        p = self.t / "cdn" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        self.blobs[file_id] = p
        return p

    def __call__(self, path: str, key=None):
        self.calls.append(path)
        if path == "/users/validate.json":
            return {"name": "tester", "is_premium": self.premium}
        if path.endswith("/files.json"):
            return {"files": [
                {"file_id": 724, "name": "VOCK Fallout 2", "category_name": "MAIN", "version": "1.15",
                 "file_name": "VOCK Fallout 2-176-1-15.zip", "size_kb": 1, "uploaded_timestamp": 200},
                {"file_id": 600, "name": "VOCK Fallout 2", "category_name": "OLD_VERSION", "version": "1.14",
                 "file_name": "old.zip", "size_kb": 1, "uploaded_timestamp": 100},
                {"file_id": 725, "name": "VOCK Fo2 Floats", "category_name": "OPTIONAL", "version": "1.15",
                 "file_name": "floats.zip", "size_kb": 1, "uploaded_timestamp": 200},
            ]}
        m = re.search(r"/files/(\d+)/download_link\.json(\?.*)?$", path)
        if m:
            if not self.premium and not m.group(2):
                raise InstallError("Nexus requires Premium for direct download links")
            return [{"name": "CDN", "short_name": "cdn", "URI": self.blobs[int(m.group(1))].as_uri()}]
        m = re.search(r"/md5_search/([0-9a-f]+)\.json$", path)
        if m:
            for fid, p in self.blobs.items():
                if hashlib.md5(p.read_bytes()).hexdigest() == m.group(1):
                    return [{"mod": {"mod_id": 176, "name": "VOCK"}, "file_details": {"file_id": fid, "name": "x"}}]
            raise InstallError("Nexus: not found (md5)")
        raise AssertionError(f"unexpected API call {path}")


class NexusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name).resolve()
        nexus._premium = None
        self.queue = mock.patch.object(nexus, "QUEUE_DIR", self.t / "queue")
        self.queue.start()

    def tearDown(self):
        self.queue.stop()
        self.tmp.cleanup()
        nexus._premium = None

    def asset(self, api, name="^VOCK Fallout 2$", key="main"):
        with mock.patch.object(nexus, "_get", api):
            return nexus.resolve("fallout2", 176, nexus.FileSpec(name, ("MAIN", "OPTIONAL"), key))

    def test_resolve_picks_current_file(self):
        a = self.asset(FakeNexus(self.t, True))
        self.assertEqual((a.meta["file_id"], a.tag, a.source), (724, "1.15", "nexus"))
        with self.assertRaisesRegex(InstallError, "no current file"):
            self.asset(FakeNexus(self.t, True), "^Nope$")

    def test_nxm_parse_queue_and_expiry(self):
        d = nexus.parse_nxm("nxm://fallout2/mods/176/files/724?key=abc&expires=9999999999&user_id=1")
        self.assertEqual((d["game"], d["mod_id"], d["file_id"], d["key"]), ("fallout2", 176, 724, "abc"))
        nexus.queue_nxm("nxm://fallout2/mods/176/files/724?key=abc&expires=9999999999&user_id=1")
        self.assertEqual(nexus._queued({"game": "fallout2", "mod_id": 176, "file_id": 724})["key"], "abc")
        nexus.queue_nxm("nxm://fallout2/mods/176/files/725?key=old&expires=1&user_id=1")
        self.assertIsNone(nexus._queued({"game": "fallout2", "mod_id": 176, "file_id": 725}))
        with self.assertRaises(InstallError):
            nexus.parse_nxm("https://example.com/")

    def test_premium_download_is_verified_and_cached(self):
        api = FakeNexus(self.t, premium=True)
        api.add(724, "vock.zip", b"vock-data")
        a = self.asset(api)
        with mock.patch.object(nexus, "_get", api):
            p = nexus.download(a, self.t / "cache")
            self.assertEqual(p.read_bytes(), b"vock-data")
            n = len(api.calls)
            self.assertEqual(nexus.download(a, self.t / "cache"), p)  # cached: no more API calls
            self.assertEqual(len(api.calls), n)

    def test_md5_mismatch_is_rejected(self):
        api = FakeNexus(self.t, premium=True)
        api.add(724, "vock.zip", b"vock-data")
        a = self.asset(api)
        real = api.__call__
        def tampered(path, key=None):
            if "/md5_search/" in path:
                raise InstallError("Nexus: not found (md5)")
            return real(path, key)
        with mock.patch.object(nexus, "_get", tampered):
            with self.assertRaisesRegex(InstallError, "md5 mismatch"):
                nexus.download(a, self.t / "cache")
        self.assertFalse(any((self.t / "cache").rglob("*.zip*")))

    def test_free_account_uses_clicked_nxm_link(self):
        api = FakeNexus(self.t, premium=False)
        api.add(724, "vock.zip", b"vock-data")
        a = self.asset(api)
        opened = []

        def fake_run(cmd, *a_, **k):
            opened.append(cmd)
            # the "click": the browser hands the nxm link to the handler app
            nexus.queue_nxm("nxm://fallout2/mods/176/files/724?key=k1&expires=9999999999&user_id=1")
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(nexus, "_get", api), mock.patch.object(nexus, "handler_installed", return_value=True), \
             mock.patch.object(nexus, "interactive", return_value=True), \
             mock.patch.object(nexus.subprocess, "run", fake_run), mock.patch.object(nexus.time, "sleep"):
            p = nexus.download(a, self.t / "cache")
        self.assertEqual(p.read_bytes(), b"vock-data")
        self.assertIn("nmm=1", opened[0][1])
        self.assertTrue(any("key=k1&expires=9999999999" in c for c in api.calls))
        self.assertIsNone(nexus._queued(a.meta))  # one-time key consumed

    def test_free_account_without_handler_explains(self):
        api = FakeNexus(self.t, premium=False)
        a = self.asset(api)
        with mock.patch.object(nexus, "_get", api), mock.patch.object(nexus, "handler_installed", return_value=False):
            with self.assertRaisesRegex(InstallError, "nexus handler"):
                nexus.download(a, self.t / "cache")

    def test_import_identifies_by_md5(self):
        api = FakeNexus(self.t, premium=False)
        src = api.add(725, "my download.zip", b"floats")
        with mock.patch.object(nexus, "_get", api):
            [p] = nexus.import_file(src, self.t / "cache")
            a = self.asset(api, "^VOCK Fo2 Floats$", "floats")
            self.assertEqual(nexus.download(a, self.t / "cache"), p)  # found despite a different name
            other = self.t / "random.zip"
            other.write_bytes(b"unknown")
            with self.assertRaisesRegex(InstallError, "doesn't know"):
                nexus.import_file(other, self.t / "cache")

    def test_require_key_message(self):
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(nexus, "api_key", return_value=None):
            with self.assertRaisesRegex(InstallError, "settings/api-keys"):
                nexus.require_key()

    def test_handler_app_claims_nxm(self):
        if not shutil.which("osacompile"):
            self.skipTest("needs osacompile")
        app = nexus.build_handler_app(self.t / "h.app", python="/usr/bin/python3", package_parent=self.t)
        plist = subprocess.run(["plutil", "-convert", "json", "-o", "-", str(app / "Contents/Info.plist")],
                               capture_output=True, text=True).stdout
        info = json.loads(plist)
        self.assertEqual(info["CFBundleURLTypes"][0]["CFBundleURLSchemes"], ["nxm"])
        self.assertEqual(info["CFBundleIdentifier"], nexus.HANDLER_ID)
        src = subprocess.run(["osadecompile", str(app)], capture_output=True, text=True).stdout
        self.assertIn("-m f2install nexus nxm", src)


class NexusCatalogTest(unittest.TestCase):
    def test_requires_pulls_in_dependencies_in_order(self):
        m = mods.load_manifest()
        ids = [x.id for x in installer.choose_mods(m, installer.PROFILES["wine-rp"], ["vock"], False)]
        self.assertEqual(ids, ["rpu", "talking-heads", "that", "talking-heads-that-rpu-patch", "vock"])

    def test_all_mods_skips_nexus(self):
        m = mods.load_manifest()
        ids = [x.id for x in installer.choose_mods(m, installer.PROFILES["ce-rp"], None, True)]
        self.assertNotIn("vock", ids)
        self.assertNotIn("talking-heads", ids)

    def test_install_dats_any_layout_and_optional_steps(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            g = make_vanilla(t / "game")
            extract_zip(make_rpu_zip(t / "rpu.zip"), g)
            mods.rpu_postinstall(g)
            main = t / "main.zip"
            with zipfile.ZipFile(main, "w") as z:
                z.writestr("VOCK 1.15/mods/vock-fo2.dat", "v")   # nested
                z.writestr("readme.txt", "r")
            ini = t / "ini.zip"
            with zipfile.ZipFile(ini, "w") as z:
                z.writestr("vock-fo2.ini", "[Additions]\r\n")      # at root
            vock = {x.id: x for x in mods.load_manifest()["mods"]}["vock"]
            mods.apply_steps(vock, {"main": main, "ini": ini}, g, {"profile": "wine-rp"})  # floats/pipboy not chosen
            self.assertTrue((g / "mods" / "vock-fo2.dat").exists())
            self.assertTrue((g / "mods" / "vock-fo2.ini").exists())
            self.assertFalse((g / "readme.txt").exists())
            order = (g / "mods" / "mods_order.txt").read_text().split()
            self.assertEqual(order[-1], "vock-fo2.dat")
            self.assertNotIn("vock-fo2.ini", order)

    def test_plan_needs_key_for_nexus_mods(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            vanilla = make_vanilla(t / "v")
            args = argparse.Namespace(profile="ce-rp", root=str(t / "games"), gog_installer=None, game_dir=str(vanilla),
                                      force=False, mods=["vock"], all_mods=False, resolution="1710x1107", scale=2,
                                      windowed=2)
            fake_ce = github.Asset("r", "continious", "ce.dmg", "", 1, None, "2026-11-20")
            with mock.patch.object(installer, "find_asset", return_value=fake_ce), \
                 mock.patch.object(nexus, "api_key", return_value=None):
                with self.assertRaisesRegex(InstallError, "API key"):
                    installer.make_plan(args, dict(config.DEFAULTS))


class AddModsTest(unittest.TestCase):
    def test_add_nexus_mods_from_downloads_in_load_order(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t).resolve()
            dest = t / "games" / "wine-rp"
            g = make_vanilla(dest)
            extract_zip(make_rpu_zip(t / "rpu.zip"), g)
            mods.rpu_postinstall(g)
            (g / "mods" / "mods_order.txt").write_text("rpu.dat\nparty_orders.dat\nfo2tweaks.dat\nInventoryFilter.dat\n")
            config.write_state(dest, {"profile": "wine-rp", "mods": {"rpu": {"tag": "v2.4.34"}}})
            dl = t / "dl"
            dl.mkdir()
            def z(name, inner):
                with zipfile.ZipFile(dl / name, "w") as zf:
                    for n in inner:
                        zf.writestr(n, n)
            z("RPU - Talking Heads Addon-45-3-7-1716325907.zip", ["talking_heads.dat", "Readme.txt"])
            z("THAT Main File - Voices for Talking Heads-67-0-4-0-1689485927.zip", ["THAT/mods/talking_heads_audio.dat"])
            z("RPU 2.4.34 Patch-45-2-0-1771639299.zip", ["talking_heads_that_rpu_map_update_patch.dat", "Readme.txt"])
            z("VOCK Fallout 2 176 1.15 2026-11-13T03-52Z 39gLGyrk.zip", ["vock-fo2.dat"])
            z("VOCK Fo2 ini 176 1.15 2026-11-13T03-54Z mVJMbYEW.zip", ["vock-fo2.ini"])
            z("VOCK Fo2 Floats 176 1.15 2026-11-13T03-52Z DnC03wf7.zip", ["vock-fo2-floats.dat"])
            z("unrelated 12 1.0.zip", ["other.dat"])
            with mock.patch.object(nexus, "api_key", return_value=None):
                installer.add_mods(dest, ["vock"], sorted(dl.iterdir()))
            order = (g / "mods" / "mods_order.txt").read_text().split()
            self.assertEqual(order, ["rpu.dat", "party_orders.dat", "talking_heads.dat", "talking_heads_audio.dat",
                                     "talking_heads_that_rpu_map_update_patch.dat", "vock-fo2.dat",
                                     "vock-fo2-floats.dat", "fo2tweaks.dat", "InventoryFilter.dat"])
            self.assertTrue((g / "mods" / "vock-fo2.ini").exists())
            self.assertFalse((g / "mods" / "other.dat").exists())
            self.assertEqual(len(list((g / "backup").glob("mods_order-*.txt"))), 1)
            st = config.read_state(dest)["mods"]
            self.assertEqual((st["vock"]["tag"], st["talking-heads"]["tag"], st["that"]["tag"]), ("1.15", "3.7", "0.4.0"))
            # nothing left to add the second time
            with mock.patch.object(nexus, "api_key", return_value=None):
                installer.add_mods(dest, ["vock"], sorted(dl.iterdir()))
            self.assertEqual(len(list((g / "backup").glob("mods_order-*.txt"))), 1)

    def test_add_finds_files_in_cache(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t).resolve()
            dest = t / "games" / "wine-rp"
            g = make_vanilla(dest)
            (g / "mods").mkdir()
            (g / "mods" / "mods_order.txt").write_text("rpu.dat\nfo2tweaks.dat\n")
            config.write_state(dest, {"profile": "wine-rp", "mods": {"rpu": {}}})
            d = t / "games" / "downloads" / "nexus__fallout2__45" / "305"
            d.mkdir(parents=True)
            with zipfile.ZipFile(d / "RPU - Talking Heads Addon-45-3-7-1716325907.zip", "w") as zf:
                zf.writestr("talking_heads.dat", "th")
            with mock.patch.object(nexus, "api_key", return_value=None):
                installer.add_mods(dest, ["talking-heads"], [])
            self.assertEqual((g / "mods" / "mods_order.txt").read_text().split(), ["rpu.dat", "talking_heads.dat", "fo2tweaks.dat"])

    def test_replaced_ini_is_backed_up_once(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            g = t / "game"
            (g / "mods").mkdir(parents=True)
            (g / "mods" / "npcarmor.ini").write_text("original")
            for i, body in enumerate(["first mod", "second mod"]):
                arc = t / f"m{i}.zip"
                with zipfile.ZipFile(arc, "w") as zf:
                    zf.writestr("mods/npcarmor.ini", body)
                    zf.writestr(f"mods/m{i}.dat", "d")
                mods.install_dats(arc, g, add_to_order=False)
            self.assertEqual((g / "mods" / "npcarmor.ini").read_text(), "second mod")
            self.assertEqual((g / "backup" / "replaced-ini" / "npcarmor.ini").read_text(), "original")

    def test_add_reports_missing_download(self):
        with tempfile.TemporaryDirectory() as t:
            dest = Path(t) / "wine-rp"
            dest.mkdir()
            config.write_state(dest, {"profile": "wine-rp", "mods": {"rpu": {}}})
            with self.assertRaisesRegex(InstallError, "Manual download"):
                installer.add_mods(dest, ["talking-heads"], [])


def make_fake_dmg(path: Path, app_name: str) -> None:
    src = path.parent / "dmgsrc"
    app = src / app_name / "Contents"
    (app / "MacOS").mkdir(parents=True)
    (app / "Resources").mkdir()
    (app / "Resources" / "ce.dat").write_text("ce")
    (app / "Info.plist").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>'
        "<key>CFBundleShortVersionString</key><string>9.9.9</string></dict></plist>"
    )
    subprocess.run(["hdiutil", "create", "-quiet", "-fs", "HFS+", "-srcfolder", str(src), "-volname", "T", str(path)],
                   check=True)


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("hdiutil"), "needs macOS hdiutil")
class EndToEndTest(unittest.TestCase):
    """Full install with fake assets standing in for GitHub downloads."""

    def test_install_and_reinstall_keeps_saves(self):
        app_name = mods.load_manifest()["engine"]["app_name"]
        with tempfile.TemporaryDirectory() as t:
            t = Path(t).resolve()
            vanilla = make_vanilla(t / "vanilla")
            dmg = t / "ce.dmg"
            make_fake_dmg(dmg, app_name)
            rpu = make_rpu_zip(t / "rpu_v2.4.34.zip")
            files = {"ce.dmg": dmg, "rpu_v2.4.34.zip": rpu}

            def fake_find(repo, pattern, tag=None, fallback_latest=False):
                name = "ce.dmg" if "Community" in pattern else "rpu_v2.4.34.zip"
                p = files[name]
                return github.Asset(repo, tag or "v2.4.34", name, "file://" + str(p), p.stat().st_size,
                                    hashlib.sha256(p.read_bytes()).hexdigest(), "2026-11-20T00:00:00Z")

            def fake_download(asset, cache):
                return files[asset.name]

            args = argparse.Namespace(profile="ce-rp", root=str(t / "games"), gog_installer=None,
                                      game_dir=str(vanilla), force=False, mods=[], all_mods=False,
                                      resolution="1710x1107", scale=2, windowed=2)
            with mock.patch.object(installer, "find_asset", fake_find), \
                 mock.patch.object(installer, "download", fake_download):
                plan = installer.make_plan(args, dict(config.DEFAULTS))
                app = installer.install(plan)
                dest = t / "games" / "ce-rp"
                self.assertTrue((app / "Contents" / "Resources" / "ce.dat").exists())
                self.assertEqual(app.parent, dest)
                self.assertTrue((dest / "mods" / "rpu.dat").exists())
                cfg = CfgFile(dest / "fallout2.cfg")
                self.assertEqual(cfg.get("screen", "resolution_x"), "1710")
                self.assertEqual(cfg.get("sound", "music_path1"), "data\\sound\\music\\")
                state = config.read_state(dest)
                self.assertEqual(state["engine"]["version"], "9.9.9")
                self.assertFalse((t / "games" / ".ce-rp.staging").exists())

                # existing profile is refused without --force
                with self.assertRaises(InstallError):
                    installer.make_plan(args, dict(config.DEFAULTS))

                (dest / "data" / "savegame" / "slot02").mkdir()
                (dest / "data" / "savegame" / "slot02" / "save.dat").write_text("mine")
                args.force = True
                installer.install(installer.make_plan(args, dict(config.DEFAULTS)))
                self.assertEqual((dest / "data" / "savegame" / "slot02" / "save.dat").read_text(), "mine")
                self.assertEqual(len(list((t / "games").glob("ce-rp.old-*"))), 1)


    def test_fo1in2_profile(self):
        app_name = mods.load_manifest()["engine"]["app_name"]
        with tempfile.TemporaryDirectory() as t:
            t = Path(t).resolve()
            vanilla = make_vanilla(t / "vanilla")
            (t / "f1").mkdir()
            f1 = make_f1_master(t / "f1" / "master.dat")
            dmg = t / "ce.dmg"
            make_fake_dmg(dmg, app_name)
            zipf = make_fo1in2_zip(t / "Fallout1in2.zip")
            files = {"ce.dmg": dmg, "Fallout1in2.zip": zipf}

            def fake_find(repo, pattern, tag=None, fallback_latest=False):
                name = "ce.dmg" if "Community" in pattern else "Fallout1in2.zip"
                p = files[name]
                return github.Asset(repo, tag or "v2.0.3911", name, "file://" + str(p), p.stat().st_size,
                                    None, "2026-11-20T00:00:00Z")

            args = argparse.Namespace(profile="ce-fo1in2", root=str(t / "games"), gog_installer=None,
                                      game_dir=str(vanilla), force=False, mods=None, all_mods=False,
                                      resolution="1710x1107", scale=2, windowed=2, f1_installer=None,
                                      f1_master_dat=str(f1), fo1in2_extras=["InterfaceUpscaled"])
            with mock.patch.object(installer, "find_asset", fake_find), \
                 mock.patch.object(installer, "download", lambda a, c: files[a.name]):
                app = installer.install(installer.make_plan(args, dict(config.DEFAULTS)))
            dest = t / "games" / "ce-fo1in2"
            mod = dest / "Fallout1in2"
            self.assertEqual(app, mod / app_name)
            self.assertTrue((dest / "master.dat").exists())                       # Fallout 2 base
            self.assertEqual((mod / "data" / "maps" / "v13ent.map").read_bytes(), b"stored-map")
            self.assertEqual((mod / "data" / "art" / "critters" / "hanpwr.frm").read_bytes(), b"ABCABCABC")
            self.assertFalse((mod / "ce.dat").exists())                          # engine's own ce.dat wins
            self.assertTrue((mod / "backup" / "ce.dat").exists())
            self.assertFalse((mod / "utils").exists())
            self.assertFalse((mod / "undat.sh").exists())
            self.assertIn("\nInterfaceUpscaled", (mod / "mods" / "mods_order.txt").read_text())
            cfg = CfgFile(mod / "Fallout2.cfg")
            self.assertEqual(cfg.get("screen", "resolution_x"), "1710")
            self.assertEqual(cfg.get("screen", "windowed"), "2")
            self.assertEqual(cfg.get("system", "master_dat"), "..\\master.dat")
            state = config.read_state(dest)
            self.assertEqual(state["app"], f"Fallout1in2/{app_name}")

            # update re-installs the app in the same subfolder
            newer = github.Asset("r", "continious", "ce.dmg", "", dmg.stat().st_size, "different", "2026-11-21")
            with mock.patch.object(installer, "find_asset", lambda *a, **k: newer if "Community" in a[1] else fake_find(*a, **k)), \
                 mock.patch.object(installer, "download", lambda a, c: files[a.name]):
                installer.update(dest)
            self.assertTrue((mod / app_name / "Contents" / "Info.plist").exists())
            self.assertFalse((dest / app_name).exists())
            self.assertEqual(config.read_state(dest)["engine"]["sha256"], "different")


    def test_wine_profile(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t).resolve()
            vanilla = make_vanilla(t / "vanilla")
            rpu = make_rpu_zip(t / "rpu_v2.4.34.zip")

            def fake_find(repo, pattern, tag=None, fallback_latest=False):
                self.assertNotIn("Community", pattern, "wine profile must not fetch fallout2-ce")
                return github.Asset(repo, "v2.4.34", rpu.name, "", rpu.stat().st_size, None, "")

            rt = wine.Runtime("crossover", "/x/CrossOver.app/Contents/SharedSupport/CrossOver/bin/wine", "CrossOver 26.1")

            def fake_prepare(r, profile_id, prefixes):
                r.bottle = f"f2install-{profile_id}"
                return r

            args = argparse.Namespace(profile="wine-rp", root=str(t / "games"), gog_installer=None,
                                      game_dir=str(vanilla), force=False, mods=[], all_mods=False,
                                      resolution="1710x1107", scale=2, windowed=2, wine="crossover")
            with mock.patch.object(installer, "find_asset", fake_find), \
                 mock.patch.object(installer, "download", lambda a, c: rpu), \
                 mock.patch.object(wine, "choose", return_value=rt), \
                 mock.patch.object(wine, "prepare", fake_prepare):
                plan = installer.make_plan(args, dict(config.DEFAULTS))
                self.assertIsNone(plan.engine_asset)
                launcher = installer.install(plan)
            dest = t / "games" / "wine-rp"
            self.assertEqual(launcher, dest / installer.LAUNCHER_APP)
            self.assertTrue((launcher / "Contents" / "Info.plist").exists())
            self.assertFalse(any(dest.glob("*Community Edition.app")))
            self.assertEqual(CfgFile(dest / "f2_res.ini").get("MAIN", "SCALE_2X"), "1")
            state = config.read_state(dest)
            self.assertEqual(state["engine"]["runtime"]["bottle"], "f2install-wine-rp")
            with mock.patch.object(wine.subprocess, "Popen") as popen:
                from f2install import cli
                cli.main(["--root", str(t / "games"), "play", "--profile", "wine-rp"])
            argv = popen.call_args.args[0]
            self.assertEqual(argv[:3], [rt.wine, "--bottle", "f2install-wine-rp"])
            self.assertEqual(popen.call_args.kwargs["cwd"], dest)


AI_TXT = """[PARTY A CUSTOM]
packet_num=10
max_dist=12
min_to_hit=10
min_hp=10
aggression=45
hurt_too_much=blind,crippled_legs
secondary_freq=10
called_freq=10
font=101
color=58
outline_color=55
chance=25
run_start=1
run_end=2
move_start=3
move_end=4
attack_start=5
attack_end=6
miss_start=7
miss_end=8
hit_head_start=1
hit_head_end=2
hit_left_arm_start=1
hit_left_arm_end=2
hit_right_arm_start=1
hit_right_arm_end=2
hit_torso_start=1
hit_torso_end=2
hit_right_leg_start=1
hit_right_leg_end=2
hit_left_leg_start=1
hit_left_leg_end=2
hit_eyes_start=1
hit_eyes_end=2
hit_groin_start=1
hit_groin_end=2
area_attack_mode=be_sure
best_weapon=ranged
distance=charge
attack_who=closest
chem_use=sometimes
run_away_mode=coward
chem_primary_desire=81
disposition=custom
"""


def ai_section(num: int, disposition: str = "custom") -> str:
    return AI_TXT.replace("packet_num=10", f"packet_num={num}").replace("disposition=custom", f"disposition={disposition}") \
        .replace("[PARTY A CUSTOM]", f"[P{num}]")


def write_dat2(path: Path, files_: dict[str, bytes]) -> None:
    import struct, zlib
    data, tree, off = b"", b"", 0
    for name, raw in files_.items():
        packed = zlib.compress(raw)
        tree += struct.pack("<I", len(name)) + name.encode() + struct.pack("<BIII", 1, len(raw), len(packed), off)
        data += packed
        off += len(packed)
    tree = struct.pack("<I", len(files_)) + tree
    path.write_bytes(data + tree + struct.pack("<II", len(tree), len(data) + len(tree) + 8))


def fake_save(count: int, packets: list[int], party_len: int = 2) -> bytes:
    """SAVE.DAT bytes with just the blocks savegame.py looks at, for `count` party entries."""
    import struct
    i = lambda *v: struct.pack(f">{len(v)}i", *v)
    b = b"HEADER" * 10 + i(*range(19)) + i(3, 8, 14, -1)
    perks = [0] * (count * savegame.PERK_COUNT)
    perks[5] = 1
    b += i(*perks) + i(0)  # perks, combat state (not in combat)
    for n in packets:
        b += savegame.encode_ai_packet(savegame.ai_packets(ai_section(n))[n])
    b += i(4, 7, 9000, 0, 0) + b"\x05" * 33  # stats, then filler up to the movies
    b += bytes([1] * 4 + [0] * 13) + i(*([0] * savegame.SKILL_USES))
    b += i(party_len, 20000, *range(100, 100 + party_len - 1))
    levels = [0] * ((count - 1) * 3)
    levels[0:3] = [2, 6, 1]
    b += i(*levels) + i(1, 500, 3, 77, 5, 0) + i(1, 0, 0, 1)  # queue: one script event; interface
    return b


class SaveGameTest(unittest.TestCase):
    def party(self, pids_ai: list[tuple[int, int, str]]) -> savegame.PartyInfo:
        ai = "".join(ai_section(n, d) for _, n, d in pids_ai)
        info = savegame.PartyInfo([], savegame.ai_packets(ai))
        for pid, n, _ in pids_ai:
            path = f"proto\\critters\\{pid & 0xFFFFFF:08d}.pro"
            info.members.append(savegame.PartyMember(pid, path, n))
            info.protos[path] = b"proto%d" % pid
        return info

    def test_encode_ai_packet(self):
        import struct
        v = struct.unpack(">45i", savegame.encode_ai_packet(savegame.ai_packets(AI_TXT)[10]))
        self.assertEqual(v[:6], (10, 12, 10, 10, 45, 0x40 | 0x0C))
        self.assertEqual(v[34:36], (1, 3))            # hit_groin_end + 1, as aiInit does
        self.assertEqual(v[36:42], (2, 4, 1, 4, 3, 0))  # enums; run_away_mode shifted down by one
        self.assertEqual(v[42:], (81, -1, -1))
        self.assertTrue(savegame.saves_ai(savegame.ai_packets(AI_TXT)[10]))
        self.assertFalse(savegame.saves_ai(savegame.ai_packets(ai_section(3, "aggressive"))[3]))

    def test_migrate_appended_members(self):
        old = self.party([(0x1000001, 10, "custom"), (0x1000002, 11, "aggressive"), (0x1000003, 12, "custom")])
        new = self.party([(0x1000001, 10, "custom"), (0x1000002, 11, "aggressive"), (0x1000003, 12, "custom"),
                          (0x1000004, 13, "custom"), (0x1000005, 14, "coward")])
        before = fake_save(3, [10, 12])
        after = savegame.migrate_save_dat(before, old, new)
        self.assertEqual(after, fake_save(5, [10, 12, 13]))
        with self.assertRaises(savegame.MigrationError):   # already migrated
            savegame.migrate_save_dat(after, old, new)

    def test_migrate_refuses_reordered_party(self):
        old = self.party([(0x1000001, 10, "custom"), (0x1000002, 12, "custom")])
        new = self.party([(0x1000002, 12, "custom"), (0x1000001, 10, "custom"), (0x1000003, 13, "custom")])
        with self.assertRaises(savegame.MigrationError):
            savegame.migrate_save_dat(fake_save(2, [10, 12]), old, new)

    def test_migrate_slots_and_protos(self):
        import gzip
        old = self.party([(0x1000001, 10, "custom"), (0x1000002, 12, "custom")])
        new = self.party([(0x1000001, 10, "custom"), (0x1000002, 12, "custom"), (0x1000003, 13, "custom")])
        with tempfile.TemporaryDirectory() as t:
            game = Path(t)
            for name, data in (("SLOT01", fake_save(2, [10, 12])), ("SLOT02", b"garbage" * 100)):
                (game / "data/savegame" / name).mkdir(parents=True)
                (game / "data/savegame" / name / "SAVE.DAT").write_bytes(data)
            r = savegame.migrate(game, old, new)
            self.assertEqual(r.migrated, ["SLOT01"])
            self.assertIn("SLOT02", r.skipped)
            self.assertEqual((game / "data/savegame/SLOT01/SAVE.DAT").read_bytes(), fake_save(3, [10, 12, 13]))
            self.assertEqual(gzip.open(game / "data/savegame/SLOT01/proto/critters/00000003.pro").read(), b"proto%d" % 0x1000003)
            self.assertEqual((r.backup / "SLOT01/SAVE.DAT").read_bytes(), fake_save(2, [10, 12]))

    def test_game_files_priority_and_read_party(self):
        with tempfile.TemporaryDirectory() as t:
            game = Path(t)
            (game / "mods").mkdir()
            party = lambda *pids: "".join(f"[Party Member {k}]\nparty_member_pid={p}\n" for k, p in enumerate(pids)).encode()
            lst = b"00000001.pro\n00000002.pro\n00000003.pro\n"
            pro = lambda n: bytes(36) + n.to_bytes(4, "big") + bytes(8)
            write_dat2(game / "master.dat", {"data\\party.txt": party(16777216, 16777217),
                                             "data\\ai.txt": ai_section(10).encode(),
                                             "proto\\critters\\critters.lst": lst,
                                             "proto\\critters\\00000001.pro": pro(10)})
            write_dat2(game / "mods" / "a.dat", {"data\\party.txt": b"ignored: lower priority"})
            write_dat2(game / "mods" / "b.dat", {"data\\party.txt": party(16777216, 16777217, 16777219),
                                                 "data\\ai.txt": (ai_section(10) + ai_section(13)).encode(),
                                                 "proto\\critters\\00000003.pro": pro(13)})
            (game / "mods" / "mods_order.txt").write_text("a.dat\n;b.dat commented\nb.dat\n")
            info = savegame.read_party(dat2.GameFiles(game))
            self.assertEqual([m.pid for m in info.members], [16777216, 16777217, 16777219])
            self.assertEqual([m.ai_packet for m in info.members], [None, 10, 13])
            self.assertEqual(info.ai_sequence(), [10, 13])
            (game / "mods" / "mods_order.txt").write_text("b.dat\na.dat\n")
            self.assertEqual(dat2.GameFiles(game).read("data\\party.txt"), b"ignored: lower priority")


if __name__ == "__main__":
    unittest.main()
