r"""曲目分析诊断工具：检查节拍稳定性、调性/和弦、独立钢琴分轨能量、MuScriptor 扒谱分布与歌词对齐。

用法：
    C:\Users\demon\Documents\Kanade\engines\score\.venv\Scripts\python.exe inspect_song.py <song_work_dir> <stem_prefix>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

NOTE_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    work_dir = Path(sys.argv[1])
    stem_prefix = sys.argv[2]
    score_dir = work_dir / "piano_score"
    analysis_path = score_dir / "analysis" / "full" / "analysis.json"
    pstem_path = score_dir / "analysis" / "piano_stem_transcription.json"
    piano_wav = work_dir / "分轨" / f"{stem_prefix}_piano.wav"
    other_wav = work_dir / "分轨" / f"{stem_prefix}_other.wav"

    d = json.loads(analysis_path.read_text(encoding="utf-8"))
    pstem = json.loads(pstem_path.read_text(encoding="utf-8"))

    beats = np.array(d["beats"], dtype=float)
    downbeats = np.array(d["downbeats"], dtype=float)
    beat_diffs = np.diff(beats)
    db_diffs = np.diff(downbeats)
    med_beat = float(np.median(beat_diffs)) if len(beat_diffs) else 0.0
    med_bpm = 60.0 / med_beat if med_beat > 0 else 0.0
    beats_per_bar = round(float(np.median(db_diffs)) / med_beat) if len(db_diffs) and med_beat > 0 else 4

    print(f"=== {work_dir.name} ===")
    print(f"Detected key: {d.get('key')} | BPM(field): {d.get('bpm')} | Median beat BPM: {med_bpm:.3f} | Beats/bar est: {beats_per_bar}")
    print(f"Total beats: {len(beats)} ({beats[0]:.3f}s .. {beats[-1]:.3f}s) | Downbeats: {len(downbeats)} ({downbeats[0]:.3f}s .. {downbeats[-1]:.3f}s)")

    # 检查恒速拟合误差
    if len(downbeats) >= 8:
        idx = np.arange(len(downbeats))
        # 剔除首尾 3 小节做稳健线性拟合
        sl = slice(2, max(4, len(downbeats) - 4))
        slope, intercept = np.polyfit(idx[sl], downbeats[sl], 1)
        fit_bpm = 60.0 * beats_per_bar / slope
        resid = (downbeats - (intercept + slope * idx)) * 1000.0
        print(f"Linear fit (bars 3..{len(downbeats)-4}): bar_dur={slope:.4f}s => BPM={fit_bpm:.4f}, t0={intercept:.4f}s")
        print(f"Downbeat residuals (ms): median={np.median(np.abs(resid[sl])):.1f}, max_inner={np.max(np.abs(resid[sl])):.1f}")
        # 打印偏差较大的小节
        big = [(i + 1, round(downbeats[i], 3), round(resid[i], 1), round(60.0 * beats_per_bar / (downbeats[i + 1] - downbeats[i]), 2) if i + 1 < len(downbeats) else 0)
               for i in range(len(downbeats)) if abs(resid[i]) > 120]
        if big:
            print(f"Bars with >120ms drift (first 15): {big[:15]}")

    # 独立钢琴分轨与全曲混音能量对比
    py, sr = sf.read(str(piano_wav), dtype="float32", always_2d=True)
    oy, _ = sf.read(str(other_wav), dtype="float32", always_2d=True)
    pm = py.mean(axis=1)
    om = oy.mean(axis=1)
    print(f"Audio dur: {len(pm)/sr:.2f}s | Piano stem RMS: {np.sqrt(np.mean(pm**2)):.4f} | Other RMS: {np.sqrt(np.mean(om**2)):.4f} | Ratio: {np.sqrt(np.mean(pm**2))/(np.sqrt(np.mean(om**2))+1e-9):.2f}")

    # 乐器转录统计
    print("Full-mix transcription instruments:")
    for inst in (d.get("transcription") or {}).get("instruments", []):
        print(f"  - {inst['name']:28s}: {len(inst['notes']):4d} notes")
    pnotes = pstem["instruments"][0]["notes"] if pstem.get("instruments") else []
    print(f"Piano-stem transcription notes: {len(pnotes)}")

    # 逐小节汇总：时间、时长/估算BPM、钢琴RMS、钢琴扒谱音符数、和弦标签、旋律首句歌词
    chords = d.get("chords", [])
    mel = d.get("melody", {}).get("notes", [])
    print("\nBar | Start  |  BPM  | P_RMS | P_N | Chords | Lyrics")
    print("-" * 95)
    for i in range(len(downbeats)):
        t0 = downbeats[i]
        t1 = downbeats[i + 1] if i + 1 < len(downbeats) else min(len(pm) / sr, t0 + (float(np.median(db_diffs)) if len(db_diffs) else 4.0))
        bar_bpm = 60.0 * beats_per_bar / max(0.1, t1 - t0)
        s0, s1 = int(t0 * sr), min(len(pm), int(t1 * sr))
        prms = float(np.sqrt(np.mean(pm[s0:s1] ** 2))) if s1 > s0 else 0.0
        pn = sum(1 for n in pnotes if t0 - 0.05 <= n["start"] < t1 - 0.05 and n["end"] - n["start"] >= 0.03)
        bar_ch = [c["label"] for c in chords if c["end"] > t0 + 0.1 and c["start"] < t1 - 0.1]
        # 去连续重复
        ch_dedup = []
        for x in bar_ch:
            if not ch_dedup or ch_dedup[-1] != x:
                ch_dedup.append(x)
        bar_lyr = "".join(n.get("lyric", "") for n in mel if t0 - 0.05 <= n["start"] < t1 - 0.05)
        print(f"{i+1:3d} | {t0:6.2f} | {bar_bpm:5.1f} | {prms:.3f} | {pn:3d} | {' '.join(ch_dedup):26s} | {bar_lyr}")


if __name__ == "__main__":
    main()
