#!/usr/bin/env python3
"""
Layer 5: TTS narration via Azure Cognitive Services Speech SDK.

Reads the translated script and synthesizes narration.mp3, collecting
word-level timestamps and preserving punctuation for the subtitle stage.

Key read from env: AZURE_SPEECH_KEY
Region: eastasia (override with AZURE_SPEECH_REGION).

Output:
    narration.mp3
    word_timestamps.json   (list of {word, start_sec, end_sec}; punctuation is
                            attached to the relevant word)
"""
import argparse
import html
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path


# ============================================================================
# Heartbeat
# ============================================================================

class _Heartbeat:
    def __init__(self, label: str, interval: int = 30):
        self.label = label
        self.interval = interval
        self._stop = threading.Event()
        self._t0 = time.time()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.wait(self.interval):
            elapsed = int(time.time() - self._t0)
            print(f"  ... [{self.label}] {elapsed}s", flush=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *args):
        self._stop.set()
        self._thread.join(timeout=1)
        elapsed = int(time.time() - self._t0)
        print(f"  [{self.label}] done in {elapsed}s", flush=True)


# ============================================================================
# Config
# ============================================================================

DEFAULT_VOICE = "en-US-AvaMultilingualNeural"
SYSTEM_VOICE = "en-US-AndrewNeural"
DEFAULT_RATE = "-25%"
DEFAULT_REGION = "eastasia"
SYNTHESIS_ATTEMPTS = 3
# The edit stages preserve these labels for the subtitle track. Their brackets
# are metadata, not speech content, so they are voiced separately and their
# markers are stripped from the synthesized audio.
TAGGED_BLOCK_RE = re.compile(r"\[(System|Alert|Broadcast):.*?\]", re.DOTALL)
SYSTEM_BLOCK_RE = TAGGED_BLOCK_RE

# Azure Speech caps a single synthesis at ~10 min of audio. Chunk by words to
# stay well under it; ~300 words is about 2 min at 150 wpm.
CHUNK_WORDS = 300


# ============================================================================
# Chunking
# ============================================================================

def chunk_by_words(text: str, max_words: int = CHUNK_WORDS) -> list[str]:
    """Split at sentence boundaries without ever splitting a system block."""
    units = []
    cursor = 0
    for match in SYSTEM_BLOCK_RE.finditer(text):
        plain = text[cursor:match.start()]
        units.extend(re.split(r'(?<=[.!?])\s+', plain.strip()) if plain.strip() else [])
        units.append(match.group(0))
        cursor = match.end()
    plain = text[cursor:]
    units.extend(re.split(r'(?<=[.!?])\s+', plain.strip()) if plain.strip() else [])

    chunks = []
    buf = []
    buf_words = 0
    for unit in units:
        n = len(unit.split())
        if buf_words + n > max_words and buf:
            chunks.append(" ".join(buf))
            buf = []
            buf_words = 0
        buf.append(unit)
        buf_words += n
    if buf:
        chunks.append(" ".join(buf))
    return chunks


def build_ssml(
    text: str,
    default_voice: str = DEFAULT_VOICE,
    rate: str = DEFAULT_RATE,
) -> str:
    """Build SSML, voicing tagged blocks separately and omitting their markers."""
    def voice_fragment(voice: str, content: str) -> str:
        return (
            f'<voice name="{html.escape(voice, quote=True)}">'
            f'<prosody rate="{html.escape(rate, quote=True)}">'
            f"{html.escape(content)}</prosody></voice>"
        )

    parts = []
    cursor = 0
    for match in SYSTEM_BLOCK_RE.finditer(text):
        before = text[cursor:match.start()]
        if before:
            parts.append(voice_fragment(default_voice, before))
        tag = match.group(1)
        message_start = match.start(1) + len(tag) + 1
        tagged_text = text[message_start:match.end() - 1].strip()
        parts.append(voice_fragment(SYSTEM_VOICE, tagged_text))
        cursor = match.end()
    if cursor < len(text):
        parts.append(voice_fragment(default_voice, text[cursor:]))
    body = "".join(parts)
    return (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
        f'xml:lang="en-US">{body}</speak>'
    )


def restore_system_markers(words: list[dict], source_text: str) -> list[dict]:
    """Keep tagged delimiters in subtitle text without sending them to speech."""
    token_re = re.compile(r"[A-Za-z0-9]+(?:['\u2019-][A-Za-z0-9]+)*")
    word_tokens = []
    for i, item in enumerate(words):
        word_tokens.extend((token.group(0).casefold(), i) for token in token_re.finditer(item["word"]))

    source_tokens = [m.group(0).casefold() for m in token_re.finditer(
        SYSTEM_BLOCK_RE.sub(lambda m: m.group(0)[m.group(0).find(":") + 1:-1], source_text)
    )]
    system_ranges = []
    system_tags = []
    cursor = 0
    token_offset = 0
    for match in SYSTEM_BLOCK_RE.finditer(source_text):
        before = source_text[cursor:match.start()]
        token_offset += len(token_re.findall(before))
        start = token_offset
        message = match.group(0)[match.group(0).find(":") + 1:-1]
        count = len(token_re.findall(message))
        if count:
            system_ranges.append((start, start + count))
            system_tags.append(match.group(1))
        token_offset += count
        cursor = match.end()

    # Match lexical tokens in order; Azure word boundaries normally correspond
    # one-to-one with these tokens, including contractions.
    if len(word_tokens) != len(source_tokens):
        return words
    for (start, end), tag in zip(system_ranges, system_tags):
        first_word = word_tokens[start][1]
        last_word = word_tokens[end - 1][1]
        words[first_word]["word"] = f"[{tag}: " + words[first_word]["word"]
        words[last_word]["word"] += "]"
    return words


