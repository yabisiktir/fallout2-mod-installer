"""Keep save games loadable when a mod adds party members (companions).

A Fallout 2 save sizes three blocks of SAVE.DAT by the number of entries in
data/party.txt, and keeps a copy of every party member's proto in the slot folder:

  * perksLoad reads 119 perk ranks per party.txt entry,
  * aiLoad reads an AI packet (45 ints) for each entry whose packet disposition is
    "custom" (the engine stores "custom" as DISPOSITION_NONE and saves those),
  * partyMembersLoad reads level-up info (3 ints) per entry after the first,
  * SlotMap2Game restores proto/critters|items/<file>.pro for every entry and fails
    when one is missing.

When a mod appends entries to party.txt, saves made before it fail to load
("unable to load game") or crash. `migrate` pads the blocks with what a new game has
(zero perks, zero level-ups, the AI packet from ai.txt) and adds the new protos.

Blocks are found by structure, not fixed offsets, and every slot is re-parsed after
the change; a slot that doesn't match exactly is left alone. Layout as in
fallout2-ce's loadsave.cc (handlers: ... perks, combat, ai, stats ... game movies,
skill uses, party, queue, interface).
"""
from __future__ import annotations

import gzip
import re
import shutil
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

from .dat2 import GameFiles

PERK_COUNT = 119
AI_PACKET_INTS = 45
DUDE_PID = 0x01000000
KILL_TYPES = 19
MOVIE_COUNT = 17
SKILL_USES = 18 * 3
# Queue event types that carry extra data, and how many bytes (drug, withdrawal, script, radiation).
QUEUE_EXTRA = {0: 24, 2: 12, 3: 8, 6: 8}
QUEUE_TYPES = 14
INTERFACE_SIZE = 16

# ai.txt enum spellings, in the engine's order (combat_ai.cc).
_AREA = ["always", "sometimes", "be_sure", "be_careful", "be_absolutely_sure"]
_WHO = ["whomever_attacking_me", "strongest", "weakest", "whomever", "closest"]
_BEST = ["no_pref", "melee", "melee_over_ranged", "ranged_over_melee", "ranged", "unarmed",
         "unarmed_over_thrown", "random"]
_CHEM = ["clean", "stims_when_hurt_little", "stims_when_hurt_lots", "sometimes", "anytime", "always"]
_DIST = ["stay_close", "charge", "snipe", "on_your_own", "stay"]
_RUN = ["none", "coward", "finger_hurts", "bleeding", "not_feeling_good", "tourniquet", "never"]
_DISP = ["none", "custom", "coward", "defensive", "aggressive", "berserk"]
_HURT = {"blind": 0x40, "crippled": 0x3C, "crippled_legs": 0x0C, "crippled_arms": 0x30}
_HITS = ["head", "left_arm", "right_arm", "torso", "right_leg", "left_leg", "eyes", "groin"]


class MigrationError(Exception):
    pass


# --- game data ---------------------------------------------------------------

def parse_ini(text: str) -> list[tuple[str, dict[str, str]]]:
    sections: list[tuple[str, dict[str, str]]] = []
    cur = None
    for line in text.splitlines():
        line = line.split(";")[0].strip()
        m = re.match(r"\[(.*)\]$", line)
        if m:
            cur = {}
            sections.append((m.group(1), cur))
        elif cur is not None and "=" in line:
            k, v = line.split("=", 1)
            cur[k.strip().lower()] = v.strip()
    return sections


def party_pids(text: str) -> list[int]:
    return [int(s["party_member_pid"]) for _, s in parse_ini(text) if "party_member_pid" in s]


def _match(value: str, keys: list[str]) -> int:
    hit = -1
    for i, k in enumerate(keys):
        if value.lower() == k:
            hit = i
    return hit


def ai_packets(text: str) -> dict[int, dict[str, str]]:
    """packet_num -> section; the first section with a number wins, as in the engine."""
    out: dict[int, dict[str, str]] = {}
    for _, s in parse_ini(text):
        if "packet_num" in s:
            out.setdefault(int(s["packet_num"]), s)
    return out


def saves_ai(packet: dict[str, str] | None) -> bool:
    """Whether the engine writes this packet into saves (disposition "custom")."""
    return packet is not None and _match(packet.get("disposition", ""), _DISP) == 1


