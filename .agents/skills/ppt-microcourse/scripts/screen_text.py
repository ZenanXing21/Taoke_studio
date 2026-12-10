"""Prepare and check screen-only SRT text without changing the narration source."""

from __future__ import annotations

import argparse
import re
import unicodedata
from pathlib import Path


TIMECODE = re.compile(r"^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}$")
CLOSERS = set('”’"』」）】]')
ALLOWED_END_PUNCT = set("？?")


def strip_terminal_punctuation(text: str) -> str:
    body = text.rstrip()
    # A comma or period may follow a closing quote: remove it before collecting
    # the quote so the paired quote remains visible on screen.
    while body and unicodedata.category(body[-1]).startswith("P") and body[-1] not in CLOSERS | ALLOWED_END_PUNCT:
        body = body[:-1].rstrip()
    closers = ""
    while body and body[-1] in CLOSERS:
        closers = body[-1] + closers
        body = body[:-1].rstrip()
    while body and unicodedata.category(body[-1]).startswith("P") and body[-1] not in ALLOWED_END_PUNCT:
        body = body[:-1].rstrip()
    return body + closers


def subtitle_lines(srt: str):
    for number, line in enumerate(srt.splitlines(), 1):
        if line.strip() and not line.strip().isdigit() and not TIMECODE.fullmatch(line.strip()):
            yield number, line


def sanitize_srt(srt: str) -> str:
    text_line_numbers = {number for number, _ in subtitle_lines(srt)}
    return "\n".join(
        strip_terminal_punctuation(line) if i in text_line_numbers else line
        for i, line in enumerate(srt.splitlines(), 1)
    ) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["sanitize", "check"])
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path, nargs="?")
    args = parser.parse_args()
    source = args.source.read_text(encoding="utf-8-sig")
    if args.mode == "sanitize":
        if args.destination is None or args.destination.resolve() == args.source.resolve():
            parser.error("Provide a different destination; keep the original SRT")
        output = sanitize_srt(source)
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        args.destination.write_text(output, encoding="utf-8")
        print(args.destination)
    else:
        bad = [(n, line) for n, line in subtitle_lines(source) if strip_terminal_punctuation(line) != line.rstrip()]
        for n, line in bad:
            print(f"line {n}: {line}")
        if bad:
            raise SystemExit(1)
        print("Screen-text endings OK")


if __name__ == "__main__":
    main()