def ffprobe_duration(path: Path) -> float:
    """Return the decoded duration of an audio file in seconds."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(result.stdout.strip())


def concat_audio_chunks(chunk_files: list[Path], output_path: Path) -> None:
    """Concatenate PCM chunks and encode the result once.

    Encoding every chunk as MP3 and then stream-copying them together adds
    encoder padding at every boundary. That padding is not present in Azure's
    word-boundary timestamps and causes subtitles to drift progressively.
    """
    concat_list = output_path.parent / "_concat_list.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in chunk_files),
        encoding="utf-8",
    )
    try:
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(concat_list),
                "-c:a", "libmp3lame",
                "-ar", "16000",
                "-ac", "1",
                "-b:a", "128k",
                str(output_path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, file=sys.stderr, end="")
        raise
    finally:
        concat_list.unlink(missing_ok=True)


# ============================================================================
# TTS
# ============================================================================

def synthesize_chunk(
    speech_config,
    text: str,
    out_path: Path,
    ssml_rate: str = DEFAULT_RATE,
) -> list[dict]:
    """Synthesize one chunk and return word/punctuation boundary events."""
    import azure.cognitiveservices.speech as speechsdk

    audio_config = speechsdk.audio.AudioOutputConfig(filename=str(out_path))
    synthesizer = speechsdk.SpeechSynthesizer(
        speech_config=speech_config,
        audio_config=audio_config,
    )

    events = []

    def on_word_boundary(evt):
        # evt.audio_offset is in 100-nanosecond ticks; Azure adds a small
        # front offset, matched here as in the official sample.
        if evt.boundary_type == speechsdk.SpeechSynthesisBoundaryType.Word:
            event_kind = "word"
        else:
            boundary_name = getattr(evt.boundary_type, "name", str(evt.boundary_type))
            boundary_name = boundary_name.rsplit(".", 1)[-1].lower()
            if boundary_name != "punctuation" or not evt.text:
                return
            event_kind = "punctuation"
        offset_sec = (evt.audio_offset + 5000) / 10_000_000
        if evt.duration:
            duration_sec = (
                evt.duration.total_seconds()
                if hasattr(evt.duration, "total_seconds")
                else evt.duration / 10_000_000
            )
        else:
            duration_sec = 0
        events.append({
            "kind": event_kind,
            "text": evt.text,
            "start_sec": round(offset_sec, 3),
            "end_sec": round(offset_sec + duration_sec, 3),
        })

    synthesizer.synthesis_word_boundary.connect(on_word_boundary)

    with _Heartbeat("azure-tts", interval=30):
        result = synthesizer.speak_ssml_async(build_ssml(text, rate=ssml_rate)).get()

    if result.reason == speechsdk.ResultReason.Canceled:
        details = result.cancellation_details
        print(f"  [ERROR] synthesis canceled: {details.reason}")
        if details.reason == speechsdk.CancellationReason.Error:
            print(f"  [ERROR] details: {details.error_details}")
        raise RuntimeError(f"Azure synthesis canceled: {details.error_details}")

    if result.reason != speechsdk.ResultReason.SynthesizingAudioCompleted:
        print(f"  [ERROR] unexpected synthesis result: {result.reason}")
        raise RuntimeError(f"Unexpected Azure synthesis result: {result.reason}")
    return events


def synthesize_chunk_with_retries(
    speech_config, text: str, out_path: Path,
    attempts: int = SYNTHESIS_ATTEMPTS,
    ssml_rate: str = DEFAULT_RATE,
) -> list[dict]:
    """Retry transient Azure failures without abandoning the whole run."""
    for attempt in range(1, attempts + 1):
        try:
            return synthesize_chunk(speech_config, text, out_path, ssml_rate=ssml_rate)
        except RuntimeError as exc:
            out_path.unlink(missing_ok=True)
            if attempt == attempts:
                raise
            print(f"  [retry] chunk synthesis failed ({attempt}/{attempts}): {exc}")
            time.sleep(attempt * 2)
    raise RuntimeError("Azure synthesis retries exhausted")


def attach_punctuation(events: list[dict]) -> list[dict]:
    """Attach punctuation events to the preceding word for subtitle output."""
    words = []
    prefix = ""

    for event in events:
        if event["kind"] == "punctuation":
            if words:
                words[-1]["word"] += event["text"]
            else:
                prefix += event["text"]
            continue

        if event["kind"] != "word":
            continue

        words.append({
            "word": prefix + event["text"],
            "start_sec": event["start_sec"],
            "end_sec": event["end_sec"],
        })
        prefix = ""

    if prefix and words:
        words[-1]["word"] += prefix
    return words


# ============================================================================
# Main
# ============================================================================

def main():
    ap = argparse.ArgumentParser(
        description="L5: synthesize english_script.txt into narration.mp3 via Azure TTS.",
    )
    ap.add_argument(
        "input",
        type=Path,
        help="L4 output file, e.g. pending/<bv_id>/english_script.txt",
    )
    ap.add_argument(
        "-o", "--output-dir",
        type=Path,
        default=None,
        help="Output directory (default: same dir as input file).",
    )
    ap.add_argument(
        "--voice",
        type=str,
        default=DEFAULT_VOICE,
        help=f"Azure voice name (default: {DEFAULT_VOICE}).",
    )
    ap.add_argument(
        "--rate",
        type=str,
        default=DEFAULT_RATE,
        help=f"SSML prosody rate (default: {DEFAULT_RATE.replace('%', '%%')}).",
    )
    args = ap.parse_args()

    if not args.input.exists():
        sys.exit(f"ERROR: input not found: {args.input}")

    key = os.getenv("AZURE_SPEECH_KEY")
    if not key:
        sys.exit("ERROR: AZURE_SPEECH_KEY not set.")
    region = os.getenv("AZURE_SPEECH_REGION", DEFAULT_REGION)

    text = args.input.read_text(encoding="utf-8")
    total_words = len(text.split())
    print(f"[L5] input file : {args.input}")
    print(f"[L5] text words : {total_words}")
    print(f"[L5] voice      : {args.voice}")
    print(f"[L5] rate       : {args.rate}")
    print(f"[L5] region     : {region}")

    chunks = chunk_by_words(text)
    print(f"[L5] chunks     : {len(chunks)} (~{CHUNK_WORDS} words each)")

    out_dir = args.output_dir or args.input.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    import azure.cognitiveservices.speech as speechsdk
    speech_config = speechsdk.SpeechConfig(subscription=key, region=region)
    speech_config.speech_synthesis_voice_name = args.voice
    # Keep each temporary chunk as PCM. Encoding each chunk as MP3 and then
    # stream-copying them introduces encoder padding at every chunk boundary,
    # while Azure's word timestamps do not include that padding.
    speech_config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Riff16Khz16BitMonoPcm
    )
    # Word boundaries must be explicitly requested for synthesis events.
    speech_config.set_property(
        speechsdk.PropertyId.SpeechServiceResponse_RequestWordBoundary,
        "true",
    )
    for property_name in (
        "SpeechServiceResponse_RequestPunctuationBoundary",
        "SpeechServiceResponse_RequestSentenceBoundary",
    ):
        property_id = getattr(speechsdk.PropertyId, property_name, None)
        if property_id is not None:
            speech_config.set_property(property_id, "true")
    speech_config.request_word_level_timestamps()

    chunk_files = []
    all_words = []
    time_offset = 0.0  # cumulative offset across chunks

    for i, chunk in enumerate(chunks, 1):
        chunk_path = out_dir / f"_chunk_{i:03d}.wav"
        print(f"[L5] chunk {i}/{len(chunks)} ({len(chunk.split())} words) ...", flush=True)
        t0 = time.time()
        events = synthesize_chunk_with_retries(
            speech_config, chunk, chunk_path, ssml_rate=args.rate,
        )
        words = attach_punctuation(events)
        words = restore_system_markers(words, chunk)
        elapsed = time.time() - t0

        for w in words:
            all_words.append({
                "word": w["word"],
                "start_sec": round(w["start_sec"] + time_offset, 3),
                "end_sec": round(w["end_sec"] + time_offset, 3),
            })

        # Advance by the actual PCM duration. The last word's end timestamp
        # excludes trailing silence and cannot be used as the chunk boundary.
        chunk_duration = ffprobe_duration(chunk_path)
        time_offset += chunk_duration

        chunk_files.append(chunk_path)
        print(f"     done in {elapsed:.1f}s, audio ~{chunk_duration:.1f}s, "
              f"total ~{time_offset:.1f}s")

    narration_path = out_dir / "narration.mp3"
    print(f"[L5] concatenating {len(chunk_files)} chunks -> {narration_path.name} ...")
    concat_audio_chunks(chunk_files, narration_path)

    ts_path = out_dir / "word_timestamps.json"
    ts_path.write_text(
        json.dumps(all_words, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    for p in chunk_files:
        p.unlink(missing_ok=True)

    print(f"\n[done] -> {narration_path}")
    print(f"       -> {ts_path}")
    print(f"       duration ~{time_offset:.1f}s ({time_offset/60:.1f} min)")
    print(f"       {len(all_words)} word timestamps")


if __name__ == "__main__":
    main()