def encode_ai_packet(s: dict[str, str]) -> bytes:
    """The 45 ints aiPacketWrite produces for a packet freshly read from ai.txt."""
    i = lambda k: int(s[k])
    hurt = 0
    for part in s.get("hurt_too_much", "").lower().split(","):
        hurt |= _HURT.get(part.strip(), 0)
    v = [i("packet_num"), i("max_dist"), i("min_to_hit"), i("min_hp"), i("aggression"), hurt,
         i("secondary_freq"), i("called_freq"), i("font"), i("color"), i("outline_color"), i("chance")]
    for k in ("run", "move", "attack", "miss"):
        v += [i(k + "_start"), i(k + "_end")]
    for h in _HITS:
        # aiInit bumps hit_groin_end by one after reading it.
        v += [i(f"hit_{h}_start"), i(f"hit_{h}_end") + (1 if h == "groin" else 0)]
    for key, keys in (("area_attack_mode", _AREA), ("best_weapon", _BEST), ("distance", _DIST),
                      ("attack_who", _WHO), ("chem_use", _CHEM)):
        v.append(_match(s[key], keys) if key in s else -1)
    run = _match(s["run_away_mode"], _RUN) if "run_away_mode" in s else -1
    v.append(run - 1 if run >= 0 else run)
    chem = [-1, -1, -1]
    for j, x in enumerate(s.get("chem_primary_desire", "").split(",")[:3]):
        if x.strip():
            chem[j] = int(x)
    v += chem
    return struct.pack(f">{AI_PACKET_INTS}i", *v)


@dataclass
class PartyMember:
    pid: int
    proto_path: str | None      # e.g. proto\critters\00000550.pro
    ai_packet: int | None       # critters only

    @property
    def slot_path(self) -> str | None:
        """Where the save keeps its copy, relative to the slot folder."""
        return "/".join(self.proto_path.lower().split("\\")) if self.proto_path else None


@dataclass
class PartyInfo:
    members: list[PartyMember]
    ai: dict[int, dict[str, str]]
    protos: dict[str, bytes] = field(default_factory=dict)  # proto_path -> bytes

    @property
    def count(self) -> int:
        return len(self.members)

    def ai_sequence(self, upto: int | None = None) -> list[int]:
        """Packet numbers aiLoad reads, in order, for the first `upto` members."""
        return [m.ai_packet for m in self.members[:upto]
                if m.ai_packet is not None and saves_ai(self.ai.get(m.ai_packet))]


def read_party(files: GameFiles) -> PartyInfo | None:
    party = files.read("data\\party.txt")
    ai = files.read("data\\ai.txt")
    if party is None or ai is None:
        return None
    lists = {}
    for kind in ("critters", "items"):
        raw = files.read(f"proto\\{kind}\\{kind}.lst")
        lists[kind] = raw.decode("latin-1").splitlines() if raw else []
    info = PartyInfo([], ai_packets(ai.decode("latin-1")))
    for pid in party_pids(party.decode("latin-1")):
        kind = {0: "items", 1: "critters"}.get(pid >> 24)
        index = (pid & 0xFFFFFF) - 1
        path = packet = None
        if kind and pid != DUDE_PID and 0 <= index < len(lists[kind]) and lists[kind][index].split():
            path = f"proto\\{kind}\\{lists[kind][index].split()[0]}"
            data = files.read(path)
            if data is not None:
                info.protos[path] = data
                if kind == "critters" and len(data) >= 40:
                    packet = struct.unpack_from(">i", data, 36)[0]
            else:
                path = None
        info.members.append(PartyMember(pid, path, packet))
    return info


# --- SAVE.DAT ------------------------------------------------------------------

def _i32(b: bytes, o: int) -> int:
    return struct.unpack_from(">i", b, o)[0]


def _queue_end(b: bytes, q: int) -> int | None:
    n = _i32(b, q)
    if not 0 <= n < 500:
        return None
    o = q + 4
    for _ in range(n):
        if o + 12 > len(b):
            return None
        t = _i32(b, o + 4)
        if not 0 <= t < QUEUE_TYPES:
            return None
        o += 12 + QUEUE_EXTRA.get(t, 0)
    return o


def find_party_block(b: bytes, count: int) -> list[int]:
    """Offsets where the queue starts, i.e. right after `count`-1 level-up records."""
    end = len(b) - INTERFACE_SIZE
    hits = []
    for q in range(0, end):
        if _queue_end(b, q) != end:
            continue
        lv = q - (count - 1) * 12
        for length in range(1, 16):
            x = lv - 4 * (length + 1)
            head = x - MOVIE_COUNT - SKILL_USES * 4
            if head < 0 or _i32(b, x) != length or not 0 <= _i32(b, x + 4) < 100000:
                continue
            if not all(c in (0, 1) for c in b[head:head + MOVIE_COUNT]):
                continue
            if all(0 <= _i32(b, lv + 12 * k) <= 10 and 0 <= _i32(b, lv + 12 * k + 4) < 1000
                   and _i32(b, lv + 12 * k + 8) in (0, 1) for k in range(count - 1)):
                hits.append(q)
    return hits


