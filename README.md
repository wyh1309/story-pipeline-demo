# story_pipeline (demo)

Automated pipeline that turns a Chinese-language source video into an English-narrated
long-form video: six stages from acquisition to a finished subtitle track.

**This repository is a sanitized demo.** The full pipeline runs in production on a
private repository; translation prompts, channel operations documents and per-video
working data are not included here. What is included is the orchestration layer, one
complete stage implementation (L6), and the dependency list — enough to read how the
system is wired and how failures are contained.

## Stages

| Stage | What it does | Artifact it leaves behind |
|---|---|---|
| L1 | Fetch source, apply duration / play-count filters | `meta.json`, `source.mp4` |
| L2 | ASR transcription | `raw_transcript.txt` |
| L3 | Chinese edit: cleanup, character-to-English name map, structure | `edited_story.md`, `name_map.json` |
| L4 | Sentence-level translation plus an audit pass (source fidelity, name consistency, pronouns) | `english_script.txt`, `l4_audit.json` |
| L5 | TTS narration with word-level timings | `narration.mp3`, `word_timestamps.json` |
| L6 | Subtitle track built from those timings | `subtitles.srt` |

Stage scripts 1–5 are private. `scripts/run_pipeline.py` (the orchestrator) and
`scripts/6_compose.py` (a complete stage) are shown in full.

## Design decisions

- **Every stage writes an artifact; nothing is passed in memory.** A bad run resumes
  from the failing stage with `--from-stage`, instead of re-running everything.
- **A stage can veto the next one.** `run_pipeline.py` refuses to start L5 unless
  `l4_audit.json` reports `status: "clean"`. The audit is a gate, not a log line —
  an unreadable or failed audit exits the run rather than degrading quietly.
- **Subtitle timing comes from the TTS word timings**, so captions cannot drift
  against the narration. L6 groups words into 7-word cues and splits longer cues on a
  word boundary, never mid-phrase.
- **Deterministic output formatting**: SRT timestamps are rendered from float seconds
  with fixed-width fields, so a re-run produces a byte-identical track.

## Read the orchestration without running anything

```bash
python scripts/run_pipeline.py https://www.bilibili.com/video/BVxxxxxxxxxx --dry-run
```

The dry run prints the exact command for each stage. A real run needs the private
stage scripts and API credentials (ASR, translation model, Azure Speech).

## Layout

```
scripts/run_pipeline.py   orchestrator: stage wiring, resume, audit gate
scripts/6_compose.py      L6: word timings -> SRT cues
requirements.txt          minimal runtime dependencies
```
