#!/usr/bin/env python3
"""
Layer 2: Transcribe source audio via a streaming ASR endpoint.

Uploads audio as Base64 directly to the provider (no third-party hosting).
Chunks are 20 minutes because a Base64-encoded MP3 chunk lands around 5 MB.

Usage:
    python scripts/2_transcribe.py <bv_id>

Output:
    pending/<bv_id>/raw_transcript.txt
"""
import base64
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
PENDING = ROOT / "pending"

ASR_SSE = "https://api.stepfun.com/v1/audio/asr/sse"

# 20 min per chunk. Base64 mp3 is about 5MB per chunk, sent as JSON body.
CHUNK_SECONDS = 20 * 60


def get_api_key() -> str:
    key = os.environ.get("ASR_API_KEY")
    if not key:
        sys.exit("[L2] ASR_API_KEY not set.")
    return key


def get_duration(audio_path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)],
        capture_output=True, text=True, check=True,
    )
    return float(result.stdout.strip())


def encode_chunk(src: Path, out: Path, start: float, duration: float) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-ss", str(start), "-t", str(duration),
         "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
         "-b:a", "64k", str(out)],
        check=True, capture_output=True,
    )


def transcribe_sse(api_key: str, mp3_path: Path) -> str:
    """Send mp3 as Base64 to the SSE endpoint, return the full transcript text."""
    with open(mp3_path, "rb") as f:
        audio_b64 = base64.b64encode(f.read()).decode("ascii")

    payload = {
        "audio": {
            "data": audio_b64,
            "input": {
                "transcription": {
                    "model": "stepaudio-2.5-asr",
                    "language": "zh",
                    "enable_itn": True,
                },
                "format": {"type": "mp3"},
            },
        }
    }

    print(f"[L2]   sending {len(audio_b64)//1024}KB base64 to SSE ...")

    resp = requests.post(
        ASR_SSE,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        json=payload,
        stream=True,
        timeout=300,
    )
    resp.raise_for_status()
    resp.encoding = "utf-8"  # SSE streams default to Latin-1; force UTF-8

    full_text = ""

    for line in resp.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data: "):
            continue
        try:
            event = json.loads(line[6:])
        except json.JSONDecodeError:
            continue

        etype = event.get("type", "")

        if etype == "transcript.text.delta":
            full_text += event.get("delta", "")

        elif etype == "transcript.text.done":
            full_text = event.get("text", full_text)
            break

        elif etype == "error":
            sys.exit(f"[L2] SSE error: {event.get('message')}")

    return full_text


def main() -> None:
    if len(sys.argv) != 2:
        print("Usage: python scripts/2_transcribe.py <bv_id>")
        sys.exit(1)

    bv_id = sys.argv[1]
    work = PENDING / bv_id

    src = None
    for ext in ("m4a", "mp3", "webm", "opus", "ogg", "mp4"):
        candidate = work / f"source.{ext}"
        if candidate.exists():
            src = candidate
            break
    if src is None:
        print(f"[L2] No source audio in {work}. Run L1 first.")
        sys.exit(1)

    api_key = get_api_key()
    total_duration = get_duration(src)
    print(f"[L2] Source: {src.name} ({total_duration/60:.1f} min)")

    n_chunks = max(1, math.ceil(total_duration / CHUNK_SECONDS))
    print(f"[L2] Splitting into {n_chunks} chunks (max {CHUNK_SECONDS//60} min each)")

    all_texts = []
    total_asr_dur = 0.0

    for i in range(n_chunks):
        start = i * CHUNK_SECONDS
        actual_dur = min(CHUNK_SECONDS, total_duration - start)
        print(f"\n[L2] Chunk {i+1}/{n_chunks}: {start/60:.1f}-{(start+actual_dur)/60:.1f} min")

        chunk_path = work / f"_chunk_{i:03d}.mp3"
        if not chunk_path.exists():
            encode_chunk(src, chunk_path, start, actual_dur)

        text = transcribe_sse(api_key, chunk_path)
        print(f"[L2]   got {len(text)} chars")

        all_texts.append(text)
        total_asr_dur += actual_dur
        chunk_path.unlink()

    full_text = "".join(all_texts)
    (work / "raw_transcript.txt").write_text(full_text, encoding="utf-8")

    print("\n[L2] Done.")
    print(f"[L2]   total audio : {total_duration/60:.1f} min")
    print(f"[L2]   chunks      : {n_chunks}")
    print(f"[L2]   transcript  -> {work / 'raw_transcript.txt'}")


if __name__ == "__main__":
    main()
