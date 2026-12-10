#!/usr/bin/env python3
"""Small local capture/verification helpers. No GUI automation or TTS calls."""
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = Path(__file__).resolve().parent

def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)

def tool(value):
    found = shutil.which(value)
    if not found:
        raise ValueError(f"executable not found: {value}")
    return found

def positive(value):
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return result

def preflight(a):
    checks = {"platform": platform.system(), "ffmpeg": shutil.which(a.ffmpeg),
              "ffprobe": shutil.which(a.ffprobe), "clang": shutil.which("clang")}
    if a.pptx:
        p = Path(a.pptx)
        checks["pptx_exists"] = p.is_file()
        try:
            with zipfile.ZipFile(p) as z:
                checks["pptx_package_valid"] = "ppt/presentation.xml" in z.namelist() and z.testzip() is None
        except (OSError, zipfile.BadZipFile):
            checks["pptx_package_valid"] = False
    checks["ok"] = (checks["platform"] == "Darwin" and all(checks[k] for k in ("ffmpeg", "ffprobe", "clang"))
                    and checks.get("pptx_package_valid", True))
    checks["not_checked"] = ["screen_capture_permission", "active_slideshow", "voice", "timing"]
    emit(checks)
    return 0 if checks["ok"] else 2

def build(a):
    if platform.system() != "Darwin":
        raise ValueError("native capture requires macOS")
    dest = Path(a.output_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("record_window", "list_windows"):
        command = [tool("clang"), "-fobjc-arc", "-framework", "AppKit", "-framework", "Foundation",
                   "-framework", "ScreenCaptureKit", "-framework", "AVFoundation", "-framework", "CoreMedia",
                   "-framework", "CoreVideo", str(HERE / f"{name}.m"), "-o", str(dest / name)]
        proc = subprocess.run(command, capture_output=True, text=True, timeout=120)
        if proc.returncode:
            raise ValueError(proc.stderr[-1600:])
    emit({"ok": True, "tools_dir": str(dest), "capture_tested": False})
    return 0

def windows(a):
    proc = subprocess.run([str(Path(a.tools_dir).resolve() / "list_windows")], capture_output=True, text=True, timeout=20)
    if proc.returncode:
        raise ValueError(proc.stderr[-1600:])
    emit({"windows": json.loads(proc.stdout), "select_from_current_slideshow": True})
    return 0

def check_attempt_policy(count, limit, retry_reason, policy_reason):
    if limit < 0:
        raise ValueError("max-attempts must be nonnegative; 0 means no count limit")
    if limit != 2 and not (policy_reason or "").strip():
        raise ValueError("custom attempt limit requires --attempt-policy-reason")
    if limit and count >= limit:
        raise ValueError("attempt limit reached; inspect diagnosis and existing user instructions")
    if count and not (retry_reason or "").strip():
        raise ValueError("a retry requires --retry-reason explaining the diagnosis/correction")


def record(a):
    if platform.system() != "Darwin":
        raise ValueError("native capture requires macOS")
    if a.window_id <= 0:
        raise ValueError("window-id must be observed and positive")
    if a.preflight and a.seconds > 10:
        raise ValueError("preflight may not exceed 10 seconds")
    binary = Path(a.tools_dir).resolve() / "record_window"
    if not binary.is_file():
        raise ValueError("build the native recorder first")
    out = Path(a.output).resolve()
    if out.exists():
        raise ValueError("output already exists; use a new output name")
    out.parent.mkdir(parents=True, exist_ok=True)
    run = Path(a.run_dir).resolve()
    run.mkdir(parents=True, exist_ok=True)
    # Hold both locks throughout capture. No overlapping captures via this helper.
    global_lock = Path(tempfile.gettempdir()) / f"ppt-microcourse-{os.getuid()}.lock"
    with global_lock.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another microcourse capture is running")
        state_path = run / "attempts.json"
        state = json.loads(state_path.read_text()) if state_path.exists() else {"attempts": []}
        kind = "preflight" if a.preflight else "formal"
        count = sum(x["kind"] == kind for x in state["attempts"])
        check_attempt_policy(count, a.max_attempts, a.retry_reason, a.attempt_policy_reason)
        entry = {"kind": kind, "number": count + 1, "window_id": a.window_id, "seconds": a.seconds,
                 "output": str(out), "retry_reason": a.retry_reason, "max_attempts": a.max_attempts,
                 "attempt_policy_reason": a.attempt_policy_reason, "status": "running", "started_unix": time.time()}
        log = run / f"{kind}-{count + 1}.log"
        entry["log"] = str(log)
        state["attempts"].append(entry)
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        emit({"status": "recording", "kind": kind, "attempt": count + 1, "seconds": a.seconds, "log": str(log)})
        code = 2
        try:
            with log.open("w") as f:
                proc = subprocess.run([str(binary), str(a.window_id), str(a.seconds), str(out)],
                                      stdout=f, stderr=subprocess.STDOUT, timeout=a.seconds + 45)
            code = proc.returncode
        except (subprocess.TimeoutExpired, OSError, KeyboardInterrupt) as e:
            entry["error"] = type(e).__name__
            code = 3
        entry.update(status="captured_needs_review" if code == 0 else "failed_partial_possible", returncode=code,
                     ended_unix=time.time())
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        emit({"ok": code == 0, "status": entry["status"], "output": str(out), "log": str(log),
              "attempt": count + 1, "needs_content_and_duration_verification": True})
        return 0 if code == 0 else 2

def verify(a):
    src = Path(a.input).resolve()
    report = Path(a.report).resolve()
    if report == src:
        raise ValueError("report must not overwrite input")
    report.parent.mkdir(parents=True, exist_ok=True)
    probe = subprocess.run([tool(a.ffprobe), "-v", "error", "-show_format", "-show_streams", "-of", "json", str(src)],
                           capture_output=True, text=True, timeout=30)
    if probe.returncode:
        raise ValueError(probe.stderr[-1600:])
    data = json.loads(probe.stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    duration = float(data.get("format", {}).get("duration", 0))
    issues = []
    if not video:
        issues.append("missing_video")
    if not audio:
        issues.append("missing_audio")
    if a.expected_seconds and abs(duration - a.expected_seconds) > a.tolerance:
        issues.append("duration_mismatch")
    log = report.with_suffix(".ffmpeg.log")
    if log == src:
        raise ValueError("log must not overwrite input")
    command = [tool(a.ffmpeg), "-hide_banner", "-nostdin", "-xerror", "-i", str(src),
               "-map", "0:v:0?", "-map", "0:a:0?"]
    if video:
        command += ["-vf", "blackdetect=d=0.5:pix_th=0.10"]
    if audio:
        command += ["-af", "volumedetect"]
    command += ["-f", "null", "-"]
    with log.open("w") as f:
        proc = subprocess.run(command, stdout=f, stderr=subprocess.STDOUT, timeout=max(60, duration * 2))
    if proc.returncode:
        issues.append("decode_failed")
    text = log.read_text(errors="replace")
    match = re.search(r"mean_volume:\s*(-?inf|[-\d.]+) dB", text)
    mean = float(match.group(1)) if match else None
    peak_match = re.search(r"max_volume:\s*(-?inf|[-\d.]+) dB", text)
    peak = float(peak_match.group(1)) if peak_match else None
    if audio and (mean is None or mean < -60):
        issues.append("audio_silent_or_too_quiet")
    black = [dict(zip(("start", "end", "duration"), map(float, row))) for row in
             re.findall(r"black_start:([\d.]+) black_end:([\d.]+) black_duration:([\d.]+)", text)]
    result = {"technical_checks_pass": not issues, "duration_seconds": duration,
              "video": {k: video.get(k) for k in ("codec_name", "width", "height", "avg_frame_rate")} if video else None,
              "audio": {k: audio.get(k) for k in ("codec_name", "sample_rate", "channels", "duration")} if audio else None,
              "mean_dbfs": mean if mean is not None and math.isfinite(mean) else None,
              "peak_dbfs": peak if peak is not None and math.isfinite(peak) else None,
              "issues": issues, "black_intervals": black, "decode_log": str(log),
              "manual_review_required": ["native_animation", "narration_sync", "table_content", "speech_and_pauses", "black_intervals"]}
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    emit({"technical_checks_pass": not issues, "duration": duration, "issues": issues,
          "black_interval_count": len(black), "mean_dbfs": result["mean_dbfs"], "report": str(report),
          "manual_review_required": True})
    return 0 if not issues else 2

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("preflight"); p.add_argument("--pptx"); p.set_defaults(fn=preflight)
    p.add_argument("--ffmpeg", default="ffmpeg"); p.add_argument("--ffprobe", default="ffprobe")
    p = commands.add_parser("build"); p.add_argument("--output-dir", required=True); p.set_defaults(fn=build)
    p = commands.add_parser("windows"); p.add_argument("--tools-dir", required=True); p.set_defaults(fn=windows)
    p = commands.add_parser("record"); p.set_defaults(fn=record)
    p.add_argument("--tools-dir", required=True); p.add_argument("--window-id", type=int, required=True)
    p.add_argument("--seconds", type=positive, required=True); p.add_argument("--output", required=True)
    p.add_argument("--run-dir", required=True); p.add_argument("--preflight", action="store_true")
    p.add_argument("--retry-reason")
    p.add_argument("--max-attempts", type=int, default=2, help="attempt limit per kind; 0 disables count limit")
    p.add_argument("--attempt-policy-reason", help="user direction and diagnosis supporting a changed limit")
    p = commands.add_parser("verify"); p.set_defaults(fn=verify)
    p.add_argument("--input", required=True); p.add_argument("--report", required=True)
    p.add_argument("--ffmpeg", default="ffmpeg"); p.add_argument("--ffprobe", default="ffprobe")
    p.add_argument("--expected-seconds", type=positive); p.add_argument("--tolerance", type=positive, default=0.5)
    a = parser.parse_args()
    try:
        return a.fn(a)
    except (ValueError, OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        emit({"ok": False, "error": str(e)[-1600:]})
        return 2

if __name__ == "__main__":
    sys.exit(main())
