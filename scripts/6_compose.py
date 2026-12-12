#!/usr/bin/env python3
"""Layer 6: build subtitles without rendering a video."""

import argparse
import json
import sys
from pathlib import Path


GROUP_WORDS = 7


def _fmt_ts(sec: float) -> str:
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int((sec - int(sec)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(work: Path) -> Path:
    timestamps_path = work / "word_timestamps.json"
    if not timestamps_path.exists():
        sys.exit(f"ERROR: missing {timestamps_path}")

    words_ts = json.loads(timestamps_path.read_text(encoding="utf-8"))
    lines = []
    for index in range(0, len(words_ts), GROUP_WORDS):
        group = words_ts[index:index + GROUP_WORDS]
        if not group:
            continue
        start = group[0]["start_sec"]
        end = group[-1]["end_sec"]
        if len(group) > 5:
            mid = len(group) // 2
            text = (
                " ".join(item["word"] for item in group[:mid])
                + "\n"
                + " ".join(item["word"] for item in group[mid:])
            )
        else:
            text = " ".join(item["word"] for item in group)
        cue_number = len(lines) + 1
        lines.append(
            f"{cue_number}\n{_fmt_ts(start)} --> {_fmt_ts(end)}\n{text}\n"
        )

    output = work / "subtitles.srt"
    output.write_text("\n".join(lines), encoding="utf-8")
    print(f"[L6] SRT: {len(lines)} cues from {len(words_ts)} words -> {output}")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate subtitles.srt from word_timestamps.json without rendering video.",
    )
    parser.add_argument("work_dir", type=Path, help="Directory containing word_timestamps.json")
    args = parser.parse_args()
    work = args.work_dir.resolve()
    if not work.is_dir():
        parser.error(f"work directory not found: {work}")
    build_srt(work)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
