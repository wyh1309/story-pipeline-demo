#!/usr/bin/env python3
"""Run the story pipeline through subtitle generation.

Stages: L1 fetch -> L2 transcribe -> L3 Chinese edit -> L4 translate
-> L5 TTS -> L6 SRT generation.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
PENDING = ROOT / "pending"
STAGES = (1, 2, 3, 4, 5, 6)
BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")


def extract_bv_id(value: str) -> str:
    match = BV_RE.search(value)
    if not match:
        raise ValueError(f"Cannot extract BV id from: {value}")
    return match.group(0)


def run_stage(number: int, command: list[str], dry_run: bool = False) -> None:
    print(f"\n[PIPELINE] L{number}: {' '.join(command)}", flush=True)
    if not dry_run:
        subprocess.run(command, cwd=ROOT, check=True)


def require_clean_l4_audit(bv_id: str) -> None:
    audit_path = PENDING / bv_id / "l4_audit.json"
    try:
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(
            f"[PIPELINE] WARNING: L4 audit result is unavailable for {bv_id}: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(1)

    status = audit.get("status")
    if status != "clean":
        print(
            f"[PIPELINE] WARNING: L4 audit status for {bv_id} is {status!r}, not 'clean'. "
            "Stopping before L5.",
            file=sys.stderr,
        )
        raise SystemExit(1)


def build_commands(args: argparse.Namespace, bv_id: str) -> dict[int, list[str]]:
    work = PENDING / bv_id
    python = sys.executable

    commands = {
        1: [python, str(SCRIPTS / "1_fetch_bilibili.py"), args.source],
        2: [python, str(SCRIPTS / "2_transcribe.py"), bv_id],
        3: [
            python, str(SCRIPTS / "3_run_chinese_skill.py"),
            str(work / "raw_transcript.txt"), "-o", str(work),
        ],
        4: [
            python, str(SCRIPTS / "4_translate_english.py"),
            str(work / "edited_story.md"), "-o", str(work),
        ],
        5: [
            python, str(SCRIPTS / "5_tts_azure.py"),
            str(work / "english_script.txt"), "-o", str(work),
        ],
        6: [
            python, str(SCRIPTS / "6_compose.py"), str(work),
        ],
    }

    if args.force:
        commands[1].append("--force")
    if args.l3_model:
        commands[3].extend(["-m", args.l3_model])
    if args.fresh_name_map:
        commands[3].append("--fresh-name-map")
    if args.l4_model:
        commands[4].extend(["-m", args.l4_model])
    if args.think:
        commands[4].append("--think")
    if args.no_audit:
        commands[4].append("--no-audit")
    if args.audit_only:
        commands[4].append("--audit-only")
    if args.audit_model:
        commands[4].extend(["--audit-model", args.audit_model])
    if args.audit_max_tokens is not None:
        commands[4].extend(["--audit-max-tokens", str(args.audit_max_tokens)])
    if args.voice:
        commands[5].extend(["--voice", args.voice])
    return commands


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the story pipeline through subtitle generation.",
    )
    parser.add_argument("source", help="Bilibili BV id or URL")
    parser.add_argument(
        "--force", action="store_true",
        help="Pass --force to L1 and ignore duration/play-count filters.",
    )
    parser.add_argument(
        "--from-stage", type=int, choices=STAGES, default=1,
        help="Resume from this implemented stage (default: 1).",
    )
    parser.add_argument(
        "--stop-after", type=int, choices=STAGES, default=6,
        help="Stop after this implemented stage (default: 6).",
    )
    parser.add_argument("--l3-model", default=None, help="Override the L3 model.")
    parser.add_argument("--l4-model", default=None, help="Override the L4 model.")
    parser.add_argument(
        "--fresh-name-map", action="store_true",
        help="Force L3 to generate a new name mapping.",
    )
    parser.add_argument(
        "--audit-model", default=None,
        help="Override the L4 audit model.",
    )
    parser.add_argument(
        "--audit-max-tokens", type=int, default=None,
        help="Override the L4 audit token budget.",
    )
    parser.add_argument(
        "--no-audit", action="store_true",
        help="Skip the L4 source, name, and pronoun audit.",
    )
    parser.add_argument(
        "--audit-only", action="store_true",
        help="Run only the L4 audit against the existing English output.",
    )
    think_group = parser.add_mutually_exclusive_group()
    think_group.add_argument(
        "--think", dest="think", action="store_true",
        help="Enable L4 low-effort thinking mode.",
    )
    think_group.add_argument(
        "--no-think", dest="think", action="store_false",
        help="Disable L4 thinking mode (default).",
    )
    parser.set_defaults(think=False)
    parser.add_argument("--voice", default=None, help="Override the Azure TTS voice.")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print commands without running the stages.",
    )
    args = parser.parse_args()

    if args.audit_only:
        args.from_stage = 4
        args.stop_after = 4

    if STAGES.index(args.from_stage) > STAGES.index(args.stop_after):
        parser.error("--from-stage must not come after --stop-after")

    try:
        bv_id = extract_bv_id(args.source)
    except ValueError as exc:
        parser.error(str(exc))

    commands = build_commands(args, bv_id)
    first = STAGES.index(args.from_stage)
    last = STAGES.index(args.stop_after)
    selected = STAGES[first:last + 1]

    print(f"[PIPELINE] BV id: {bv_id}")
    print(f"[PIPELINE] Work dir: {PENDING / bv_id}")
    print("[PIPELINE] L6 generates subtitles.srt only; no video is rendered.")

    try:
        for number in selected:
            run_stage(number, commands[number], dry_run=args.dry_run)
            if number == 4 and not args.dry_run:
                require_clean_l4_audit(bv_id)
    except subprocess.CalledProcessError as exc:
        print(
            f"\n[PIPELINE] L{number} failed with exit code {exc.returncode}.",
            file=sys.stderr,
        )
        sys.exit(exc.returncode or 1)

    if not args.dry_run:
        print(f"\n[PIPELINE] Completed through L{args.stop_after}: {PENDING / bv_id}")


if __name__ == "__main__":
    main()
