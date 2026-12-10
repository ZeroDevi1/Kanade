r"""通用钢琴伴奏谱导出 + Studio One 8.2 (.song) 工程构建 + 试听混音核验工具库。

参照《淋过的大雨》模板（D:\Projects\Studio One Projects\淋过的大雨\淋过的大雨.song）与《雨天》成熟管线设计：
- 支持任意调号、任意 4/4 / 3/4 / 2/4 / 6/8 拍号小节网格、任意匀速或分段速度（如 Live 微漂移或尾奏渐慢）
- 从 BS-Roformer-SW 独立钢琴分轨计算短时 RMS 真实演奏力度曲线
- 基于原曲独立钢琴分轨扒谱 + 声部过滤 + 演奏性左手/右手切分 + 动态规划指法生成 MusicXML / MIDI / piano_score_data.json
- 克隆《淋过的大雨.song》保留全部插件预置（Pianoteq 9 / Pro EQ / Compressor / Room Reverb / Limiter）与混音路由，
  替换原曲 5 条音频分轨（干声/和声/人声/伴奏/独立钢琴）、3 条 MIDI 伴奏谱轨、6 条参考扒谱轨、和弦轨与段落标记
- 调用 MuseScore 4 排版导出 .mscz / .pdf / 钢琴试听音频，并与原唱人声精确对齐混合为试听 MP3 供听觉核查
"""

from __future__ import annotations

import bisect
import itertools
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np
import soundfile as sf

_ENV_TEMPLATE = os.environ.get("STUDIO_ONE_TEMPLATE_SONG", "").strip()
_CLEAN_TEMPLATE = Path(r"D:\Projects\Studio One Projects\淋过的大雨\History\淋过的大雨 20261203-181357 (Autosaved).song")
TEMPLATE_SONG = (
    Path(_ENV_TEMPLATE)
    if _ENV_TEMPLATE
    else (_CLEAN_TEMPLATE if _CLEAN_TEMPLATE.is_file() else Path(r"D:\Projects\Studio One Projects\淋过的大雨\淋过的大雨.song"))
)
STUDIO_ONE_ROOT = Path(r"D:\Projects\Studio One Projects")
MSCORE_EXE = r"C:\Program Files\MuseScore 4\bin\MuseScore4.exe"
DEFAULT_STYLE = Path(r"c:\Projects\VSCodeProjects\Kanade\data\音乐\繁星四月 电视剧原声带\piano_score\piano_score.mss")