def find_perks_block(b: bytes, count: int) -> list[int]:
    """Offsets of the perks block: 3 tagged skills + an empty 4th, after 19 kill counters."""
    hits = []
    size = count * PERK_COUNT
    for p in range(16 + KILL_TYPES * 4, len(b) - size * 4):
        tag = [_i32(b, p - 16 + 4 * k) for k in range(4)]
        if not (tag[3] == -1 and all(0 <= t < 18 for t in tag[:3]) and len(set(tag[:3])) == 3):
            continue
        if not all(0 <= _i32(b, p - 16 - KILL_TYPES * 4 + 4 * k) < 100000 for k in range(KILL_TYPES)):
            continue
        if all(0 <= _i32(b, p + 4 * k) <= 10 for k in range(size)):
            hits.append(p)
    return hits


def _ai_start(b: bytes, perks: int, count: int) -> int:
    o = perks + count * PERK_COUNT * 4
    if _i32(b, o) & 1:
        raise MigrationError("saved during combat")
    return o + 4


def _check_stats(b: bytes, o: int) -> None:
    unspent, level, xp = (_i32(b, o + 4 * k) for k in range(3))
    if not (0 <= unspent < 1000 and 1 <= level <= 99 and 0 <= xp < 10 ** 8):
        raise MigrationError("player stats don't follow the AI packets")


def _layout(b: bytes, info: PartyInfo, count: int) -> tuple[int, int, int]:
    """(perks offset, end of AI packets, queue offset) for a save with `count` entries."""
    perks = find_perks_block(b, count)
    queue = find_party_block(b, count)
    if len(perks) != 1 or len(queue) != 1:
        raise MigrationError(f"save layout not recognised for {count} party entries")
    seq = info.ai_sequence(count)
    o = _ai_start(b, perks[0], count)
    found = [_i32(b, o + AI_PACKET_INTS * 4 * k) for k in range(len(seq))]
    if found != seq:
        raise MigrationError(f"AI packets {found} don't match the expected {seq}")
    ai_end = o + AI_PACKET_INTS * 4 * len(seq)
    _check_stats(b, ai_end)
    return perks[0], ai_end, queue[0]


def migrate_save_dat(b: bytes, old: PartyInfo, new: PartyInfo) -> bytes:
    if [m.pid for m in new.members[:old.count]] != [m.pid for m in old.members]:
        raise MigrationError("the mod reorders or removes party members")
    if new.ai_sequence(old.count) != old.ai_sequence():
        raise MigrationError("the mod changes which existing companions keep AI data in saves")
    add = new.count - old.count
    perks, ai_end, queue = _layout(b, old, old.count)
    packets = b"".join(encode_ai_packet(new.ai[n]) for n in new.ai_sequence()[len(old.ai_sequence()):])
    # Insert from the back so earlier offsets stay valid.
    out = b[:queue] + bytes(add * 12) + b[queue:]
    out = out[:ai_end] + packets + out[ai_end:]
    at = perks + old.count * PERK_COUNT * 4
    out = out[:at] + bytes(add * PERK_COUNT * 4) + out[at:]
    _layout(out, new, new.count)  # must parse cleanly with the new party list
    return out


def slots(game: Path) -> list[Path]:
    root = game / "data" / "savegame"
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir()
                  if p.is_dir() and re.fullmatch(r"slot\d+", p.name, re.I) and (p / "SAVE.DAT").exists())


@dataclass
class Result:
    migrated: list[str]
    skipped: dict[str, str]
    backup: Path | None


def migrate(game: Path, old: PartyInfo, new: PartyInfo) -> Result:
    """Update every save slot from `old` to `new` party data. Backs up savegame/ first."""
    targets = slots(game)
    if not targets:
        return Result([], {}, None)
    backup = game / "backup" / f"savegame-{time.strftime('%Y%m%d-%H%M%S')}"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(game / "data" / "savegame", backup)
    migrated, skipped = [], {}
    new_members = new.members[old.count:]
    for slot in targets:
        dat = slot / "SAVE.DAT"
        try:
            out = migrate_save_dat(dat.read_bytes(), old, new)
        except MigrationError as e:
            skipped[slot.name] = str(e)
            continue
        dat.write_bytes(out)
        for m in new_members:
            if m.proto_path and m.slot_path:
                target = slot / m.slot_path
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with gzip.open(target, "wb") as f:
                        f.write(new.protos[m.proto_path])
        migrated.append(slot.name)
    return Result(migrated, skipped, backup)
