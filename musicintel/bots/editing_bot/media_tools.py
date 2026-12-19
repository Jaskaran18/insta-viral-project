"""FFmpeg / ffprobe / OpenCV helpers (cross-platform, incl. Windows paths)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from app.core.logging import get_logger

log = get_logger("editing.tools")


class FFmpegError(RuntimeError):
    pass


def ffmpeg_bin() -> str:
    path = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg")
    if not path:
        raise FFmpegError("ffmpeg not found. Install it and/or set FFMPEG_BIN (see README).")
    return path


def ffprobe_bin() -> str:
    path = os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe")
    if not path:
        raise FFmpegError("ffprobe not found. Install it and/or set FFPROBE_BIN.")
    return path


def run_ffmpeg(args: list[str], timeout: int = 900) -> None:
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", *args]
    log.debug("ffmpeg", extra={"cmd": " ".join(cmd)})
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise FFmpegError(proc.stderr.strip()[-2000:] or "ffmpeg failed")


def probe(path: str | Path) -> dict[str, Any]:
    proc = subprocess.run([ffprobe_bin(), "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                           str(path)], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise FFmpegError(proc.stderr.strip() or "ffprobe failed")
    data = json.loads(proc.stdout)
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    a = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    return {"duration": float(data.get("format", {}).get("duration") or v.get("duration") or 0),
            "width": v.get("width"), "height": v.get("height"), "vcodec": v.get("codec_name"),
            "pix_fmt": v.get("pix_fmt"), "fps": v.get("r_frame_rate"),
            "acodec": a.get("codec_name") if a else None, "has_audio": a is not None}


def filter_path(path: str | Path) -> str:
    """Escape a path for use inside an ffmpeg filter argument (Windows-safe)."""
    p = Path(path).resolve().as_posix()
    return p.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def load_audio_mono(path: str | Path, sr: int = 22050, max_seconds: float = 120) -> np.ndarray:
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-t", str(max_seconds), "-i", str(path),
           "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True, timeout=300)
    if proc.returncode != 0:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32)


def detect_beats(samples: np.ndarray, sr: int = 22050, min_gap: float = 0.3) -> list[float]:
    """Simple spectral-flux onset detector -> beat-ish times (seconds)."""
    if samples.size < sr // 2:
        return []
    hop, win = 512, 1024
    n = 1 + (samples.size - win) // hop
    if n < 4:
        return []
    frames = np.lib.stride_tricks.as_strided(samples, shape=(n, win), strides=(samples.strides[0] * hop, samples.strides[0]))
    spec = np.abs(np.fft.rfft(frames * np.hanning(win), axis=1))
    flux = np.maximum(spec[1:] - spec[:-1], 0).sum(axis=1)
    if flux.max() <= 0:
        return []
    flux = flux / flux.max()
    k = 8
    local_mean = np.convolve(flux, np.ones(2 * k + 1) / (2 * k + 1), mode="same")
    threshold = local_mean + 0.1
    times: list[float] = []
    for i in range(1, len(flux) - 1):
        if flux[i] > threshold[i] and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]:
            t = (i + 1) * hop / sr
            if not times or t - times[-1] >= min_gap:
                times.append(round(t, 3))
    return times


def analyse_video_segments(path: str | Path, segment: float = 1.0, max_frames: int = 400) -> list[dict[str, float]]:
    """OpenCV pass: per-segment sharpness (Laplacian variance) and motion, used
    to pick the strongest opening shot and rank cut candidates."""
    import cv2
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return []
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, total // max_frames) if total else 1
    stats: dict[int, dict[str, list[float]]] = {}
    prev = None
    idx = 0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if idx % step == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            gray = cv2.cvtColor(cv2.resize(frame, (180, 320)), cv2.COLOR_BGR2GRAY)
            seg = int((idx / fps) // segment)
            s = stats.setdefault(seg, {"sharp": [], "motion": []})
            s["sharp"].append(float(cv2.Laplacian(gray, cv2.CV_64F).var()))
            if prev is not None:
                s["motion"].append(float(np.mean(cv2.absdiff(gray, prev))))
            prev = gray
        idx += 1
    cap.release()
    out = []
    for seg, s in sorted(stats.items()):
        out.append({"start": seg * segment, "sharpness": float(np.mean(s["sharp"])) if s["sharp"] else 0.0,
                    "motion": float(np.mean(s["motion"])) if s["motion"] else 0.0})
    if out:
        ms = max(o["sharpness"] for o in out) or 1
        mm = max(o["motion"] for o in out) or 1
        for o in out:
            o["score"] = round(0.6 * o["sharpness"] / ms + 0.4 * o["motion"] / mm, 4)
    return out
