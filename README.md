# story_pipeline (demo)

Automated pipeline that turns a Chinese-language source video into an English-narrated
long-form video: six stages from acquisition to a finished subtitle track.

**This is a sanitized demo.** The production pipeline lives in a private repository;
translation prompts, channel operations documents and per-video working data are not
included here. What is included: the orchestration layer, the ASR stage, the TTS stage,
the subtitle stage, and the dependency list — enough to run everything except the two
script-editing stages that carry the prompting work.

## Stages

| Stage | What it does | Artifact it leaves behind | In this repo |
|---|---|---|---|
| L1 | Fetch source, apply duration / play-count filters | `meta.json`, `source.*` | private |
| L2 | Streaming ASR, 20-minute chunks | `raw_transcript.txt` | `scripts/2_transcribe.py` |
| L3 | Chinese edit: cleanup, name map, structure | `edited_story.md`, `name_map.json` | private |
| L4 | Sentence-level translation plus an audit pass (source fidelity, name consistency, pronouns) | `english_script.txt`, `l4_audit.json` | private |
| L5 | TTS narration with word-level timings | `narration.mp3`, `word_timestamps.json` | `scripts/5_tts_azure.py` |
| L6 | Subtitle track built from those timings | `subtitles.srt` | `scripts/6_compose.py` |

## Design decisions

- **Every stage writes an artifact; nothing is passed in memory.** A bad run resumes
  from the failing stage with `--from-stage`, instead of re-running everything.
- **A stage can veto the next one.** `run_pipeline.py` refuses to start L5 unless
  `l4_audit.json` reports `status: "clean"`. The audit is a gate, not a log line —
  an unreadable or failed audit exits the run rather than degrading quietly.
- **Subtitle timing comes from the TTS word timings**, so captions cannot drift
  against the narration. L6 groups words into 7-word cues and splits longer cues on a
  word boundary, never mid-phrase.
- **Chunks are concatenated as PCM, then encoded once.** Encoding every chunk to MP3
  and stream-copying them adds encoder padding at each boundary that Azure's word
  timestamps do not account for — subtitles drift a little more with every chunk. L5
  keeps chunks as 16 kHz mono PCM and encodes the final `narration.mp3` in one pass;
  the chunk offset advances by measured PCM duration, not by the last word's end time.
- **Deterministic output formatting**: SRT timestamps are rendered from float seconds
  with fixed-width fields, so a re-run produces an identical track.

## Read the orchestration without running anything

```bash
python scripts/run_pipeline.py https://www.bilibili.com/video/BVxxxxxxxxxx --dry-run
```

The dry run prints the exact command for each stage. A real run needs the private
stage scripts and three sets of credentials (ASR, translation model, Azure Speech),
all read from environment variables — no keys are stored in the repository.

## Layout

```
scripts/run_pipeline.py   orchestrator: stage wiring, resume, audit gate
scripts/2_transcribe.py   L2: chunked streaming ASR
scripts/5_tts_azure.py    L5: chunked TTS, word/punctuation boundaries, PCM concat
scripts/6_compose.py      L6: word timings -> SRT cues
requirements.txt          minimal runtime dependencies
```
