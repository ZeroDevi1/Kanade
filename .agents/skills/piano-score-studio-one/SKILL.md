---
name: piano-score-studio-one
description: >-
  Separate independent piano stems, transcribe and arrange playable left/right-hand
  piano accompaniment scores (MusicXML, MIDI, MuseScore, PDF), and build Studio One 8.2
  (.song) projects from audio files in Kanade, with mandatory audio-listening verification.
  Use when the user asks to transcribe piano accompaniment, fix or refine piano scores,
  separate piano stems, or package songs into Studio One projects.
---

# Piano Score & Studio One Project Pipeline

End-to-end workflow for turning songs into playable piano accompaniment scores and ready-to-mix Studio One 8.2 `.song` projects using Kanade's local stems/score engines, MuseScore 4, and the bundled helper library in [scripts/piano_pipeline_lib.py](./scripts/piano_pipeline_lib.py).

## Environment & Hardware Constraints

- **Stems Python**: `C:\Users\demon\Documents\Kanade\engines\stems\.venv\Scripts\python.exe` (requires `$env:KANADE_MODELS_DIR = 'C:\Users\demon\Documents\Kanade\models'`).
- **Score Python**: `C:\Users\demon\Documents\Kanade\engines\score\.venv\Scripts\python.exe` (`numpy`, `soundfile`, `librosa`, `kanade_score`, `muscriptor`).
- **MuseScore 4**: `C:\Program Files\MuseScore 4\bin\MuseScore4.exe` with default style `piano_score.mss`.
- **Studio One Template**: `D:\Projects\Studio One Projects\淋过的大雨\淋过的大雨.song` (always copy to a backup template file and set `STUDIO_ONE_TEMPLATE_SONG` before modifying `淋过的大雨.song` itself).
- **GPU Serialization**: Local GPU has 8 GB VRAM (RTX 5060). Run separation and transcription jobs **strictly sequentially**—never launch two GPU models concurrently.
- **PowerShell Path Pitfall**: Paths with curly quotes (`“` `”`, e.g. `汪苏泷“十万伏特”...`) break double-quoted PowerShell strings. Always use single-quoted here-strings `@' ... '@` or Python `Path.glob(...)`.
- **FFmpeg Preview Encoding**: Always pass `-vn` when encoding MP3 previews for `read_file` audio listening (strips embedded album art to keep files compact):
  `ffmpeg -y -i <in> -vn -ac 2 -b:a 96k <out.mp3> -loglevel error`

## Workflow

### Step 1: Listen to the Original Song First
Encode the source audio to a compact `-vn` MP3 and listen via `read_file`. Note key changes, tempo feel (steady vs. live drift vs. rubato intro/outro), dramatic pauses, and piano texture changes (e.g. solo intro, delicate verse arpeggio, driving chorus, soft outro).

### Step 2: 5-Step Purification + Independent Piano Stem (`BS-Roformer-SW`)
Run the 5-step vocal/accompaniment purification chain (`melband_roformer_inst_v1e` → `melband_roformer_big_beta5e` → `karaoke` → `dereverb` → `denoise`), then run **`BS-Roformer-SW.ckpt` 6-stem separation on pure accompaniment `_other.wav`** (never on the full mix, to eliminate vocal bleed into the piano stem). Export `{title}_人声.wav`, `{title}_伴奏.wav`, and `{title}_钢琴.wav` to the song's working directory.

### Step 3: Analysis & Independent Piano Transcription
1. Run `kanade_score.analyze.run_analyze` with `options.transcribe = False` (avoids slow 2000-token EOS loops on dense mixes) to get `beats`, `downbeats`, `key`, `chords`, and vocal `melody` + LRC alignment.
2. Run `kanade_score.transcribe.transcribe(..., instruments=["acoustic_piano"])` **only on the separated `_piano.wav`**.
3. Compute beat-aligned `piano_chroma.json` and `accomp_chroma.json` for chord verification.

### Step 4: Listen to Piano Stem & Run Bar-by-Bar Diagnosis
1. Encode `_piano.wav` (`-vn` MP3) and listen via `read_file` to verify separation quality, true voicing, and any mid-song modulations or rubato passages.
2. Run [scripts/inspect_song.py](./scripts/inspect_song.py) (or a focused BPM/bar dump) and check for:
   - **Exact BPM & Bar-1 anchor** (watch for `beat_this` half-time/double-time jumps; fit constant BPM on eighth/quarter grids first).
   - **Structural irregular bars**: check section boundaries modulo bar duration to catch real 2/4, 3/4, or 5/4 breath bars (e.g. a 1-beat or 3-beat dramatic pause before a verse or final chord).
   - **Rubato / ritardando**: supply measured `bar_times` and `rit_start_bar` for slowing outros instead of forcing rigid grids.
   - **Key modulations**: pass `key_changes={bar1: new_fifths}` to `ScoreGrid` so MusicXML key signatures, accidentals, and melody pitch snapping update accurately.
   - **MuScriptor artifacts**: filter sub-octave overtone phantoms (`pitch < 33` or `> 96`), inspect bars with unusually high/low note counts for glissando hallucinations (patch from parallel sections when needed), and **do not blindly merge electric bass into LH** (it muddies light piano verses/interludes/outros).
   - **LRC header/alignment quirks**: check the first and bridge melody notes for shifted syllables caused by credit lines in `.lrc` files and fix via `lyric_set`.

### Step 5: Generate Score, Render Preview Mixdown, & Build Studio One `.song`
Create a song-specific `piano_score/make_score_v2.py` importing [scripts/piano_pipeline_lib.py](./scripts/piano_pipeline_lib.py):
1. Configure `ScoreGrid` (`chart`, `bar_beats`, `bar_times`, `sections`, optional `flat_bars`, `no_pedal_bars`, `rit_start_bar`, `key_changes`).
2. Compute real expression dynamics with `LoudnessCurve(PIANO_WAV, grid)`.
3. Split hands with `split_hands_generic` (use `custom_bar_hook` for high music-box textures, light interludes, or sparse outros), then run `make_playable` and `assign_fingering`.
4. Export `.musicxml`, `.mid`, and `piano_score_data.json`.
5. Call `render_musescore_and_mix` to produce `.mscz`, `.pdf`, and a beat-aligned **piano + separated vocal preview MP3**.
6. Call `build_studio_one_project` to clone the template `.song` (preserving all 10 plugin presets including Pianoteq 9, Pro EQ, Compressor, Room Reverb, Limiter), copy all 5 audio stems (`干声`/`和声`/`人声`/`伴奏`/`独立钢琴`) to `Media/`, update MIDI/ChordTrack/MarkerTrack, and copy the preview MP3 to `Mixdown/`.

### Step 6: Mandatory Audio-Listening Verification
- **Always listen end-to-end** to the generated `piano + vocal` preview MP3 via `read_file`.
- Check: downbeat lock across all sections (especially after interludes, irregular bars, and outros), harmonic accuracy against the vocal, absence of stray bleed/wrong notes, clean pauses/breaths, and natural dynamic arc.
- If any bar sounds off, fix `make_score_v2.py`, re-run, and **re-listen** until clean.
- Before delivering, verify the `.song` archive integrity (55 entries, 10 `Presets/`, 5 `Media/` WAVs) and state clearly that final auditioning inside Studio One with Pianoteq 9 remains for the user.
