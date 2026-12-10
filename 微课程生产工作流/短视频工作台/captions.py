"""Build editable subtitle drafts from a confirmed script and measured audio pauses."""
import re
import subprocess
from bisect import bisect_right

import model as m


PHRASE_BREAK = re.compile(r"\n+|(?<=[。！？；，])(?=[^。！？；，])|(?<=[.!?;,])\s+")
TEXT_UNITS = re.compile(r"[A-Za-z0-9_]+(?:[.'-][A-Za-z0-9_]+)*|\s+|.")
SPOKEN_UNITS = re.compile(r"[A-Za-z]+|[0-9]+|[^\W\d_]")
SILENCE_EVENT = re.compile(r"silence_(start|end):\s*(-?\d+(?:\.\d+)?(?:e[+-]?\d+)?)")
CAPTION_LENGTH = 42


def split_script(script, length=CAPTION_LENGTH):
    parts = []
    for phrase in PHRASE_BREAK.split(script.strip()):
        line = ""
        for token in TEXT_UNITS.findall(phrase.strip()):
            # Keep code and English terms together. Only very long unbroken
            # strings need a hard break to fit the subtitle text field.
            for start in range(0, len(token), 120):
                piece = token[start:start + 120]
                if line and len(line.rstrip()) + len(piece) > length and piece.strip() and any(
                        char.isalnum() for char in piece):
                    parts.append(line.strip())
                    line = ""
                line += piece
        if line.strip():
            if parts and not SPOKEN_UNITS.search(line):
                parts[-1] += line.strip()
            else:
                parts.append(line.strip())
    return parts


def speech_units(text):
    units = SPOKEN_UNITS.findall(text)
    return max(1, sum(max(1, len(unit) * .45) if unit.isascii() and unit.isalpha() else len(unit)
                      for unit in units))


def audio_pauses(path, seconds):
    args = [m.ff("ffmpeg"), "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
            "-af", "silencedetect=noise=-38dB:d=0.115", "-f", "null", "-"]
    try:
        probe = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace",
                               check=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("无法分析当前配音，请确认音频能正常播放") from exc
    total = round(seconds * 1000)
    pauses, start = [], None
    for kind, stamp in SILENCE_EVENT.findall(probe.stderr):
        point = min(total, max(0, round(float(stamp) * 1000)))
        if kind == "start":
            start = point
        elif start is not None and point > start:
            if pauses and start - pauses[-1][1] <= 25:
                start = pauses.pop()[0]
            pauses.append((start, point))
            start = None
    return pauses


def align_script(script, seconds, pauses, *, length=CAPTION_LENGTH):
    parts = split_script(script, length)
    if not parts or not SPOKEN_UNITS.search(script):
        raise ValueError("请先确认一份用于配音的口播稿")
    total = round(seconds * 1000)
    left, right = 0, total
    if pauses and pauses[0][0] <= 35:
        left = pauses[0][1]
    if pauses and pauses[-1][1] >= total - 50:
        right = pauses[-1][0]
    if right - left < max(70, len(parts) * 25):
        raise ValueError("配音中可用的声音过短，无法放置这份字幕")

    gaps = [(begin, end) for begin, end in pauses if left < begin < end < right]
    spoken_at, removed = [], [0]
    for begin, end in gaps:
        spoken_at.append(begin - left - removed[-1])
        removed.append(removed[-1] + end - begin)
    spoken_duration = right - left - removed[-1]
    weights = [speech_units(part) for part in parts]
    weight_total = sum(weights)
    minimum = min(400, (right - left) // (2 * len(parts)))
    clock, used, cues = left, 0, []
    for pos, text in enumerate(parts[:-1]):
        used += weights[pos]
        voiced_target = round(spoken_duration * used / weight_total)
        target = left + voiced_target + removed[bisect_right(spoken_at, voiced_target)]
        earliest = clock + minimum
        latest = right - (len(parts) - pos - 1) * minimum
        window = min(850, max(280, round(spoken_duration * min(weights[pos:pos + 2]) / weight_total * .42)))
        nearby = [(abs(mark - voiced_target), begin, end)
                  for mark, (begin, end) in zip(spoken_at, gaps)
                  if earliest <= begin < end <= latest and abs(mark - voiced_target) <= window]
        if nearby:
            _, begin, end = min(nearby)
            padding = min(40, (end - begin) // 3)
            finish, next_start = begin + padding, end - padding
        else:
            finish = next_start = min(latest, max(earliest, target))
        cues.append({"start": clock / 1000, "end": finish / 1000, "text": text})
        clock = next_start
    cues.append({"start": clock / 1000, "end": right / 1000, "text": parts[-1]})
    return cues


def from_narration(script, audio):
    seconds = audio["seconds"]
    if seconds <= 0:
        raise ValueError("请使用可以读取时长的配音")
    return align_script(script, seconds, audio_pauses(audio["path"], seconds))


def compact_recognition(cues, audio):
    """Split long ASR results within their original time ranges."""
    if all(len(cue["text"]) <= CAPTION_LENGTH for cue in cues):
        return cues
    try:
        pauses = audio_pauses(audio["path"], audio["seconds"])
    except ValueError:
        pauses = []
    result = []
    for cue in cues:
        if len(cue["text"]) <= CAPTION_LENGTH:
            result.append(cue)
            continue
        start, end = round(cue["start"] * 1000), round(cue["end"] * 1000)
        local = [(a - start, b - start) for a, b in pauses if start < a < b < end]
        try:
            parts = align_script(cue["text"], (end - start) / 1000, local, length=34)
        except ValueError:
            result.append(cue)
            continue
        for part in parts:
            item = {**part, "start":round(cue["start"] + part["start"],3),
                    "end":round(cue["start"] + part["end"],3)}
            if words := m.words_in_cue(cue.get("words"), item["start"], item["end"]):
                item["words"] = words
            result.append(item)
    return result


def srt_text(cues):
    def timecode(seconds):
        minutes, remainder = divmod(round(seconds * 1000), 60_000)
        hours, minutes = divmod(minutes, 60)
        seconds, millis = divmod(remainder, 1000)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"

    return "\n\n".join(
        f"{i}\n{timecode(cue['start'])} --> {timecode(cue['end'])}\n{cue['text']}"
        for i, cue in enumerate(cues, 1)
    ) + "\n"