# ---------------------------------------------------------------- 和弦解析与拼写
LETTERS = "CDEFGAB"
LETTER_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
FIFTHS_BASE = {"C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5, "F": -1}

QUALITY = {
    "":      [(0, 0), (4, 2), (7, 4)],
    "m":     [(0, 0), (3, 2), (7, 4)],
    "7":     [(0, 0), (4, 2), (7, 4), (10, 6)],
    "maj7":  [(0, 0), (4, 2), (7, 4), (11, 6)],
    "m7":    [(0, 0), (3, 2), (7, 4), (10, 6)],
    "mM7":   [(0, 0), (3, 2), (7, 4), (11, 6)],
    "m7b5":  [(0, 0), (3, 2), (6, 4), (10, 6)],
    "dim":   [(0, 0), (3, 2), (6, 4)],
    "dim7":  [(0, 0), (3, 2), (6, 4), (9, 6)],
    "aug":   [(0, 0), (4, 2), (8, 4)],
    "6":     [(0, 0), (4, 2), (7, 4), (9, 5)],
    "m6":    [(0, 0), (3, 2), (7, 4), (9, 5)],
    "sus2":  [(0, 0), (2, 1), (7, 4)],
    "sus4":  [(0, 0), (5, 3), (7, 4)],
    "7sus4": [(0, 0), (5, 3), (7, 4), (10, 6)],
    "add9":  [(0, 0), (2, 1), (4, 2), (7, 4)],
    "madd9": [(0, 0), (2, 1), (3, 2), (7, 4)],
}

KIND = {
    "":      ("major", ""),
    "m":     ("minor", "m"),
    "7":     ("dominant", "7"),
    "maj7":  ("major-seventh", "maj7"),
    "m7":    ("minor-seventh", "m7"),
    "mM7":   ("major-minor", "mM7"),
    "m7b5":  ("half-diminished", "m7b5"),
    "dim":   ("diminished", "dim"),
    "dim7":  ("diminished-seventh", "dim7"),
    "aug":   ("augmented", "aug"),
    "6":     ("major-sixth", "6"),
    "m6":    ("minor-sixth", "m6"),
    "sus2":  ("suspended-second", "sus2"),
    "sus4":  ("suspended-fourth", "sus4"),
    "7sus4": ("suspended-fourth", "7sus4"),
    "add9":  ("major", "add9"),
    "madd9": ("minor", "madd9"),
}

CHORD_S1_TYPE = {
    "": 0, "7": 0, "maj7": 0, "6": 0, "add9": 0,
    "m": 1, "m7": 1, "mM7": 1, "m6": 1, "madd9": 1,
    "m7b5": 2, "dim": 2, "dim7": 2,
    "aug": 3,
    "sus2": 4,
    "sus4": 5, "7sus4": 5,
}

SPELL_SHARP = {
    0: ("C", 0), 1: ("C", 1), 2: ("D", 0), 3: ("D", 1), 4: ("E", 0), 5: ("F", 0),
    6: ("F", 1), 7: ("G", 0), 8: ("G", 1), 9: ("A", 0), 10: ("B", -1), 11: ("B", 0),
}
SPELL_FLAT = {
    0: ("C", 0), 1: ("D", -1), 2: ("D", 0), 3: ("E", -1), 4: ("E", 0), 5: ("F", 0),
    6: ("G", -1), 7: ("G", 0), 8: ("A", -1), 9: ("A", 0), 10: ("B", -1), 11: ("B", 0),
}

# 调号默认升降表（五度圈 -7..+7）
SHARP_ORDER = ["F", "C", "G", "D", "A", "E", "B"]
FLAT_ORDER = ["B", "E", "A", "D", "G", "C", "F"]


def key_default_alters(fifths: int) -> dict[str, int]:
    d = {l: 0 for l in LETTERS}
    if fifths > 0:
        for l in SHARP_ORDER[:fifths]:
            d[l] = 1
    elif fifths < 0:
        for l in FLAT_ORDER[:-fifths]:
            d[l] = -1
    return d


def key_scale_pcs(fifths: int) -> set[int]:
    alters = key_default_alters(fifths)
    return {(LETTER_PC[l] + alters[l]) % 12 for l in LETTERS}


def parse_name(s: str) -> tuple[str, int]:
    return s[0], s[1:].count("#") - s[1:].count("b")


def fifths_of(note_name: str) -> int:
    letter = note_name[0]
    acc = note_name[1:].count("#") - note_name[1:].count("b")
    return FIFTHS_BASE[letter] + 7 * acc


class Chord:
    def __init__(self, sym: str):
        self.sym = sym
        self.none = sym in ("N", "NC", "")
        if self.none:
            self.root = ("C", 0)
            self.quality = ""
            self.bass = ("C", 0)
            self.spelled = []
            self.pcs = []
            self.bass_pc = 0
            self.root_pc = 0
            self.use_flat = False
            return
        body, _, bass = sym.partition("/")
        n = 2 if len(body) > 1 and body[1] in "b#" else 1
        self.root = parse_name(body[:n])
        self.quality = body[n:]
        self.bass = parse_name(bass) if bass else self.root
        rl, ra = self.root
        self.spelled = []
        for semis, steps in QUALITY[self.quality]:
            letter = LETTERS[(LETTERS.index(rl) + steps) % 7]
            pc = (LETTER_PC[rl] + ra + semis) % 12
            alter = (pc - LETTER_PC[letter] + 6) % 12 - 6
            self.spelled.append((letter, alter, pc))
        self.pcs = [p for _, _, p in self.spelled]
        self.bass_pc = (LETTER_PC[self.bass[0]] + self.bass[1]) % 12
        self.root_pc = self.pcs[0]
        self.use_flat = ra < 0 or (bool(bass) and self.bass[1] < 0)


# ---------------------------------------------------------------- 网格与时间映射
@dataclass
class ScoreGrid:
    title: str
    subtitle: str
    composer: str
    arranger: str
    bpm: float
    key_fifths: int
    chart: list[str]
    bar_beats: list[int]
    bar_times: list[float]  # len == nbars + 1（秒）
    sections: list[tuple[int, str, str | None, int, int]]  # (bar1, name, dyn, vel_lo, vel_hi)
    flat_bars: set[int] = field(default_factory=set)  # 0-indexed bars preferring flat spelling
    tempo_text: str = "轻柔地、抒情地"
    no_pedal_bars: set[int] = field(default_factory=set)  # 0-indexed bars keeping previous pedal
    rit_start_bar: int | None = None  # 1-indexed
    key_changes: dict[int, int] = field(default_factory=dict)  # 1-indexed bar -> new fifths

    def __post_init__(self):
        self.nbars = len(self.chart)
        assert len(self.bar_beats) == self.nbars
        assert len(self.bar_times) == self.nbars + 1
        self.bar_16 = [b * 4 for b in self.bar_beats]
        self.bar_start = []
        acc = 0
        for sz in self.bar_16:
            self.bar_start.append(acc)
            acc += sz
        self.total_16 = acc
        self.beat_sec = 60.0 / self.bpm
        self.default_alters = key_default_alters(self.key_fifths)
        self.scale_pcs = key_scale_pcs(self.key_fifths)
        self.bar_fifths = []
        cur_f = self.key_fifths
        for b in range(self.nbars):
            if (b + 1) in self.key_changes:
                cur_f = self.key_changes[b + 1]
            self.bar_fifths.append(cur_f)
        self._alters_cache = {f: key_default_alters(f) for f in set(self.bar_fifths)}
        self._scale_cache = {f: key_scale_pcs(f) for f in set(self.bar_fifths)}
        self.chords = self._build_chords()
        self.chord_starts = [c[0] for c in self.chords]

    def fifths_at(self, bar_idx: int) -> int:
        return self.bar_fifths[max(0, min(self.nbars - 1, bar_idx))]

    def default_alters_at(self, bar_idx: int) -> dict[str, int]:
        return self._alters_cache[self.fifths_at(bar_idx)]

    def scale_pcs_at(self, bar_idx: int) -> set[int]:
        return self._scale_cache[self.fifths_at(bar_idx)]

    def _build_chords(self):
        out = []
        for i, cell in enumerate(self.chart):
            toks = cell.split()
            step = self.bar_16[i] // len(toks)
            for k, t in enumerate(toks):
                s = self.bar_start[i] + k * step
                if t == ".":
                    out[-1] = (out[-1][0], s + step, out[-1][2])
                else:
                    out.append((s, s + step, Chord(t)))
        return out

    def bar_of(self, pos16: int) -> int:
        return max(0, min(self.nbars - 1, bisect.bisect_right(self.bar_start, pos16) - 1))

    def chord_at(self, pos16: int) -> Chord:
        return self.chords[max(0, bisect.bisect_right(self.chord_starts, pos16) - 1)][2]

    def time_to_16(self, t: float) -> float:
        if t <= self.bar_times[0]:
            first_16 = (self.bar_times[1] - self.bar_times[0]) / self.bar_16[0]
            return (t - self.bar_times[0]) / first_16
        if t >= self.bar_times[-1]:
            last_16 = (self.bar_times[-1] - self.bar_times[-2]) / self.bar_16[-1]
            return self.total_16 + (t - self.bar_times[-1]) / last_16
        i = bisect.bisect_right(self.bar_times, t) - 1
        i = max(0, min(i, self.nbars - 1))
        frac = (t - self.bar_times[i]) / (self.bar_times[i + 1] - self.bar_times[i])
        return self.bar_start[i] + frac * self.bar_16[i]

    def pos16_to_time(self, pos: float) -> float:
        if pos <= 0:
            first_16 = (self.bar_times[1] - self.bar_times[0]) / self.bar_16[0]
            return self.bar_times[0] + pos * first_16
        if pos >= self.total_16:
            last_16 = (self.bar_times[-1] - self.bar_times[-2]) / self.bar_16[-1]
            return self.bar_times[-1] + (pos - self.total_16) * last_16
        i = bisect.bisect_right(self.bar_start, pos) - 1
        i = max(0, min(i, self.nbars - 1))
        frac = (pos - self.bar_start[i]) / self.bar_16[i]
        return self.bar_times[i] + frac * (self.bar_times[i + 1] - self.bar_times[i])

    def spell(self, midi: int, chord: Chord | None, bar_idx: int) -> tuple[str, int, int]:
        pc = midi % 12
        names = {p: (l, a) for l, a, p in chord.spelled} if (chord and not chord.none) else {}
        if chord and not chord.none and pc == chord.bass_pc:
            names[pc] = chord.bass
        use_flat = (self.fifths_at(bar_idx) < 0) or (bar_idx in self.flat_bars) or (chord is not None and chord.use_flat)
        default_tbl = SPELL_FLAT if use_flat else SPELL_SHARP
        letter, alter = names.get(pc, default_tbl[pc])
        if abs(alter) > 1:
            letter, alter = default_tbl[pc]
        octave = (midi - alter - LETTER_PC[letter]) // 12 - 1
        return letter, alter, octave


# ---------------------------------------------------------------- 力度曲线
class LoudnessCurve:
    def __init__(self, wav_path: Path, grid: ScoreGrid):
        y, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
        mono = y.mean(axis=1)
        hop, win = 256, 2048
        pad = np.pad(mono, (0, win))
        sq = pad * pad
        csum = np.concatenate([[0.0], np.cumsum(sq)])
        n_frames = len(mono) // hop
        starts = np.arange(n_frames) * hop
        rms = np.sqrt(np.maximum(0.0, (csum[starts + win] - csum[starts]) / win))
        self.rms = rms
        self.dt = hop / sr
        nz = rms[rms > 1e-4]
        self.p10 = float(np.percentile(nz, 10)) if len(nz) else 1e-4
        self.p95 = float(np.percentile(nz, 95)) if len(nz) else 0.1
        self.grid = grid

    def velocity_at(self, pos16: int) -> int:
        t = self.grid.pos16_to_time(pos16)
        i0 = max(0, int((t - 0.02) / self.dt))
        i1 = min(len(self.rms), max(i0 + 1, int((t + 0.14) / self.dt)))
        val = float(self.rms[i0:i1].max()) if i1 > i0 else self.p10
        norm = np.log1p(val / (self.p10 + 1e-6)) / np.log1p(self.p95 / (self.p10 + 1e-6))
        norm = float(np.clip(norm, 0.0, 1.0))
        bar1 = self.grid.bar_of(pos16) + 1
        lo, hi = 56, 86
        for sb, _, _, slo, shi in self.grid.sections:
            if bar1 >= sb:
                lo, hi = slo, shi
        return max(34, min(116, round(lo + norm * (hi - lo))))


# ---------------------------------------------------------------- 旋律整理
def load_melody(
    full_analysis: dict,
    grid: ScoreGrid,
    missing_lyrics: list[tuple[int, int, int, str]] = (),
    pitch_set: dict[tuple[int, int], int] | None = None,
    drop_notes: set[tuple[int, int]] | None = None,
    lyric_set: dict[tuple[int, int], str] | None = None,
) -> list[dict]:
    pitch_set = pitch_set or {}
    drop_notes = drop_notes or set()
    lyric_set = lyric_set or {}

    raw = []
    for n in full_analysis["melody"]["notes"]:
        x0 = grid.time_to_16(n["start"])
        x1 = grid.time_to_16(n["end"])
        on, off = round(x0), round(x1)
        raw.append({
            "on": on,
            "off": max(off, on + 1),
            "f": float(n["pitch"]),
            "lyric": n.get("lyric", ""),
            "t0": float(n["start"]),
            "t1": float(n["end"]),
            "x": x0,
        })
    for bar1, pos_in_bar, pitch, text in missing_lyrics:
        on = grid.bar_start[bar1 - 1] + pos_in_bar
        raw.append({
            "on": on, "off": on + 1, "f": float(pitch), "lyric": text,
            "t0": grid.pos16_to_time(on), "t1": grid.pos16_to_time(on + 1), "x": float(on),
        })

    raw.sort(key=lambda n: (n["on"], n["t0"]))

    lyric_on = {n["on"] for n in raw if n["lyric"]}
    for a, b in zip(raw, raw[1:]):
        if a["lyric"] and b["lyric"] and a["on"] == b["on"]:
            moves = [(abs(a["x"] - (a["on"] - 1)), a, -1), (abs(b["x"] - (b["on"] + 1)), b, 1)]
            for _, n, step in sorted(moves, key=lambda m: m[0]):
                if n["on"] + step not in lyric_on:
                    n["on"] += step
                    n["off"] = max(n["off"], n["on"] + 1)
                    lyric_on.add(n["on"])
                    break
    raw.sort(key=lambda n: (n["on"], n["t0"]))

    notes = []
    k = 0
    while k < len(raw):
        same = [n for n in raw[k:] if n["on"] == raw[k]["on"]]
        k += len(same)
        prev = notes[-1]["f"] if notes else same[0]["f"]
        notes.append(min(same, key=lambda n: (n["lyric"] == "", abs(n["f"] - prev), -(n["off"] - n["on"]))))

    filtered = []
    for n in notes:
        if not (0 <= n["on"] < grid.total_16):
            continue
        bidx = grid.bar_of(n["on"])
        key_pos = (bidx + 1, n["on"] - grid.bar_start[bidx])
        if key_pos in drop_notes:
            continue
        if key_pos in lyric_set:
            n["lyric"] = lyric_set[key_pos]
        if key_pos in pitch_set:
            n["p"] = pitch_set[key_pos]
        else:
            ch = grid.chord_at(n["on"])
            allowed = grid.scale_pcs_at(bidx) | set(ch.pcs)
            p = round(n["f"])
            if p % 12 not in allowed:
                cands = [q for q in (p - 1, p + 1) if q % 12 in allowed]
                if cands:
                    p = min(cands, key=lambda q: abs(q - n["f"]))
            n["p"] = p
        filtered.append(n)

    for a, b in zip(filtered, filtered[1:]):
        a["off"] = min(a["off"], b["on"])
        a["t1"] = min(a["t1"], b["t0"])

    def fill_gaps(ns):
        for a, b in zip(ns, ns[1:]):
            if 0 < b["on"] - a["off"] <= 1:
                a["off"] = b["on"]

    fill_gaps(filtered)
    merged = []
    for n in filtered:
        prev = merged[-1] if merged else None
        if prev and not n["lyric"] and prev["off"] == n["on"] and (n["off"] - n["on"] == 1 or n["p"] == prev["p"]):
            prev["off"], prev["t1"] = n["off"], n["t1"]
            continue
        merged.append(n)
    fill_gaps(merged)
    return merged


# ---------------------------------------------------------------- 左右手整理与指法
RH_MAX, LH_MAX = 3, 3
RH_PRIORITY = {3: 0, 4: 0, 10: 1, 11: 1, 2: 2, 5: 2, 9: 2, 7: 3, 0: 4}
LH_PRIORITY = {7: 0, 10: 1, 11: 1, 0: 2, 3: 3, 4: 3, 8: 3, 9: 3}


def low_ok(lower: int, upper: int) -> bool:
    if lower <= 48:
        return upper - lower >= 7
    if lower < 53:
        return upper - lower >= 3
    return True


def thin_rh(ps: list[int], chord: Chord, limit: int = RH_MAX) -> list[int]:
    ps = sorted(set(ps))
    keep = [ps[-1]]
    cands = sorted(
        (p for p in ps[:-1] if ps[-1] - p <= 12),
        key=lambda p: (RH_PRIORITY.get((p - chord.root_pc) % 12, 5), -p),
    )
    for p in cands:
        if len(keep) < limit and p % 12 not in {q % 12 for q in keep}:
            keep.append(p)
    return sorted(keep)


def thin_lh(ps: list[int], chord: Chord, limit: int = LH_MAX) -> list[int]:
    ps = sorted(set(ps))
    keep = [ps[0]]
    cands = sorted(
        (p for p in ps[1:] if p - ps[0] <= 12),
        key=lambda p: (LH_PRIORITY.get((p - ps[0]) % 12, 4), p),
    )
    for p in cands:
        if len(keep) >= limit or (p % 12 in {q % 12 for q in keep} and p - ps[0] != 12):
            continue
        trial = sorted(keep + [p])
        if all(low_ok(a, b) for a, b in zip(trial, trial[1:])):
            keep = trial
    return sorted(keep)


def split_hands_generic(
    notes_map: dict[tuple[int, int], int],
    grid: ScoreGrid,
    loud: LoudnessCurve,
    split_midi: int = 60,
    keep_non_chord_in_scale: bool = True,
    custom_bar_hook=None,
):
    """通用左右手整理：从 {(pos16, pitch): dur16} 生成无重叠可弹 (rh, lh)。"""
    by_on: dict[int, list[tuple[int, int]]] = {}
    for (on, p), dur in notes_map.items():
        if 0 <= on < grid.total_16:
            by_on.setdefault(on, []).append((p, dur))

    # 清理极短且既非和弦音也非调内音的孤立毛刺
    for on in list(by_on):
        g = by_on[on]
        ch = grid.chord_at(on)
        bidx = grid.bar_of(on)
        allowed = set(ch.pcs) | (grid.scale_pcs if (keep_non_chord_in_scale and bidx not in grid.flat_bars) else set())
        if len(g) == 1 and g[0][1] <= 1 and (g[0][0] % 12) not in allowed:
            del by_on[on]

    rh: dict[int, tuple[list[int], int, int]] = {}
    lh: dict[int, tuple[list[int], int, int]] = {}

    for on, g in sorted(by_on.items()):
        g.sort()
        ps = [p for p, _ in g]
        dur = max(d for _, d in g)
        vel = loud.velocity_at(on)
        bidx = grid.bar_of(on)
        ch = grid.chord_at(on)
        pos_in_bar = on - grid.bar_start[bidx]

        if custom_bar_hook and custom_bar_hook(on, bidx, pos_in_bar, ps, dur, vel, ch, rh, lh):
            continue

        if len(ps) == 1:
            if ps[0] < split_midi:
                lh[on] = ([ps[0]], dur, max(36, vel - 4))
            else:
                rh[on] = ([ps[0]], dur, vel)
            continue

        low, high = ps[0], ps[-1]
        if low < split_midi:
            left = [p for p in ps if p < split_midi and p - low <= 12]
            right = [p for p in ps if p not in left and p >= split_midi - 3]
            if not right and high - low > 12:
                right = [p for p in ps if high - p <= 12 and p >= split_midi - 3]
                left = [p for p in ps if p not in right]
        else:
            if high - low > 12:
                left = [p for p in ps if p - low <= 7]
                right = [p for p in ps if p not in left]
            else:
                left = []
                right = ps

        if right:
            rh[on] = (thin_rh(right, ch), dur, vel)
        if left:
            lh[on] = (thin_lh(left, ch), dur, max(36, vel - 4))

    def finish(hand: dict[int, tuple[list[int], int, int]], is_lh: bool):
        if is_lh:
            for on in sorted(hand):
                prev = [o for o in hand if on - 4 <= o < on]
                if prev and set(hand[on][0]) < set(hand[max(prev)][0]):
                    del hand[on]
        ons = sorted(hand)
        out = []
        for k, on in enumerate(ons):
            ps, raw_dur, vel = hand[on]
            nxt = ons[k + 1] if k + 1 < len(ons) else grid.total_16
            i = bisect.bisect_right(grid.chord_starts, on)
            change = grid.chord_starts[i] if i < len(grid.chord_starts) else grid.total_16
            bidx = grid.bar_of(on)
            max_span = grid.bar_16[bidx]
            target_end = min(nxt, change, on + max_span)
            # 若原起音明显更短且与下一个音之间有明显休止，也适当留呼吸，否则延至下一起点或和弦变换
            dur = max(1, target_end - on)
            out.append([on, dur, ps, {"vel": vel}])
        return out

    return finish(rh, False), finish(lh, True)


def humanize_hands(
    rh: list,
    lh: list,
    pstem_notes: list[dict],
    grid: ScoreGrid,
    max_shift_ms: float = 85.0,
    chord_spread_ms: float = 22.0,
) -> tuple[list, list]:
    """根据独立钢琴分轨的真实起音时间，为左右手事件附加微时值偏移（仅用于 MIDI/Studio One 演奏，不影响量化总谱）。

    每个事件 info 写入：
    - "beat": 校准后的和弦基准拍位（浮点四分音符拍）
    - "note_beats": {pitch: 精确拍位}（保留自然轻琶/微滚动，限制在基准拍 ±chord_spread_ms 内）
    """
    valid = [
        (float(n["start"]), float(n["end"]), int(n["pitch"]))
        for n in pstem_notes
        if float(n["end"]) - float(n["start"]) >= 0.03
    ]
    valid.sort(key=lambda x: x[0])
    starts = [v[0] for v in valid]
    max_shift_sec = max_shift_ms / 1000.0
    spread_sec = chord_spread_ms / 1000.0
    search_win = max(0.11, max_shift_sec + 0.03)

    def _apply(hand: list) -> list:
        # 第一遍：为每个事件找对应的原始钢琴起音时间
        raw_hits: list[tuple[float, dict[int, float]]] = []
        for on16, dur16, ps, info in hand:
            q_sec = grid.pos16_to_time(on16)
            lo = bisect.bisect_left(starts, q_sec - search_win)
            hi = bisect.bisect_right(starts, q_sec + search_win)
            window = valid[lo:hi]

            matched_per_p: dict[int, float] = {}
            for p in ps:
                # 优先精确同音高，其次八度等价（适配低音抬升八度）
                cands = [st for st, _, mp in window if mp == p]
                if not cands:
                    cands = [st for st, _, mp in window if mp % 12 == p % 12 and abs(mp - p) <= 12]
                if cands:
                    best_t = min(cands, key=lambda st: abs(st - q_sec))
                    if abs(best_t - q_sec) <= max_shift_sec:
                        matched_per_p[p] = best_t

            if matched_per_p:
                t_center = float(np.median(list(matched_per_p.values())))
            elif window:
                # 回退到窗内最近起音簇（用于轻微移位或补齐音）
                nearest = min(window, key=lambda v: abs(v[0] - q_sec))[0]
                t_center = nearest if abs(nearest - q_sec) <= max_shift_sec * 0.75 else q_sec
            else:
                t_center = q_sec

            t_center = max(grid.bar_times[0], min(grid.bar_times[-1] - 0.02, t_center))
            per_p_sec: dict[int, float] = {}
            for p in ps:
                tp = matched_per_p.get(p, t_center)
                tp = max(t_center - spread_sec, min(t_center + spread_sec, tp))
                tp = max(grid.bar_times[0], min(grid.bar_times[-1] - 0.02, tp))
                per_p_sec[p] = tp
            raw_hits.append((t_center, per_p_sec))

        # 第二遍：换算为网格拍位并保证同手事件单调不重叠
        beats_center = [max(0.0, grid.time_to_16(tc) / 4.0) for tc, _ in raw_hits]
        for k in range(1, len(beats_center)):
            if beats_center[k] < beats_center[k - 1] + 0.03:
                beats_center[k] = beats_center[k - 1] + 0.03

        total_beats = grid.total_16 / 4.0
        out = []
        for k, (on16, dur16, ps, info) in enumerate(hand):
            tc, per_p_sec = raw_hits[k]
            bc = min(total_beats - 0.05, beats_center[k])
            nxt_b = beats_center[k + 1] if k + 1 < len(beats_center) else total_beats
            # 保持与原有时值接近，同时不越过下一音符起音
            q_end_b = (on16 + dur16) / 4.0
            end_b = min(nxt_b - 0.015, max(bc + 0.06, q_end_b - 0.015), total_beats)
            n_beats: dict[int, float] = {}
            for p in ps:
                bp = max(0.0, grid.time_to_16(per_p_sec[p]) / 4.0)
                if k > 0:
                    bp = max(beats_center[k - 1] + 0.02, bp)
                bp = min(end_b - 0.04, bp)
                n_beats[p] = round(bp, 5)
            new_info = dict(info)
            new_info["beat"] = round(bc, 5)
            new_info["length_beats"] = round(max(0.05, end_b - bc), 5)
            new_info["note_beats"] = n_beats
            out.append([on16, dur16, ps, new_info])
        return out

    return _apply(rh), _apply(lh)


BLACK = {1, 3, 6, 8, 10}
SPAN = {(1, 2): 5, (1, 3): 7, (1, 4): 9, (1, 5): 12, (2, 3): 3, (2, 4): 5, (2, 5): 8, (3, 4): 3, (3, 5): 5, (4, 5): 3}
OFFSET = {1: 0, 2: 2, 3: 4, 4: 5, 5: 7}


def make_playable(hand: list, right: bool):
    if not right:
        for e in hand:
            ps = sorted(set(e[2]))
            keep = [ps[0]]
            for q in ps[1:]:
                if low_ok(keep[-1], q):
                    keep.append(q)
            e[2] = keep


def _fingerings(ps: list[int], right: bool):
    n = len(ps)
    out = []
    for combo in itertools.combinations(range(1, 6), n):
        fs = list(combo) if right else list(reversed(combo))
        cost = 0.0
        ok = True
        for (pa, fa), (pb, fb) in zip(zip(ps, fs), list(zip(ps, fs))[1:]):
            lo, hi = min(fa, fb), max(fa, fb)
            iv = pb - pa
            if iv > SPAN[(lo, hi)] + 1:
                ok = False
                break
            cost += max(0, iv - SPAN[(lo, hi)]) * 2 + abs(iv - (OFFSET[hi] - OFFSET[lo])) * 0.15
        if ok:
            cost += sum(1.0 for p, f in zip(ps, fs) if f == 1 and p % 12 in BLACK and n > 1)
            out.append((fs, cost))
    return out or [(list(range(1, n + 1)) if right else list(range(n, 0, -1)), 5.0)]


def _thumb_pos(ps: list[int], fs: list[int], right: bool) -> float:
    sign = 1 if right else -1
    return sum(p - sign * OFFSET[f] for p, f in zip(ps, fs)) / len(ps)


def assign_fingering(hand: list, right: bool, grid: ScoreGrid):
    if not hand:
        return
    section_starts = {grid.bar_start[s[0] - 1] for s in grid.sections if 1 <= s[0] <= grid.nbars}
    cands = [_fingerings(sorted(set(e[2])), right) for e in hand]
    best = [{i: (c, None) for i, (_, c) in enumerate(cands[0])}]
    for k in range(1, len(hand)):
        prev, cur = hand[k - 1], hand[k]
        gap = cur[0] - (prev[0] + prev[1])
        free = gap >= 4 or cur[0] in section_starts
        pp, cp = sorted(set(prev[2])), sorted(set(cur[2]))
        row = {}
        for j, (fs, ic) in enumerate(cands[k]):
            tj = _thumb_pos(cp, fs, right)
            opts = []
            for i, (cost, _) in best[-1].items():
                pf = cands[k - 1][i][0]
                move = abs(tj - _thumb_pos(pp, pf, right))
                c = cost + ic + (0.1 if free else 0.6) * max(0, move - 2)
                if len(pp) == 1 and len(cp) == 1 and pf[0] == fs[0] and pp[0] != cp[0] and not free:
                    c += 3
                if len(cp) == 1 and fs[0] == 1 and cp[0] % 12 in BLACK:
                    c += 1.5
                if len(cp) == 1 and fs[0] in (4, 5) and len(pp) == 1 and pf[0] == 1 and abs(cp[0] - pp[0]) <= 2:
                    c += 2
                opts.append((c, i))
            row[j] = min(opts)
        best.append(row)
    j = min(best[-1], key=lambda x: best[-1][x][0])
    choice = [0] * len(hand)
    for k in range(len(hand) - 1, -1, -1):
        choice[k] = j
        j = best[k][j][1]
    prev_pos = None
    for k, e in enumerate(hand):
        ps = sorted(set(e[2]))
        fs = cands[k][choice[k]][0]
        pos = _thumb_pos(ps, fs, right)
        start = k == 0 or e[0] - (hand[k - 1][0] + hand[k - 1][1]) >= 4 or e[0] in section_starts
        same = k > 0 and sorted(set(hand[k - 1][2])) == ps
        if len(ps) == 2:
            show = False
        elif len(ps) >= 3:
            default = min(cands[k], key=lambda x: x[1])[0]
            show = fs != default and not same
        else:
            pf = cands[k - 1][choice[k - 1]][0] if k else None
            cross = (
                k
                and len(ps) == 1
                and len(hand[k - 1][2]) == 1
                and ((fs[0] == 1 and pf[0] > 1) or (fs[0] > 1 and pf[0] == 1))
                and (ps[0] - hand[k - 1][2][0]) * (fs[0] - pf[0]) * (1 if right else -1) < 0
            )
            show = not same and (start or cross or prev_pos is None or abs(pos - prev_pos) > 2)
        if show:
            e[3]["fingers"] = dict(zip(ps, fs))
        prev_pos = pos


# ---------------------------------------------------------------- MusicXML 导出
TYPES = {
    1: ("16th", 0), 2: ("eighth", 0), 3: ("eighth", 1), 4: ("quarter", 0),
    6: ("quarter", 1), 8: ("half", 0), 12: ("half", 1), 16: ("whole", 0),
}


def split_dur(p: int, e: int, bar_len: int) -> list[tuple[int, int]]:
    out = []
    while p < e:
        for d in (16, 12, 8, 6, 4, 3, 2, 1):
            if p + d > e:
                continue
            if bar_len == 8:
                ok = {16: False, 12: False, 8: p == 0, 6: p == 0, 4: p in (0, 4), 3: p % 4 in (0, 1),
                      2: p % 2 == 0 or p % 4 == 1, 1: True}[d]
            elif bar_len == 12:
                ok = {16: False, 12: p == 0, 8: p in (0, 4), 6: p in (0, 6), 4: p % 4 == 0,
                      3: p % 4 in (0, 1), 2: p % 2 == 0 or p % 4 == 1, 1: True}[d]
            else:
                ok = {16: p == 0, 12: p in (0, 4), 8: p in (0, 4, 8), 6: p in (0, 2, 8, 10),
                      4: p % 2 == 0 and p // 8 == (p + 3) // 8, 3: p % 4 in (0, 1),
                      2: p % 2 == 0 or p % 4 == 1, 1: True}[d]
            if ok:
                out.append((p, d))
                p += d
                break
    return out


class Staff:
    def __init__(self, events, staff_no: int, grid: ScoreGrid):
        self.events = sorted(events, key=lambda x: x[0])
        self.staff_no = staff_no
        self.grid = grid

    def measure_items(self, bar: int):
        m0 = self.grid.bar_start[bar]
        blen = self.grid.bar_16[bar]
        m1 = m0 + blen
        items, cur = [], m0
        for s, d, ps, info in self.events:
            e = s + d
            if e <= m0 or s >= m1:
                continue
            a, b = max(s, m0), min(e, m1)
            if a > cur:
                items += [(p + m0, q, None, {}, False, False) for p, q in split_dur(cur - m0, a - m0, blen)]
            pieces = split_dur(a - m0, b - m0, blen)
            for k, (p, q) in enumerate(pieces):
                first = k == 0 and a == s
                tie_stop = not first
                tie_start = not (k == len(pieces) - 1 and b == e)
                items.append((p + m0, q, ps, info if first else {}, tie_start, tie_stop))
            cur = b
        if cur < m1:
            items += [(p + m0, q, None, {}, False, False) for p, q in split_dur(cur - m0, m1 - m0, blen)]
        return items


def beams_for(items, m0: int):
    res = [dict() for _ in items]
    groups, cur, cur_beat = [], [], None
    for i, (p, q, ps, *_rest) in enumerate(items):
        rel = p - m0
        beat = rel // 4
        beamable = ps is not None and q < 4
        if not beamable or beat != cur_beat or rel // 4 != (rel + q - 1) // 4:
            if len(cur) > 1:
                groups.append(cur)
            cur = []
        cur_beat = beat
        if beamable and rel // 4 == (rel + q - 1) // 4:
            cur.append(i)
    if len(cur) > 1:
        groups.append(cur)

    def all_eighths(g):
        return (
            all(items[i][1] == 2 for i in g)
            and len(g) == 2
            and items[g[1]][0] == items[g[0]][0] + 2
            and (items[g[0]][0] - m0) % 4 == 0
        )

    merged = []
    for g in groups:
        prev = merged[-1] if merged else None
        if (
            prev and len(prev) == 2 and all_eighths(prev) and all_eighths(g)
            and items[g[0]][0] == items[prev[0]][0] + 4 and ((items[prev[0]][0] - m0) % 8 == 0)
        ):
            merged[-1] = prev + g
        else:
            merged.append(g)
    for g in merged:
        for k, i in enumerate(g):
            res[i][1] = "begin" if k == 0 else "end" if k == len(g) - 1 else "continue"
            if items[i][1] == 1:
                left = k > 0 and items[g[k - 1]][1] == 1
                right = k < len(g) - 1 and items[g[k + 1]][1] == 1
                res[i][2] = (
                    "continue" if left and right
                    else "end" if left
                    else "begin" if right
                    else "backward hook" if k > 0
                    else "forward hook"
                )
    return res


def _note_xml(items, bar_idx: int, staff_no: int, voice_no: int, accid_state: dict, grid: ScoreGrid, beams=None):
    xs = []
    blen = grid.bar_16[bar_idx]
    m0 = grid.bar_start[bar_idx]
    beams = beams if beams is not None else beams_for(items, m0)
    for i, (p, q, ps, info, tie_start, tie_stop) in enumerate(items):
        typ, dot = TYPES[q]
        if ps is None:
            rest = '<rest measure="yes"/>' if q == blen else "<rest/>"
            xs.append(
                f"<note>{rest}<duration>{q}</duration><voice>{voice_no}</voice>"
                + ("" if q == blen else f"<type>{typ}</type>" + "<dot/>" * dot)
                + f"<staff>{staff_no}</staff>"
                + ('<notations><fermata type="upright"/></notations>' if info.get("fermata") else "")
                + "</note>"
            )
            continue
        chord = grid.chord_at(p)
        for k, midi in enumerate(sorted(ps)):
            letter, alter, octave = grid.spell(midi, chord, bar_idx)
            acc = ""
            key = (letter, octave)
            default_alter = grid.default_alters_at(bar_idx)[letter]
            current = accid_state.get(key, default_alter)
            if current != alter:
                if not tie_stop:
                    acc = "<accidental>" + {-2: "flat-flat", -1: "flat", 0: "natural", 1: "sharp", 2: "double-sharp"}[alter] + "</accidental>"
                accid_state[key] = alter
            ties = ('<tie type="stop"/>' if tie_stop else "") + ('<tie type="start"/>' if tie_start else "")
            nots = ('<tied type="stop"/>' if tie_stop else "") + ('<tied type="start"/>' if tie_start else "")
            if info.get("fingers", {}).get(midi):
                place = "above" if staff_no == 1 else "below"
                nots += f'<technical><fingering placement="{place}">{info["fingers"][midi]}</fingering></technical>'
            if k == 0:
                for sl in info.get("slur", []):
                    nots += f'<slur type="{sl}" number="1"/>'
                if info.get("fermata"):
                    nots += '<fermata type="upright"/>'
                if info.get("accent"):
                    nots += '<articulations><accent placement="above"/></articulations>'
            beam = "".join(f'<beam number="{n}">{v}</beam>' for n, v in sorted(beams[i].items())) if k == 0 else ""
            lyric = ""
            if k == 0 and info.get("lyric"):
                lyric = f'<lyric number="1"><syllabic>single</syllabic><text>{escape(info["lyric"])}</text></lyric>'
            xs.append(
                "<note>"
                + ("<chord/>" if k else "")
                + f"<pitch><step>{letter}</step>"
                + (f"<alter>{alter}</alter>" if alter else "")
                + f"<octave>{octave}</octave></pitch><duration>{q}</duration>{ties}"
                + f"<voice>{voice_no}</voice><type>{typ}</type>"
                + "<dot/>" * dot
                + acc
                + f"<staff>{staff_no}</staff>{beam}"
                + (f"<notations>{nots}</notations>" if nots else "")
                + lyric
                + "</note>"
            )
    return "".join(xs)


def _harmony_xml(chord: Chord, offset: int) -> str:
    if chord.none:
        return ""
    kind, text = KIND[chord.quality]
    rl, ra = chord.root
    x = (
        f"<harmony><root><root-step>{rl}</root-step>"
        + (f"<root-alter>{ra}</root-alter>" if ra else "")
        + f'</root><kind text="{text}">{kind}</kind>'
    )
    if chord.bass != chord.root:
        bl, ba = chord.bass
        x += f"<bass><bass-step>{bl}</bass-step>" + (f"<bass-alter>{ba}</bass-alter>" if ba else "") + "</bass>"
    if offset:
        x += f"<offset>{offset}</offset>"
    return x + "</harmony>"


def _pedal_xml(kind: str, offset: int, first: bool = False) -> str:
    sign = ' sign="yes"' if first else ' sign="no"'
    off = f"<offset>{offset}</offset>" if offset else ""
    return (
        f'<direction placement="below"><direction-type><pedal type="{kind}" line="yes"{sign}/></direction-type>'
        f"{off}<staff>2</staff></direction>"
    )


def _direction(inner: str, placement: str = "above", staff: int | None = None, sound: str = "") -> str:
    st = f"<staff>{staff}</staff>" if staff else ""
    return f'<direction placement="{placement}"><direction-type>{inner}</direction-type>{st}{sound}</direction>'


def write_musicxml(melody, rh, lh, grid: ScoreGrid, path: Path):
    mel_ev = [[n["on"], n["off"] - n["on"], [n["p"]], {"lyric": n["lyric"]}] for n in melody]
    for i, ev in enumerate(mel_ev):
        if ev[3]["lyric"]:
            j = i + 1
            while j < len(mel_ev) and not mel_ev[j][3]["lyric"] and mel_ev[j][0] == mel_ev[j - 1][0] + mel_ev[j - 1][1]:
                j += 1
            if j - 1 > i:
                ev[3].setdefault("slur", []).append("start")
                mel_ev[j - 1][3].setdefault("slur", []).append("stop")
    if rh:
        rh[-1][3]["fermata"] = True
    if lh:
        lh[-1][3]["fermata"] = True

    mel = Staff([tuple(e) for e in mel_ev], 1, grid)
    rhs, lhs = Staff([tuple(e) for e in rh], 1, grid), Staff([tuple(e) for e in lh], 2, grid)

    bounds = [s[0] for s in grid.sections] + [grid.nbars + 1]
    breaks = set()
    for (a, name, *_), b in zip(grid.sections, bounds[1:]):
        per = 4 if name in ("前奏", "间奏", "尾奏", "尾声") else 3
        k = a
        while k < b:
            breaks.add(k)
            k += per + 1 if b - k == per + 1 else per
    sec_starts = {s[0] for s in grid.sections}

    head = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" "http://www.musicxml.org/dtds/partwise.dtd">
<score-partwise version="4.0">
<work><work-title>{escape(grid.title)}</work-title></work>
<identification>
<creator type="composer">{escape(grid.composer)}</creator>
<creator type="arranger">{escape(grid.arranger)}</creator>
<encoding><software>piano_pipeline_lib.py</software></encoding>
</identification>
<defaults><scaling><millimeters>7</millimeters><tenths>40</tenths></scaling>
<lyric-font font-family="Microsoft YaHei" font-size="10"/></defaults>
<credit page="1"><credit-type>title</credit-type><credit-words justify="center" valign="top" font-size="22" default-x="600" default-y="1650">{escape(grid.title)}</credit-words></credit>
<credit page="1"><credit-type>subtitle</credit-type><credit-words justify="center" valign="top" font-size="12" default-x="600" default-y="1555">{escape(grid.subtitle)}</credit-words></credit>
<credit page="1"><credit-type>composer</credit-type><credit-words justify="right" valign="top" font-size="10" default-x="1150" default-y="1530">{escape(grid.composer)}</credit-words></credit>
<part-list>
<score-part id="P1"><part-name>旋律</part-name><score-instrument id="P1-I1"><instrument-name>Voice</instrument-name></score-instrument>
<midi-instrument id="P1-I1"><midi-channel>1</midi-channel><midi-program>54</midi-program></midi-instrument></score-part>
<score-part id="P2"><part-name>钢琴</part-name><score-instrument id="P2-I1"><instrument-name>Piano</instrument-name></score-instrument>
<midi-instrument id="P2-I1"><midi-channel>2</midi-channel><midi-program>1</midi-program></midi-instrument></score-part>
</part-list>
"""
    parts = []
    # P1: Melody
    xs = ['<part id="P1">']
    for bar in range(grid.nbars):
        m0, m1 = grid.bar_start[bar], grid.bar_start[bar] + grid.bar_16[bar]
        m = [f'<measure number="{bar + 1}">']
        if bar and bar + 1 in breaks:
            m.append('<print new-system="yes"/>')
        if bar == 0:
            m.append(
                f'<attributes><divisions>4</divisions><key><fifths>{grid.key_fifths}</fifths><mode>major</mode></key>'
                f'<time><beats>{grid.bar_beats[0]}</beats><beat-type>4</beat-type></time>'
                '<clef><sign>G</sign><line>2</line><clef-octave-change>-1</clef-octave-change></clef></attributes>'
            )
            m.append(
                _direction(
                    f'<metronome parentheses="no"><beat-unit>quarter</beat-unit><per-minute>{round(grid.bpm)}</per-minute></metronome>'
                    f'</direction-type><direction-type><words font-weight="bold">  {escape(grid.tempo_text)}</words>',
                    sound=f'<sound tempo="{grid.bpm:.2f}"/>',
                )
            )
        elif grid.bar_beats[bar] != grid.bar_beats[bar - 1] or grid.fifths_at(bar) != grid.fifths_at(bar - 1):
            attr = []
            if grid.fifths_at(bar) != grid.fifths_at(bar - 1):
                attr.append(f'<key><fifths>{grid.fifths_at(bar)}</fifths><mode>major</mode></key>')
            if grid.bar_beats[bar] != grid.bar_beats[bar - 1]:
                attr.append(f'<time><beats>{grid.bar_beats[bar]}</beats><beat-type>4</beat-type></time>')
            m.append(f'<attributes>{"".join(attr)}</attributes>')

        sec = [s for s in grid.sections if s[0] == bar + 1]
        if sec and sec[0][1]:
            m.append(_direction(f'<rehearsal font-weight="bold" enclosure="none">{escape(sec[0][1])}</rehearsal>'))
        items = mel.measure_items(bar)
        harm = {s: c for s, e, c in grid.chords if m0 <= s < m1 and not c.none}
        state = {}
        pending = sorted(harm)
        mbeams = beams_for(items, m0)
        for i, it in enumerate(items):
            while pending and pending[0] < it[0] + it[1]:
                h = pending.pop(0)
                m.append(_harmony_xml(harm[h], h - it[0]))
            m.append(_note_xml([it], bar, 1, 1, state, grid, [mbeams[i]]))
        if bar + 1 == grid.nbars:
            m.append('<barline location="right"><bar-style>light-heavy</bar-style></barline>')
        elif bar + 2 in sec_starts:
            m.append('<barline location="right"><bar-style>light-light</bar-style></barline>')
        m.append("</measure>")
        xs.append("".join(m))
    xs.append("</part>")
    parts.append("\n".join(xs))

    # P2: Piano
    xs = ['<part id="P2">']
    for bar in range(grid.nbars):
        m0, m1 = grid.bar_start[bar], grid.bar_start[bar] + grid.bar_16[bar]
        blen = grid.bar_16[bar]
        m = [f'<measure number="{bar + 1}">']
        if bar and bar + 1 in breaks:
            m.append('<print new-system="yes"/>')
        if bar == 0:
            m.append(
                f'<attributes><divisions>4</divisions><key><fifths>{grid.key_fifths}</fifths><mode>major</mode></key>'
                f'<time><beats>{grid.bar_beats[0]}</beats><beat-type>4</beat-type></time><staves>2</staves>'
                '<clef number="1"><sign>G</sign><line>2</line></clef>'
                '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
            )
        elif grid.bar_beats[bar] != grid.bar_beats[bar - 1] or grid.fifths_at(bar) != grid.fifths_at(bar - 1):
            attr = []
            if grid.fifths_at(bar) != grid.fifths_at(bar - 1):
                attr.append(f'<key><fifths>{grid.fifths_at(bar)}</fifths><mode>major</mode></key>')
            if grid.bar_beats[bar] != grid.bar_beats[bar - 1]:
                attr.append(f'<time><beats>{grid.bar_beats[bar]}</beats><beat-type>4</beat-type></time>')
            m.append(f'<attributes>{"".join(attr)}</attributes>')

        sec = [s for s in grid.sections if s[0] == bar + 1]
        if sec and sec[0][2]:
            m.append(_direction(f"<dynamics><{sec[0][2]}/></dynamics>", "below", 1))
        if grid.rit_start_bar and bar + 1 == grid.rit_start_bar:
            m.append(_direction('<words font-style="italic">rit.</words>', "above", 1))
        m.append(_note_xml(rhs.measure_items(bar), bar, 1, 1, {}, grid))
        m.append(f"<backup><duration>{blen}</duration></backup>")

        litems = list(lhs.measure_items(bar))
        lbeams = beams_for(litems, m0)
        state = {}
        pedals = [c0 for c0, _, c in grid.chords if m0 <= c0 < m1 and not c.none and bar not in grid.no_pedal_bars]
        for i, it in enumerate(litems):
            while pedals and pedals[0] < it[0] + it[1]:
                c0 = pedals.pop(0)
                if c0:
                    m.append(_pedal_xml("stop", c0 - it[0]))
                m.append(_pedal_xml("start", c0 - it[0], first=c0 == 0))
            m.append(_note_xml([it], bar, 2, 5, state, grid, [lbeams[i]]))
        if bar + 1 == grid.nbars:
            m.append(_pedal_xml("stop", 0))
            m.append('<barline location="right"><bar-style>light-heavy</bar-style></barline>')
        elif bar + 2 in sec_starts:
            m.append('<barline location="right"><bar-style>light-light</bar-style></barline>')
        m.append("</measure>")
        xs.append("".join(m))
    xs.append("</part>")
    parts.append("\n".join(xs))
    path.write_text(head + "\n".join(parts) + "\n</score-partwise>\n", encoding="utf-8")


# ---------------------------------------------------------------- MIDI 导出
PEDAL_LIFT, PEDAL_DOWN = 10, 70


def write_midi(melody, rh, lh, grid: ScoreGrid, path: Path, per_bar_tempo: bool = False):
    def vlq(n: int) -> bytes:
        b = [n & 0x7F]
        while n > 127:
            n >>= 7
            b.insert(0, (n & 0x7F) | 0x80)
        return bytes(b)

    def meta(kind: int, data: bytes) -> bytes:
        return b"\xff" + bytes([kind]) + vlq(len(data)) + data

    def chunk(msgs):
        order = {0xFF: 0, 0xB0: 1, 0xC0: 1, 0x80: 2, 0x90: 3}
        msgs.sort(key=lambda m: (m[0], order.get(m[1][0] & 0xF0 if m[1][0] != 0xFF else 0xFF, 4)))
        data, t = b"", 0
        for at, m in msgs:
            data += vlq(at - t) + m
            t = at
        data += b"\x00\xff\x2f\x00"
        return b"MTrk" + struct.pack(">I", len(data)) + data

    def notes_quantized(evs, ch: int):
        out = []
        for s, d, ps, vel in evs:
            for p in ps:
                out.append((s * 120, bytes([0x90 | ch, p, vel])))
                out.append(((s + d) * 120 - 10, bytes([0x80 | ch, p, 0])))
        return out

    def notes_piano(evs, ch: int):
        out = []
        for s, d, ps, info in evs:
            vel = info["vel"]
            n_beats = info.get("note_beats")
            if n_beats is not None and "beat" in info:
                end_tick_ev = max(1, round((info["beat"] + info.get("length_beats", d / 4.0)) * 480))
                for p in ps:
                    p_b = n_beats.get(p, n_beats.get(str(p), info["beat"]))
                    on_tk = max(0, round(p_b * 480))
                    off_tk = max(on_tk + 20, min(end_tick, end_tick_ev))
                    out.append((on_tk, bytes([0x90 | ch, p, vel])))
                    out.append((off_tk, bytes([0x80 | ch, p, 0])))
            else:
                for p in ps:
                    out.append((s * 120, bytes([0x90 | ch, p, vel])))
                    out.append(((s + d) * 120 - 10, bytes([0x80 | ch, p, 0])))
        return out

    end_tick = grid.total_16 * 120
    t0 = [
        (0, meta(0x51, round(60_000_000 / grid.bpm).to_bytes(3, "big"))),
        (0, meta(0x58, bytes([grid.bar_beats[0], 2, 24, 8]))),
        (0, meta(0x59, bytes([grid.key_fifths & 0xFF, 0]))),
    ]
    for bar_idx in range(1, grid.nbars):
        if grid.bar_beats[bar_idx] != grid.bar_beats[bar_idx - 1]:
            t0.append((grid.bar_start[bar_idx] * 120, meta(0x58, bytes([grid.bar_beats[bar_idx], 2, 24, 8]))))
    if per_bar_tempo:
        for bar_idx in range(grid.nbars):
            bar_sec = grid.bar_times[bar_idx + 1] - grid.bar_times[bar_idx]
            bar_bpm = 60.0 * grid.bar_beats[bar_idx] / bar_sec
            if bar_idx == 0:
                t0[0] = (0, meta(0x51, round(60_000_000 / bar_bpm).to_bytes(3, "big")))
            else:
                t0.append((grid.bar_start[bar_idx] * 120, meta(0x51, round(60_000_000 / bar_bpm).to_bytes(3, "big"))))
    elif grid.rit_start_bar:
        for bar_idx in range(grid.rit_start_bar - 1, grid.nbars):
            bar_sec = grid.bar_times[bar_idx + 1] - grid.bar_times[bar_idx]
            bar_bpm = 60.0 * grid.bar_beats[bar_idx] / bar_sec
            t0.append((grid.bar_start[bar_idx] * 120, meta(0x51, round(60_000_000 / bar_bpm).to_bytes(3, "big"))))

    mel = [(0, meta(0x03, b"Melody")), (0, bytes([0xC0, 73]))]
    mel += notes_quantized([(n["on"], n["off"] - n["on"], [n["p"]], 96) for n in melody], 0)
    mel += [(n["on"] * 120, meta(0x05, n["lyric"].encode("utf-8"))) for n in melody if n["lyric"]]

    # 踏板跟随微时值化后的实际低音起音落点，避免提前击键被延后抬踏板截断
    strike_by_on16: dict[int, float] = {}
    for ev in lh + rh:
        on16, _, _, info = ev
        if "beat" in info:
            b_val = float(info["beat"])
            if on16 not in strike_by_on16 or b_val < strike_by_on16[on16]:
                strike_by_on16[on16] = b_val

    pedal = []
    pedal_beats = []
    for c0, _, c in grid.chords:
        if c.none or grid.bar_of(c0) in grid.no_pedal_bars:
            continue
        b = strike_by_on16.get(c0, c0 / 4.0)
        t = max(0, round(b * 480))
        if c0 > 0:
            lift_t = max(0, t + PEDAL_LIFT)
            pedal.append((lift_t, 0))
            pedal_beats.append({"beat": round(lift_t / 480.0, 6), "value": 0.0})
        down_t = min(end_tick - 1, t + PEDAL_DOWN)
        pedal.append((down_t, 127))
        pedal_beats.append({"beat": round(down_t / 480.0, 6), "value": 1.0})
    pedal.append((end_tick, 0))
    pedal_beats.append({"beat": grid.total_16 / 4.0, "value": 0.0})

    def piano(evs, name: str, ch: int):
        msgs = [(0, meta(0x03, name.encode())), (0, bytes([0xC0 | ch, 0]))]
        msgs += notes_piano(evs, ch)
        msgs += [(t, bytes([0xB0 | ch, 64, v])) for t, v in pedal]
        return msgs

    tracks = [chunk(t0), chunk(mel), chunk(piano(rh, "Piano RH", 1)), chunk(piano(lh, "Piano LH", 2))]
    path.write_bytes(b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), 480) + b"".join(tracks))
    return pedal_beats


# ---------------------------------------------------------------- Studio One 工程生成
def _ubj_key(k: str) -> bytes:
    b = k.encode("utf-8")
    if len(b) < 128:
        return b"i" + struct.pack(">b", len(b)) + b
    if len(b) < 256:
        return b"U" + bytes([len(b)]) + b
    return b"I" + struct.pack(">h", len(b)) + b


def _ubj_encode(v) -> bytes:
    if v is None:
        return b"Z"
    if isinstance(v, bool):
        return b"T" if v else b"F"
    if isinstance(v, int):
        if -128 <= v <= 127:
            return b"i" + struct.pack(">b", v)
        if 0 <= v <= 255:
            return b"U" + bytes([v])
        if -32768 <= v <= 32767:
            return b"I" + struct.pack(">h", v)
        if -2147483648 <= v <= 2147483647:
            return b"l" + struct.pack(">i", v)
        return b"L" + struct.pack(">q", v)
    if isinstance(v, float):
        return b"D" + struct.pack(">d", v)
    if isinstance(v, str):
        b = v.encode("utf-8")
        if len(b) < 128:
            return b"Si" + struct.pack(">b", len(b)) + b
        if len(b) < 256:
            return b"SU" + bytes([len(b)]) + b
        if len(b) < 32768:
            return b"SI" + struct.pack(">h", len(b)) + b
        return b"Sl" + struct.pack(">i", len(b)) + b
    if isinstance(v, list):
        return b"[" + b"".join(_ubj_encode(x) for x in v) + b"]"
    if isinstance(v, dict):
        parts = [b"{"]
        for k, val in v.items():
            parts.append(_ubj_key(k))
            parts.append(_ubj_encode(val))
        parts.append(b"}")
        return b"".join(parts)
    raise TypeError(type(v))


def make_musicx(
    notes: list[tuple[float, float, int, float]],
    program: int | None = 0,
    pedal: list[dict] | None = None,
    lyrics: list[tuple[float, str]] | None = None,
) -> bytes:
    notes = sorted(notes, key=lambda x: (x[0], x[2]))
    events = []
    for idx, (st, ln, p, vel) in enumerate(notes, 1):
        ev = {}
        if st > 1e-6:
            ev["start"] = float(st)
        ev["pitch"] = int(p)
        ev["noteId"] = int(idx)
        ev["length"] = float(max(0.05, ln))
        ev["velocity"] = float(max(0.01, min(1.0, vel)))
        events.append(ev)

    obj: dict = {"timeFormat": 2, "events": events}
    if lyrics:
        lyr_evs = []
        for idx, (st, text) in enumerate(lyrics, 1):
            item = {"iid": int(idx), "text": text}
            if st > 1e-6:
                item["start"] = float(st)
            lyr_evs.append(item)
        obj["lyrics"] = {"events": lyr_evs}

    envelopes = []
    if program is not None:
        envelopes.append({
            "identity": "Control/130",
            "title": "Program Change",
            "stepcount": 128,
            "events": [{"value": float(program / 127.0)}],
        })
    if pedal:
        ped_evs = []
        prev_val = 0.0
        for p in pedal:
            t = float(p["beat"])
            val = float(p["value"])
            if t > 0.001:
                ped_evs.append({"start": t - 0.0005, "value": prev_val})
            ev = {"value": val}
            if t > 1e-6:
                ev["start"] = t
            ped_evs.append(ev)
            prev_val = val
        envelopes.append({
            "identity": "Control/64",
            "title": "Sustain Pedal",
            "stepcount": 128,
            "autoreset": 1,
            "events": ped_evs,
        })
    if envelopes:
        obj["envelopes"] = envelopes
    return _ubj_encode(obj)


def _chord_to_s1_xml(start_beat: float, length_beats: float, sym: str) -> str:
    c = Chord(sym)
    if c.none:
        return ""
    semis = [s for s, _ in QUALITY[c.quality]]
    iv = ["FF" if s in semis else "0" for s in range(12)]
    root_f = fifths_of(c.root[0] + ("#" * c.root[1] if c.root[1] > 0 else "b" * (-c.root[1])))
    bass_attr = ""
    if c.bass != c.root:
        bstr = c.bass[0] + ("#" * c.bass[1] if c.bass[1] > 0 else "b" * (-c.bass[1]))
        bass_attr = f' bass="{fifths_of(bstr)}"'
    ctype = CHORD_S1_TYPE[c.quality]
    return (
        f'\t\t\t\t<ChordEvent start="{start_beat:g}" timeFormat="2" length="{length_beats:g}">\r\n'
        f'\t\t\t\t\t<Attributes x:id="chord" root="{root_f}"{bass_attr} intervals="{" ".join(iv)}" type="{ctype}"/>\r\n'
        f'\t\t\t\t</ChordEvent>'
    )


def _chord_block_notes(sym: str) -> list[int]:
    c = Chord(sym)
    if c.none:
        return []
    bass_midi = 36 + (c.bass_pc % 12)
    upper = [60 + ((c.root_pc + s) % 12) for s, _ in QUALITY[c.quality]]
    return [bass_midi] + sorted(upper)


def _wav_info(path: Path) -> tuple[int, int, int, float, float]:
    info = sf.info(str(path))
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    peak = float(np.max(np.abs(data)))
    dur = len(data) / sr
    return int(info.frames), int(info.samplerate), int(info.channels), peak, dur


def build_studio_one_project(
    proj_name: str,
    score_data: dict,
    full_analysis: dict,
    pstem_transcription: dict,
    stem_dir: Path,
    stem_prefix: str,
    song_root_dir: Path,
    song_title: str,
    preview_mp3: Path | None = None,
) -> Path:
    """以《淋过的大雨.song》为模板，在 D:\\Projects\\Studio One Projects\\<proj_name> 生成原生 .song 工程。"""
    out_proj = STUDIO_ONE_ROOT / proj_name
    out_song = out_proj / f"{proj_name}.song"
    out_media = out_proj / "Media"
    out_mixdown = out_proj / "Mixdown"
    out_proj.mkdir(parents=True, exist_ok=True)
    out_media.mkdir(parents=True, exist_ok=True)
    out_mixdown.mkdir(parents=True, exist_ok=True)

    bpm = float(score_data["bpm"])
    beat_sec = 60.0 / bpm
    lead_beats = 4.0  # 第 1 小节留空作为预备拍
    bar1_sec = float(score_data["bar1_sec"])
    # 使原曲第 1 小节起点（bar1_sec）精确落在工程第 2 小节第 1 拍（beat = lead_beats = 4.0）
    # 如果 bar1_sec > lead_beats * beat_sec，则多留一整个 4 拍小节作为预备拍
    while lead_beats * beat_sec < bar1_sec:
        lead_beats += 4.0
    score_start_beat = lead_beats
    audio_start_sec = lead_beats * beat_sec - bar1_sec

    audio_map = {
        "dry":     (stem_dir / f"{stem_prefix}_vocals_karaoke_noreverb_dry.wav", f"{stem_prefix}_vocals_karaoke_noreverb_dry.wav"),
        "other_v": (stem_dir / f"{stem_prefix}_vocals_other.wav", f"{stem_prefix}_vocals_other.wav"),
        "vocal":   (song_root_dir / f"{song_title}_人声.wav", f"{song_title}_人声.wav"),
        "accomp":  (song_root_dir / f"{song_title}_伴奏.wav", f"{song_title}_伴奏.wav"),
        "piano":   (song_root_dir / f"{song_title}_钢琴.wav", f"{song_title}_钢琴.wav"),
    }
    audio_meta = {}
    for key, (src, dst_name) in audio_map.items():
        dst = out_media / dst_name
        if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
            shutil.copyfile(src, dst)
        frames, sr, ch, peak, dur = _wav_info(dst)
        audio_meta[key] = {
            "name": dst.stem,
            "filename": dst_name,
            "url": f"file:///D:/Projects/Studio One Projects/{proj_name}/Media/{dst_name}",
            "frames": frames,
            "sr": sr,
            "ch": ch,
            "peak": peak,
            "dur": dur,
        }

    if preview_mp3 and preview_mp3.is_file():
        shutil.copyfile(preview_mp3, out_mixdown / f"{proj_name}_钢琴伴奏试听.mp3")

    score_len_beats = float(score_data["total_beats"])

    def _hand_to_musicx_notes(evs):
        out = []
        for on, dur, ps, info in evs:
            vel = info["vel"] / 127.0
            n_beats = info.get("note_beats")
            if n_beats is not None and "beat" in info:
                end_b = float(info["beat"]) + float(info.get("length_beats", dur / 4.0))
                for p in ps:
                    st = float(n_beats.get(p, n_beats.get(str(p), info["beat"])))
                    ln = max(0.05, end_b - st)
                    out.append((st, ln, p, vel))
            else:
                st = on / 4.0
                ln = max(0.05, dur / 4.0 - 0.02)
                for p in ps:
                    out.append((st, ln, p, vel))
        return out

    rh_notes = _hand_to_musicx_notes(score_data["rh"])
    lh_notes = _hand_to_musicx_notes(score_data["lh"])
    mel_notes, mel_lyrics = [], []
    for n in score_data["melody"]:
        st = n["on"] / 4.0
        ln = max(0.05, (n["off"] - n["on"]) / 4.0 - 0.02)
        mel_notes.append((st, ln, n["p"], 96 / 127.0))
        if n.get("lyric"):
            mel_lyrics.append((st, n["lyric"]))

    mx_rh = make_musicx(rh_notes, program=0, pedal=score_data["pedal"])
    mx_lh = make_musicx(lh_notes, program=0, pedal=score_data["pedal"])
    mx_mel = make_musicx(mel_notes, program=73, pedal=None, lyrics=mel_lyrics)

    # 构造 Studio One 分段速度轨与拍号轨（小节级精确映射：秒 <-> 拍）
    bar_times = [float(x) for x in score_data.get("bar_times", [])]
    bar_beats_list = [int(x) for x in score_data.get("bar_beats", [])]
    bar_start_16 = [int(x) for x in score_data.get("bar_start_16", [])]
    nbars = len(bar_beats_list)
    use_tempo_map = (
        len(bar_times) == nbars + 1
        and len(bar_start_16) == nbars
        and nbars > 0
        and any(
            abs((bar_times[i + 1] - bar_times[i]) - bar_beats_list[i] * beat_sec) > 0.015
            for i in range(nbars)
        )
    )

    # 合并相邻速度差 < 0.02 BPM 的小节段，保证 TempoTrack 干净清晰
    tempo_segments: list[tuple[float, float, float, float]] = []  # (start_sec, end_sec, start_beat, seg_bpm)
    if use_tempo_map:
        # 第 1 小节预备拍（0 .. score_start_beat @ bpm）
        first_bar_sec = bar_times[1] - bar_times[0]
        first_bar_bpm = 60.0 * bar_beats_list[0] / first_bar_sec
        raw_segs: list[tuple[float, float, float, float]] = [
            (0.0, score_start_beat * beat_sec, 0.0, bpm)
        ]
        for i in range(nbars):
            s0 = audio_start_sec + bar_times[i]
            s1 = audio_start_sec + bar_times[i + 1]
            b0 = score_start_beat + bar_start_16[i] / 4.0
            sbpm = 60.0 * bar_beats_list[i] / max(0.05, s1 - s0)
            raw_segs.append((s0, s1, b0, sbpm))
        for s0, s1, b0, sbpm in raw_segs:
            if tempo_segments and abs(tempo_segments[-1][3] - sbpm) < 0.02:
                prev = tempo_segments[-1]
                # 合并并重新计算精确平均 BPM 以防累计舍入误差
                tot_sec = s1 - prev[0]
                tot_beats = (b0 + (s1 - s0) * sbpm / 60.0) - prev[2]
                avg_bpm = 60.0 * tot_beats / max(0.05, tot_sec)
                tempo_segments[-1] = (prev[0], s1, prev[2], avg_bpm)
            else:
                tempo_segments.append((s0, s1, b0, sbpm))
    else:
        tempo_segments = [(0.0, 1.7976931348623156386368421785227527018228425601508e+200, 0.0, bpm)]

    # 拍号段（beat 0 默认 4/4；小节拍数变化时自动插入 TimeSignatureMapSegment）
    timesig_segments: list[tuple[float, int]] = [(0.0, 4)]
    if nbars > 0 and len(bar_start_16) == nbars:
        cur_num = 4
        for i in range(nbars):
            if bar_beats_list[i] != cur_num:
                timesig_segments.append((score_start_beat + bar_start_16[i] / 4.0, bar_beats_list[i]))
                cur_num = bar_beats_list[i]

    def raw_sec_to_s1_beat(t: float) -> float:
        s_t = audio_start_sec + t
        if s_t <= 0.0:
            return 0.0
        if not use_tempo_map:
            return s_t / beat_sec
        if s_t <= audio_start_sec + bar_times[0]:
            return s_t / beat_sec
        if s_t >= audio_start_sec + bar_times[-1]:
            last_bpm = tempo_segments[-1][3]
            return score_start_beat + score_len_beats + (s_t - (audio_start_sec + bar_times[-1])) * last_bpm / 60.0
        idx = bisect.bisect_right(bar_times, t) - 1
        idx = max(0, min(nbars - 1, idx))
        frac = (t - bar_times[idx]) / max(1e-6, bar_times[idx + 1] - bar_times[idx])
        return score_start_beat + bar_start_16[idx] / 4.0 + frac * bar_beats_list[idx]

    def raw_inst_to_musicx(raw_notes: list[dict], program: int) -> tuple[bytes, float]:
        ns = []
        max_end = 4.0
        for n in raw_notes:
            if n["end"] - n["start"] < 0.03:
                continue
            st = raw_sec_to_s1_beat(n["start"])
            en = raw_sec_to_s1_beat(n["end"])
            v = n.get("velocity", 0.0)
            vel = v if v > 0.05 else 0.65
            ns.append((st, max(0.05, en - st), int(n["pitch"]), vel))
            if en > max_end:
                max_end = en
        return make_musicx(ns, program=program), float(int(max_end // 4 + 2) * 4)

    full_insts = {i["name"]: i["notes"] for i in (full_analysis.get("transcription") or {}).get("instruments", [])}
    pstem_notes = pstem_transcription["instruments"][0]["notes"] if pstem_transcription.get("instruments") else []
    mx_pstem, len_pstem = raw_inst_to_musicx(pstem_notes, 0)
    mx_pfmix, len_pfmix = raw_inst_to_musicx(full_insts.get("acoustic_piano", []), 0)
    mx_drums, len_drums = raw_inst_to_musicx(full_insts.get("drums", []), 0)

    # 选择最具代表性的其他伴奏乐器（吉他/弦乐/贝斯/管乐）放入第 4 轨
    other_inst_name, other_prog, other_label, other_part = ("electric_bass", 33, "扒谱·贝斯", "Electric Bass")
    for cand_k, cand_prog, cand_lbl, cand_part in [
        ("acoustic_guitar", 25, "扒谱·木吉他", "Acoustic Guitar"),
        ("clean_electric_guitar", 27, "扒谱·电吉他", "Clean Guitar"),
        ("distorted_electric_guitar", 30, "扒谱·失真吉他", "Distorted Guitar"),
        ("string_ensemble", 48, "扒谱·弦乐", "Strings"),
        ("electric_bass", 33, "扒谱·贝斯", "Electric Bass"),
    ]:
        if len(full_insts.get(cand_k, [])) > 30:
            other_inst_name, other_prog, other_label, other_part = cand_k, cand_prog, cand_lbl, cand_part
            break
    mx_other, len_other = raw_inst_to_musicx(full_insts.get(other_inst_name, []), other_prog)
    mx_bvoc, len_bvoc = raw_inst_to_musicx(full_insts.get("voice", []), 54)

    ch_notes = []
    for c in score_data["chords"]:
        if c["symbol"] in ("N", "NC", ""):
            continue
        st = score_start_beat + c["start_beat"]
        ln = max(0.25, c["length_beats"] - 0.05)
        for p in _chord_block_notes(c["symbol"]):
            ch_notes.append((st, ln, p, 0.55))
    mx_chords = make_musicx(ch_notes, program=4)
    len_chords = float(int((score_start_beat + score_len_beats) // 4 + 2) * 4)

    piano_track_uid = "{" + str(uuid.uuid4()).upper() + "}"
    piano_chan_uid = "{" + str(uuid.uuid4()).upper() + "}"
    piano_clip_uid = "{" + str(uuid.uuid4()).upper() + "}"
    piano_comb_uid = "{" + str(uuid.uuid4()).upper() + "}"
    piano_pan_uid = "{" + str(uuid.uuid4()).upper() + "}"

    transcribe_specs = [
        ("扒谱·钢琴", "Performances/扒谱·钢琴/扒谱·钢琴(7).musicx", "扒谱·钢琴(独立分轨)", "Piano (Separated Stem)", mx_pstem, len_pstem),
        ("扒谱·失真吉他", "Performances/扒谱·失真吉他/扒谱·失真吉他(6).musicx", "扒谱·钢琴(全曲)", "Piano (Full Mix)", mx_pfmix, len_pfmix),
        ("扒谱·鼓", "Performances/扒谱·鼓/扒谱·鼓(5).musicx", "扒谱·鼓", "Drums", mx_drums, len_drums),
        ("扒谱·小号(误判)", "Performances/扒谱·小号(误判)/扒谱·小号(误判)(4).musicx", other_label, other_part, mx_other, len_other),
        ("扒谱·和声", "Performances/扒谱·和声/扒谱·和声(3).musicx", "扒谱·和声", "Backing Voice", mx_bvoc, len_bvoc),
        ("扒谱·贝斯", "Performances/扒谱·贝斯/扒谱·贝斯(2).musicx", "扒谱·和弦参考", "Chord Guide", mx_chords, len_chords),
    ]

    end_marker_beat = float(int((score_start_beat + score_len_beats) // 4 + 4) * 4)
    song_length_sec = max(audio_start_sec + audio_meta["accomp"]["dur"] + 15.0, end_marker_beat * beat_sec + 15.0)
    tempo_val = 60.0 / bpm
    env_val = (bpm - 10.0) / 390.0

    with zipfile.ZipFile(TEMPLATE_SONG, "r") as zin, zipfile.ZipFile(out_song, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            fn = item.filename
            if fn == "Song/score.notion":
                continue
            if fn == "Performances/钢琴左手/钢琴左手(0).musicx":
                zout.writestr(fn, mx_lh)
                continue
            if fn == "Performances/钢琴右手/钢琴右手(1).musicx":
                zout.writestr(fn, mx_rh)
                continue
            if fn == "Performances/旋律/旋律(8).musicx":
                zout.writestr(fn, mx_mel)
                continue

            matched_tr = next((sp for sp in transcribe_specs if sp[1] == fn), None)
            if matched_tr:
                _, _, new_tr, _, mx_bytes, _ = matched_tr
                old_idx = re.search(r"\((\d+)\)\.musicx$", fn).group(1)
                new_fn = f"Performances/{new_tr}/{new_tr}({old_idx}).musicx"
                zout.writestr(new_fn, mx_bytes)
                continue

            raw = zin.read(fn)

            if fn == "metainfo.xml":
                s = raw.decode("utf-8-sig")
                s = s.replace('value="淋过的大雨"', f'value="{escape(proj_name)}"')
                s = re.sub(r'id="Media:Tempo" value="[^"]+"', f'id="Media:Tempo" value="{bpm:.17g}"', s)
                s = re.sub(r'id="Media:TrackCount" value="[^"]+"', 'id="Media:TrackCount" value="14"', s)
                s = re.sub(r'id="Media:Length" value="[^"]+"', f'id="Media:Length" value="{int(song_length_sec)}"', s)
                zout.writestr(fn, ("\ufeff" + s).encode("utf-8"))
                continue

            if fn == "settings.xml":
                s = raw.decode("utf-8-sig")
                s = s.replace("/淋过的大雨/", f"/{proj_name}/")
                zout.writestr(fn, s.encode("utf-8"))
                continue

            if fn == "notepad.xml":
                s = raw.decode("utf-8-sig")
                for old_tr, _, new_tr, *_ in transcribe_specs:
                    s = s.replace(f'title="{old_tr}"', f'title="{escape(new_tr)}"')
                s = s.replace(
                    "</NotepadData>",
                    f'\t<NotepadItem id="{piano_track_uid}" title="原曲钢琴" text=""/>\r\n</NotepadData>',
                )
                zout.writestr(fn, ("\ufeff" + s).encode("utf-8"))
                continue

            if fn == "Devices/musictrackdevice.xml":
                s = raw.decode("utf-8-sig")
                for old_tr, _, new_tr, *_ in transcribe_specs:
                    s = s.replace(f'label="{old_tr}"', f'label="{escape(new_tr)}"')
                zout.writestr(fn, s.encode("utf-8"))
                continue

            if fn == "Devices/audiomixer.xml":
                s = raw.decode("utf-8-sig")
                m = re.search(r'(\t\t\t<AudioTrackChannel [^>]*label="原曲伴奏".*?\t\t\t</AudioTrackChannel>)', s, re.S)
                if not m:
                    raise RuntimeError("未在 audiomixer.xml 找到 原曲伴奏 通道")
                clone = m.group(1)
                clone = clone.replace('name="Channel02"', 'name="Channel05"')
                clone = clone.replace('label="原曲伴奏"', 'label="原曲钢琴"')
                clone = clone.replace('color="FFFF2A94"', 'color="FF2AA8FF"')
                clone = clone.replace("{5C5E9EF2-F3B9-4C0C-ABA2-9D340BE2BFFE}", piano_chan_uid)
                clone = clone.replace("{D0E1E82A-CE17-4EC6-B168-78F806B4A60F}", piano_comb_uid)
                clone = clone.replace("{855502B4-26D5-4AA6-AF21-E0E5DB144A20}", piano_pan_uid)
                s = s.replace(m.group(1), m.group(1) + "\r\n" + clone, 1)
                zout.writestr(fn, s.encode("utf-8"))
                continue

            if fn == "Song/mediapool.xml":
                s = raw.decode("utf-8-sig")
                s = s.replace("淋过的大雨_钢琴伴奏 Melody", f"{proj_name}_钢琴伴奏 Melody")
                s = s.replace("file:///D:/Projects/Studio One Projects/淋过的大雨/淋过的大雨.song",
                              f"file:///D:/Projects/Studio One Projects/{proj_name}/{proj_name}.song")
                for old_tr, old_fn, new_tr, *_ in transcribe_specs:
                    old_idx = re.search(r"\((\d+)\)\.musicx$", old_fn).group(1)
                    s = s.replace(f"media:///{old_fn}", f"media:///Performances/{new_tr}/{new_tr}({old_idx}).musicx")

                clip_updates = [
                    ("{B955CC6D-8A7D-4032-8AA7-55AF4DC78C85}", audio_meta["accomp"]),
                    ("{1FC2B9E8-7E61-4352-9370-48B87F85EECE}", audio_meta["vocal"]),
                    ("{C0F6D6AA-E0C9-407B-905D-AA30811197BA}", audio_meta["dry"]),
                    ("{9EDF1EB2-333A-4587-A886-65641C10CE10}", audio_meta["other_v"]),
                ]
                for cid, am in clip_updates:
                    pat = rf'(<AudioClip mediaID="{re.escape(cid)}" useCount="1" peak=")[^"]+(".*?>\s*<Url x:id="path" type="1" url=")[^"]+(".*?>\s*<AudioTempoMap[^/]+/>\s*<Attributes x:id="format" frameCount=")\d+(")'
                    s, nsub = re.subn(pat, rf'\g<1>{am["peak"]}\g<2>{am["url"]}\g<3>{am["frames"]}\g<4>', s, count=1, flags=re.S)
                    if nsub != 1:
                        raise RuntimeError(f"mediapool AudioClip 替换失败: {cid}")

                pm = audio_meta["piano"]
                piano_clip_xml = (
                    f'\t\t\t<AudioClip mediaID="{piano_clip_uid}" useCount="1" peak="{pm["peak"]}">\r\n'
                    f'\t\t\t\t<Url x:id="path" type="1" url="{pm["url"]}"/>\r\n'
                    f'\t\t\t\t<AudioTempoMap x:id="tempoMap" tempoApproved="1"/>\r\n'
                    f'\t\t\t\t<Attributes x:id="format" frameCount="{pm["frames"]}" sampleRate="{pm["sr"]}" numChannels="{pm["ch"]}" bitDepth="16"/>\r\n'
                    f'\t\t\t\t<List x:id="modifications">\r\n'
                    f'\t\t\t\t\t<AudioModification id="0">\r\n'
                    f'\t\t\t\t\t\t<List x:id="propertySets">\r\n'
                    f'\t\t\t\t\t\t\t<AudioBendProperties threshold="0.2000000000000000111022302462515654042363166809082" visible="0"/>\r\n'
                    f'\t\t\t\t\t\t</List>\r\n'
                    f'\t\t\t\t\t</AudioModification>\r\n'
                    f'\t\t\t\t</List>\r\n'
                    f'\t\t\t</AudioClip>\r\n'
                    f'\t\t</MediaFolder>'
                )
                idx_last = s.rfind("\t\t</MediaFolder>")
                s = s[:idx_last] + piano_clip_xml + s[idx_last + len("\t\t</MediaFolder>"):]
                zout.writestr(fn, ("\ufeff" + s).encode("utf-8"))
                continue

            if fn == "Song/song.xml":
                s = raw.decode("utf-8-sig")
                s = re.sub(r'timeFormat="0" length="300"', f'timeFormat="0" length="{int(song_length_sec)}"', s, count=1)

                # 写入单段或多段 TempoMap（秒坐标与 BPM 包络）
                inf_end = "1.7976931348623156386368421785227527018228425601508e+200"
                env_lines = []
                seg_lines = []
                for idx_seg, (s0, s1, b0, sbpm) in enumerate(tempo_segments):
                    ev_v = (sbpm - 10.0) / 390.0
                    t_v = 60.0 / sbpm
                    if idx_seg == 0:
                        env_lines.append(f'\t\t\t\t\t<EnvelopePoint value="{ev_v:.17g}"/>')
                    else:
                        env_lines.append(f'\t\t\t\t\t<EnvelopePoint start="{s0:.17g}" value="{ev_v:.17g}"/>')
                    end_s = inf_end if idx_seg == len(tempo_segments) - 1 else f"{s1:.17g}"
                    start_s = "0" if idx_seg == 0 else f"{s0:.17g}"
                    seg_lines.append(
                        f'\t\t\t\t<TempoMapSegment curveType="0" start="{start_s}" end="{end_s}"\r\n'
                        f'\t\t\t\t                 tempo="{t_v:.17g}"/>'
                    )
                tempo_block = (
                    '\t\t\t<TempoMap x:id="tempoMap">\r\n'
                    '\t\t\t\t<Attributes x:id="envelope">\r\n'
                    + "\r\n".join(env_lines) + "\r\n"
                    + '\t\t\t\t</Attributes>\r\n'
                    + "\r\n".join(seg_lines) + "\r\n"
                    + '\t\t\t</TempoMap>'
                )
                s = re.sub(r'\t\t\t<TempoMap x:id="tempoMap">.*?\t\t\t</TempoMap>', tempo_block, s, count=1, flags=re.S)

                # 写入单段或多段 TimeSignatureMap（含 2/4、3/4、5/4 等结构小节）
                ts_lines = [
                    f'\t\t\t\t<TimeSignatureMapSegment start="{b_ts:g}" numerator="{num_ts}" denominator="4" type="0"/>'
                    for b_ts, num_ts in timesig_segments
                ]
                ts_block = (
                    '\t\t\t<TimeSignatureMap x:id="timeSignatureMap">\r\n'
                    + "\r\n".join(ts_lines) + "\r\n"
                    + '\t\t\t</TimeSignatureMap>'
                )
                s = re.sub(
                    r'\t\t\t<TimeSignatureMap x:id="timeSignatureMap">.*?\t\t\t</TimeSignatureMap>',
                    ts_block,
                    s,
                    count=1,
                    flags=re.S,
                )

                s = re.sub(
                    r'<TimeZone start="0" end="[^"]+" name=""/>',
                    f'<TimeZone start="0" end="{song_length_sec + 30:.17g}" name=""/>',
                    s,
                    count=1,
                )

                sec_markers = []
                for sec in score_data["sections"]:
                    if not sec.get("name"):
                        continue
                    sb = score_start_beat + sec["start_beat"]
                    sec_markers.append(f'\t\t\t\t<MarkerEvent markerStop="0" markerType="0" start="{sb:g}" timeFormat="2" name="{escape(sec["name"])}"/>')
                marker_block = (
                    '\t\t\t<MarkerTrack version="1" timeFormat="2">\r\n'
                    '\t\t\t\t<Attributes x:id="attributes" hidden="0"/>\r\n'
                    '\t\t\t\t<MarkerEvent markerStop="0" markerType="2" timeFormat="2" name="开始"/>\r\n'
                    + "\r\n".join(sec_markers) + "\r\n"
                    + f'\t\t\t\t<MarkerEvent markerStop="0" markerType="3" start="{end_marker_beat:g}" timeFormat="2" name="结束"/>\r\n'
                    + '\t\t\t</MarkerTrack>'
                )
                s = re.sub(r'\t\t\t<MarkerTrack.*?</MarkerTrack>', marker_block, s, count=1, flags=re.S)

                chord_xmls = [
                    x for x in (
                        _chord_to_s1_xml(score_start_beat + c["start_beat"], c["length_beats"], c["symbol"])
                        for c in reversed(score_data["chords"])
                    ) if x
                ]
                m_ct = re.search(r'(<ChordTrack [^>]*>\s*<Attributes x:id="attributes"[^>]*/>)(.*?)(\s*</ChordTrack>)', s, re.S)
                if not m_ct:
                    raise RuntimeError("未找到 ChordTrack")
                s = s[:m_ct.start()] + m_ct.group(1) + "\r\n" + "\r\n".join(chord_xmls) + m_ct.group(3) + s[m_ct.end():]

                s = re.sub(
                    r'(clipID="\{1134BF7C-CCB1-4630-84BD-81CC9A780014\}"\s+start=")[^"]+("\s+timeFormat="2"\s+length=")[^"]+("\s+name=")[^"]+(")',
                    rf'\g<1>{score_start_beat:g}\g<2>{score_len_beats:g}\g<3>{escape(proj_name)}_钢琴伴奏 Melody\g<4>',
                    s,
                    count=1,
                )
                for cid in ("{11ABC879-92DC-4C3C-A5A9-6CB92EBF5BA5}", "{2D35557B-D34A-4C5A-B227-B0F38A093DF3}"):
                    s = re.sub(
                        rf'(clipID="{re.escape(cid)}"\s+start=")[^"]+("\s+timeFormat="2"\s+length=")[^"]+(")',
                        rf'\g<1>{score_start_beat:g}\g<2>{score_len_beats:g}\g<3>',
                        s,
                        count=1,
                    )

                audio_ev_updates = [
                    ("{C0F6D6AA-E0C9-407B-905D-AA30811197BA}", audio_meta["dry"]),
                    ("{9EDF1EB2-333A-4587-A886-65641C10CE10}", audio_meta["other_v"]),
                    ("{1FC2B9E8-7E61-4352-9370-48B87F85EECE}", audio_meta["vocal"]),
                    ("{B955CC6D-8A7D-4032-8AA7-55AF4DC78C85}", audio_meta["accomp"]),
                ]
                for cid, am in audio_ev_updates:
                    s, nsub = re.subn(
                        rf'(clipID="{re.escape(cid)}"\s+start=")[^"]+("\s+timeFormat="0"\s+length=")[^"]+("\s+name=")[^"]+(")',
                        rf'\g<1>{audio_start_sec:.17g}\g<2>{am["dur"]:.17g}\g<3>{am["name"]}\g<4>',
                        s,
                        count=1,
                    )
                    if nsub != 1:
                        raise RuntimeError(f"song.xml AudioEvent 替换失败: {cid}")

                pm = audio_meta["piano"]
                piano_track_xml = (
                    f'\t\t\t<MediaTrack mediaType="Audio" tempoFollow="2" materialMode="0" trackNumber="8" layersFollow="1" followLayerName="0"\r\n'
                    f'\t\t\t            followGlobalTransposition="0" version="1" trackID="{piano_track_uid}"\r\n'
                    f'\t\t\t            parentFolder="{{05AD0731-3332-4150-8E88-6A98A13EA6AD}}" timeFormat="2" mute="1" name="原曲钢琴"\r\n'
                    f'\t\t\t            color="FF2AA8FF">\r\n'
                    f'\t\t\t\t<SpeakerSetup x:id="trackFormat" type="Stereo"/>\r\n'
                    f'\t\t\t\t<UID x:id="channelID" uid="{piano_chan_uid}"/>\r\n'
                    f'\t\t\t\t<Attributes x:id="AutomationRegionList" visible="0">\r\n'
                    f'\t\t\t\t\t<AutomationRegion title="音量" identity="param:///AudioMixer/{piano_chan_uid}/volume"\r\n'
                    f'\t\t\t\t\t                  metaIdentity="AudioTrackChannel/volume" userRenamed="0"\r\n'
                    f'\t\t\t\t\t                  color="FFFFD829" mute="0">\r\n'
                    f'\t\t\t\t\t\t<Url x:id="points" type="1" url="media:///Envelopes/原曲钢琴/音量.envelopex"/>\r\n'
                    f'\t\t\t\t\t</AutomationRegion>\r\n'
                    f'\t\t\t\t\t<AutomationRegion title="声像 左/右" identity="param:///AudioMixer/{piano_chan_uid}/Panner/panX1"\r\n'
                    f'\t\t\t\t\t                  metaIdentity="AudioPanner/panX1" userRenamed="0" color="FFC7FF3A"\r\n'
                    f'\t\t\t\t\t                  mute="0">\r\n'
                    f'\t\t\t\t\t\t<Url x:id="points" type="1" url="media:///Envelopes/原曲钢琴/声像 左_右.envelopex"/>\r\n'
                    f'\t\t\t\t\t</AutomationRegion>\r\n'
                    f'\t\t\t\t</Attributes>\r\n'
                    f'\t\t\t\t<Attributes x:id="attributes" height="61"/>\r\n'
                    f'\t\t\t\t<List x:id="Events">\r\n'
                    f'\t\t\t\t\t<AudioEvent clipID="{piano_clip_uid}" start="{audio_start_sec:.17g}"\r\n'
                    f'\t\t\t\t\t            timeFormat="0" length="{pm["dur"]:.17g}"\r\n'
                    f'\t\t\t\t\t            name="{pm["name"]}" speed="1" transpose="0"\r\n'
                    f'\t\t\t\t\t            tune="0" normalize="0" modification="0">\r\n'
                    f'\t\t\t\t\t\t<Attributes x:id="attributes" trackID="{piano_track_uid}"/>\r\n'
                    f'\t\t\t\t\t</AudioEvent>\r\n'
                    f'\t\t\t\t</List>\r\n'
                    f'\t\t\t</MediaTrack>'
                )
                for old_n in range(13, 7, -1):
                    s = s.replace(f'trackNumber="{old_n}"', f'trackNumber="{old_n + 1}"')
                m_ac = re.search(r'(\t\t\t<MediaTrack [^>]*name="原曲伴奏".*?\t\t\t</MediaTrack>)', s, re.S)
                if not m_ac:
                    raise RuntimeError("未找到 原曲伴奏 MediaTrack")
                s = s.replace(m_ac.group(1), m_ac.group(1) + "\r\n" + piano_track_xml, 1)

                part_clip_ids = [
                    "{BF98B9C7-3E13-4D67-9E64-90755FC85B8C}",
                    "{A147BAA4-0C93-4C0E-938C-E75B0FD36114}",
                    "{E579111B-DB32-4CE7-82E2-C58CDDF05280}",
                    "{42D507FD-879B-4AFE-A1DD-BD042E589E89}",
                    "{41E82401-AA62-48EA-83BC-72865B5A5B3B}",
                    "{18106919-562D-4A81-B300-63D03CF87F75}",
                ]
                for (old_tr, _, new_tr, new_part, _, new_len), cid in zip(transcribe_specs, part_clip_ids):
                    s = s.replace(f'name="{old_tr}"', f'name="{escape(new_tr)}"')
                    s = re.sub(
                        rf'(clipID="{re.escape(cid)}"\s+timeFormat="2"\s+length=")[^"]+("\s+name=")[^"]+(")',
                        rf'\g<1>{new_len:g}\g<2>{escape(new_part)}\g<3>',
                        s,
                        count=1,
                    )

                zout.writestr(fn, ("\ufeff" + s).encode("utf-8"))
                continue

            zout.writestr(fn, raw)

        zout.writestr("Envelopes/原曲钢琴/音量.envelopex", zin.read("Envelopes/原曲伴奏/音量.envelopex"))
        zout.writestr("Envelopes/原曲钢琴/声像 左_右.envelopex", zin.read("Envelopes/原曲伴奏/声像 左_右.envelopex"))

    print(f"[Studio One] 生成工程: {out_song} ({out_song.stat().st_size:,} bytes) | BPM={bpm} | audio_start={audio_start_sec:.4f}s | score_start_beat={score_start_beat:g}", flush=True)
    return out_song


# ---------------------------------------------------------------- MuseScore 排版 + 试听混音
def render_musescore_and_mix(
    xml_path: Path,
    mid_path: Path,
    vocal_wav: Path,
    bar1_sec: float,
    mix_mp3_out: Path,
    style_path: Path = DEFAULT_STYLE,
) -> Path:
    """用 MuseScore 4 导出 .mscz / .pdf，并用纯钢琴 MIDI（不含旋律轨）渲染钢琴音频与原唱人声精确对齐混音。"""
    xml = xml_path.read_text(encoding="utf-8")
    xml = re.sub(r"<scaling>.*?</scaling>", "", xml, count=1, flags=re.S)
    xml = re.sub(r"<lyric-font[^>]*/>", "", xml, count=1)

    # 生成只包含钢琴两手（去掉旋律轨）的临时 MIDI，供 MuseScore 渲染纯钢琴伴奏音频
    piano_only_mid = mid_path.with_name(mid_path.stem + "_piano_only_tmp.mid")
    raw_mid = mid_path.read_bytes()
    ppq = struct.unpack(">H", raw_mid[12:14])[0]
    pos, chunks = 14, []
    while pos < len(raw_mid):
        sz = struct.unpack(">I", raw_mid[pos + 4:pos + 8])[0]
        chunks.append(raw_mid[pos:pos + 8 + sz])
        pos += 8 + sz
    # chunks[0]=tempo, chunks[1]=melody, chunks[2]=RH, chunks[3]=LH
    piano_chunks = [chunks[0], chunks[2], chunks[3]]
    piano_only_mid.write_bytes(b"MThd" + struct.pack(">IHHH", 6, 1, len(piano_chunks), ppq) + b"".join(piano_chunks))

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        tmp_xml = tmp_dir / xml_path.name
        tmp_xml.write_text(xml, encoding="utf-8")
        for dst in (xml_path.with_suffix(".mscz"), xml_path.with_suffix(".pdf")):
            subprocess.run([MSCORE_EXE, "-S", str(style_path), "-o", str(dst), str(tmp_xml)],
                           check=True, capture_output=True, timeout=300)
        piano_wav = tmp_dir / "piano_render.wav"
        subprocess.run([MSCORE_EXE, "-o", str(piano_wav), str(piano_only_mid)],
                       check=True, capture_output=True, timeout=300)
        piano_only_mid.unlink(missing_ok=True)

        # 精确对齐混音：原唱从 t=0 开始，渲染出的钢琴从 bar1_sec 开始叠加
        v_audio, v_sr = sf.read(str(vocal_wav), dtype="float32", always_2d=True)
        p_audio, p_sr = sf.read(str(piano_wav), dtype="float32", always_2d=True)
        if p_sr != v_sr:
            import librosa
            p_audio = np.stack([librosa.resample(p_audio[:, c], orig_sr=p_sr, target_sr=v_sr) for c in range(p_audio.shape[1])], axis=1)
        if p_audio.shape[1] == 1:
            p_audio = np.repeat(p_audio, 2, axis=1)
        if v_audio.shape[1] == 1:
            v_audio = np.repeat(v_audio, 2, axis=1)

        offset_samples = int(round(bar1_sec * v_sr))
        total_len = max(len(v_audio), max(0, offset_samples) + len(p_audio))
        mix = np.zeros((total_len, 2), dtype=np.float32)
        mix[:len(v_audio)] += v_audio * 0.72
        if offset_samples >= 0:
            mix[offset_samples:offset_samples + len(p_audio)] += p_audio * 0.95
        else:
            src_start = -offset_samples
            mix[:len(p_audio) - src_start] += p_audio[src_start:] * 0.95
        peak = float(np.max(np.abs(mix)))
        if peak > 0.95:
            mix = mix * (0.95 / peak)
        mix_wav = tmp_dir / "mix.wav"
        sf.write(str(mix_wav), mix, v_sr, subtype="PCM_16")
        mix_mp3_out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(mix_wav), "-b:a", "128k", "-ar", "44100", str(mix_mp3_out)],
            check=True,
        )
    print(f"[Mixdown] 生成试听混音: {mix_mp3_out} ({mix_mp3_out.stat().st_size/1024:.0f} KB)", flush=True)
    return mix_mp3_out
