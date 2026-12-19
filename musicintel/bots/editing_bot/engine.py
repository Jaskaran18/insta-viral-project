"""AI Video Editing Engine (Module D) — FFmpeg + OpenCV.

Variants (all 1080x1920, 9:16, 30 fps, H.264 High/yuv420p + AAC 48 kHz,
``+faststart`` — Instagram Reels compatible):

A  Emotional cinematic — dark grade, vignette, smooth slow zoom, karaoke
   lyrics with word-by-word highlighting (ASS ``\\kf``).
B  Punjabi attitude  — cuts on detected beats, bold uppercase typography
   that pops on each beat, white flash transitions, high-contrast grade.
C  Viral music edit  — strongest shot first (OpenCV ranking) with a big
   on-screen hook, fast 0.6 s shot changes, ending that loops back into
   the opening frame.

Inputs: our own/authorised videos, authorised audio tracks, lyrics lines,
images. Only process media you have rights to.
"""
from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.jobs import PermanentJobError, register
from app.core.logging import get_logger
from app.models.entities import ContentDraft, EditedVideo, utcnow
from app.models.schemas import EditRequest
from bots.editing_bot import media_tools as mt

log = get_logger("editing")
W, H, FPS = 1080, 1920, 30
BASE = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={FPS},format=yuv420p"
FONT = "DejaVu Sans"  # fontconfig/libass falls back to an installed sans font (Arial on Windows)
VARIANTS = {"A": "Emotional cinematic", "B": "Punjabi attitude", "C": "Viral music edit"}


@dataclass
class Segment:
    path: str
    start: float
    length: float
    image: bool = False


@dataclass
class Plan:
    variant: str
    duration: float
    segments: list[Segment]
    beats: list[float] = field(default_factory=list)
    ass_path: Path | None = None


# ---------------------------------------------------------------------------
# ASS subtitles (lyrics / hooks)
# ---------------------------------------------------------------------------
def _ts(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _clean(text: str) -> str:
    return text.replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def build_ass(variant: str, duration: float, lyrics: list[str], hook: str | None, beats: list[float]) -> str:
    styles = {
        # name, size, primary (highlight), secondary (pre-highlight), bold, alignment, marginV
        "A": ("Lyric", 74, "&H0000D7FF", "&H00FFFFFF", 0, 2, 260),
        "B": ("Bold", 110, "&H00FFFFFF", "&H00FFFFFF", 1, 5, 0),
        "C": ("Lyric", 70, "&H0000F0FF", "&H00FFFFFF", 1, 2, 300),
    }
    name, size, primary, secondary, bold, align, margin_v = styles[variant]
    header = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: {name},{FONT},{size},{primary},{secondary},&H00000000,&H64000000,{bold},0,0,0,100,100,0,0,1,4,2,{align},80,80,{margin_v},1",
        f"Style: Hook,{FONT},92,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,3,6,0,8,70,70,220,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    events: list[str] = []
    if hook:
        hook_end = 2.5 if variant == "C" else 2.0
        anim = r"{\fad(80,200)\t(0,180,\fscx115\fscy115)\t(180,360,\fscx100\fscy100)}" if variant == "C" else r"{\fad(200,300)}"
        events.append(f"Dialogue: 2,{_ts(0)},{_ts(min(hook_end, duration))},Hook,,0,0,0,,{anim}{_clean(hook)}")
    lines = [_clean(l) for l in lyrics if l.strip()]
    if lines:
        start = 2.0 if hook else 0.3
        if variant == "B" and beats:
            # one/two words per beat, uppercase, pop-in
            words = [w.upper() for l in lines for w in l.split()]
            usable = [b for b in beats if b >= start][: len(words)]
            for i, b in enumerate(usable):
                end = usable[i + 1] if i + 1 < len(usable) else min(duration, b + 0.8)
                events.append(f"Dialogue: 1,{_ts(b)},{_ts(end)},{name},,0,0,0,,"
                              r"{\fscx140\fscy140\t(0,120,\fscx100\fscy100)}" + words[i])
        else:
            span = max(0.5, (duration - start - 0.3) / len(lines))
            for i, line in enumerate(lines):
                t0, t1 = start + i * span, start + (i + 1) * span
                words = line.split()
                per = max(1, int(span * 100 * 0.85 / max(1, len(words))))  # centiseconds per word
                text = "".join(f"{{\\kf{per}}}{w} " for w in words).strip()
                fade = r"{\fad(250,250)}"
                events.append(f"Dialogue: 1,{_ts(t0)},{_ts(min(t1, duration))},{name},,0,0,0,,{fade}{text}")
    return "\n".join(header + events) + "\n"


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------
def _ranked_starts(info_dur: float, analysis: list[dict[str, float]], length: float) -> list[float]:
    usable = [a for a in analysis if a["start"] + length <= info_dur + 1e-6]
    if usable:
        return [a["start"] for a in sorted(usable, key=lambda a: -a.get("score", 0))]
    return [0.0]


def plan_variant(variant: str, video: str, src_dur: float, duration: float, *, beats: list[float],
                 analysis: list[dict[str, float]], images: list[str]) -> Plan:
    segs: list[Segment] = []
    if variant == "A":
        t, img_i = 0.0, 0
        while t < duration - 1e-3:
            if images and img_i < len(images) and t > 0 and len(segs) % 2 == 1:
                L = min(3.0, duration - t)
                segs.append(Segment(images[img_i], 0, L, image=True))
                img_i += 1
            else:
                L = min(src_dur, duration - t)
                segs.append(Segment(video, 0.0, L))
            t += L
    elif variant == "B":
        cuts = [0.0] + [b for b in beats if 0.4 <= b < duration - 0.3]
        merged = [cuts[0]]
        for c in cuts[1:]:
            if c - merged[-1] >= 0.4:
                merged.append(c)
        if len(merged) < 3:  # no usable beats -> steady 0.5 s grid (120 bpm)
            merged = [i * 0.5 for i in range(int(duration / 0.5))]
        bounds = merged + [duration]
        starts = _ranked_starts(src_dur, analysis, 0.5) or [0.0]
        for i in range(len(bounds) - 1):
            L = round(bounds[i + 1] - bounds[i], 3)
            if images and i % 5 == 4:
                segs.append(Segment(images[(i // 5) % len(images)], 0, L, image=True))
                continue
            s = starts[i % len(starts)]
            s = min(s, max(0.0, src_dur - L))
            segs.append(Segment(video, s, L))
    else:  # C
        shot = 0.6
        starts = _ranked_starts(src_dur, analysis, shot)
        first = Segment(video, min(starts[0], max(0.0, src_dur - 1.2)), min(1.2, src_dur))
        segs.append(first)
        t, i = first.length, 1
        loop_len = min(0.6, first.length)
        while t < duration - loop_len - 1e-3:
            L = min(shot, duration - loop_len - t)
            if images and i % 4 == 0:
                segs.append(Segment(images[(i // 4) % len(images)], 0, L, image=True))
            else:
                s = starts[i % len(starts)]
                segs.append(Segment(video, min(s, max(0.0, src_dur - L)), L))
            t += L
            i += 1
        # loop-friendly ending: finish on the opening shot so the last frame flows into the first
        segs.append(Segment(video, first.start, loop_len))
    return Plan(variant=variant, duration=round(sum(s.length for s in segs), 3), segments=segs, beats=beats)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def _variant_post(variant: str, duration: float, beats: list[float]) -> str:
    if variant == "A":
        return (f"zoompan=z='min(zoom+0.0007,1.15)':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS},"
                "eq=brightness=-0.06:contrast=1.08:saturation=0.72,vignette=PI/4,"
                f"fade=t=in:st=0:d=0.6,fade=t=out:st={max(0, duration - 0.8):.2f}:d=0.8")
    if variant == "B":
        flashes = "+".join(f"between(t,{b:.3f},{b + 0.06:.3f})" for b in beats[:40] if b < duration)
        flash = f",drawbox=x=0:y=0:w=iw:h=ih:color=white@0.35:t=fill:enable='{flashes}'" if flashes else ""
        return "eq=contrast=1.25:saturation=1.15:brightness=0.02,unsharp=5:5:0.8" + flash
    return "eq=contrast=1.12:saturation=1.25,unsharp=3:3:0.6"


def render_plan(plan: Plan, out_path: Path, *, audio_path: str | None, source_video: str, source_has_audio: bool) -> None:
    args: list[str] = []
    for seg in plan.segments:
        if seg.image:
            args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{seg.length:.3f}", "-i", seg.path]
        else:
            args += ["-ss", f"{seg.start:.3f}", "-t", f"{seg.length:.3f}", "-i", seg.path]
    n = len(plan.segments)
    if audio_path:
        args += ["-stream_loop", "-1", "-t", f"{plan.duration:.3f}", "-i", audio_path]
        audio_in = f"[{n}:a]"
    elif source_has_audio:
        args += ["-stream_loop", "-1", "-t", f"{plan.duration:.3f}", "-i", source_video]
        audio_in = f"[{n}:a]"
    else:
        args += ["-f", "lavfi", "-t", f"{plan.duration:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        audio_in = f"[{n}:a]"

    parts = []
    for i, seg in enumerate(plan.segments):
        chain = BASE
        if seg.image:  # gentle Ken Burns on stills
            frames = max(1, int(seg.length * FPS))
            chain = (f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},"
                     f"zoompan=z='min(zoom+0.0015,1.2)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS},"
                     "setsar=1,format=yuv420p")
        parts.append(f"[{i}:v]{chain},trim=duration={seg.length:.3f},setpts=PTS-STARTPTS[v{i}]")
    concat_in = "".join(f"[v{i}]" for i in range(n))
    parts.append(f"{concat_in}concat=n={n}:v=1:a=0[vc]")
    post = _variant_post(plan.variant, plan.duration, plan.beats)
    subs = f",ass='{mt.filter_path(plan.ass_path)}'" if plan.ass_path else ""
    parts.append(f"[vc]{post}{subs},format=yuv420p[vout]")
    fade_out = 0.25 if plan.variant == "C" else 0.8
    parts.append(f"{audio_in}aresample=48000,aformat=channel_layouts=stereo,atrim=0:{plan.duration:.3f},"
                 f"asetpts=PTS-STARTPTS,apad,afade=t=in:st=0:d=0.15,"
                 f"afade=t=out:st={max(0.0, plan.duration - fade_out):.3f}:d={fade_out}[aout]")
    args += ["-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]",
             "-c:v", "libx264", "-profile:v", "high", "-level", "4.1", "-preset", "medium", "-crf", "20",
             "-maxrate", "8M", "-bufsize", "16M", "-pix_fmt", "yuv420p", "-r", str(FPS), "-g", str(FPS * 2),
             "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
             "-t", f"{plan.duration:.3f}", "-movflags", "+faststart", str(out_path)]
    mt.run_ffmpeg(args)


def render_variant(input_path: str, variant: str, out_path: Path, *, audio_path: str | None = None,
                   lyrics: list[str] | None = None, images: list[str] | None = None, hook: str | None = None,
                   max_duration: float = 30.0) -> dict[str, Any]:
    if variant not in VARIANTS:
        raise ValueError(f"variant must be one of {list(VARIANTS)}")
    info = mt.probe(input_path)
    if not info["vcodec"]:
        raise PermanentJobError("input has no video stream")
    src_dur = max(0.5, info["duration"])
    target = max_duration
    if audio_path:
        target = min(target, max(3.0, mt.probe(audio_path)["duration"]))
    elif variant == "A":
        target = min(target, max(3.0, src_dur * 2))
    beat_src = audio_path or (input_path if info["has_audio"] else None)
    beats = mt.detect_beats(mt.load_audio_mono(beat_src, max_seconds=target)) if beat_src else []
    analysis = mt.analyse_video_segments(input_path, segment=0.5 if variant != "A" else 1.0)
    plan = plan_variant(variant, input_path, src_dur, target, beats=beats, analysis=analysis, images=images or [])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        if lyrics or hook:
            plan.ass_path = Path(tmp) / f"subs_{variant}.ass"
            plan.ass_path.write_text(build_ass(variant, plan.duration, lyrics or [], hook, beats), encoding="utf-8")
        tmp_out = out_path.with_suffix(".part.mp4")
        render_plan(plan, tmp_out, audio_path=audio_path, source_video=input_path, source_has_audio=info["has_audio"])
        tmp_out.replace(out_path)
    result = mt.probe(out_path)
    result.update({"variant": variant, "segments": len(plan.segments), "beats_detected": len(beats)})
    return result


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def render_request(session: Session, req: EditRequest) -> list[EditedVideo]:
    src = Path(req.input_path)
    if not src.exists():
        raise PermanentJobError(f"input not found: {src}")
    digest = _sha(str(src))
    draft = session.get(ContentDraft, req.draft_id) if req.draft_id else None
    hook = draft.hooks[0] if draft and draft.hooks else None
    out_dir = get_settings().downloads_dir / "processed"
    results = []
    for variant in req.variants:
        ev = session.scalar(select(EditedVideo).where(EditedVideo.input_sha256 == digest, EditedVideo.variant == variant,
                                                      EditedVideo.draft_id == req.draft_id))
        if ev and ev.status == "completed" and ev.output_path and Path(ev.output_path).exists():
            results.append(ev)  # duplicate render prevented
            continue
        if ev is None:
            ev = EditedVideo(input_path=str(src), input_sha256=digest, audio_path=req.audio_path, draft_id=req.draft_id, variant=variant)
            session.add(ev)
            session.flush()
        out = out_dir / f"{src.stem[:40]}_{digest[:8]}_{variant}.mp4"
        try:
            info = render_variant(str(src), variant, out, audio_path=req.audio_path, lyrics=req.lyrics,
                                  images=req.image_paths, hook=hook, max_duration=req.max_duration)
            ev.status, ev.output_path, ev.duration_sec = "completed", str(out), info["duration"]
            ev.output_sha256, ev.error, ev.finished_at = _sha(str(out)), None, utcnow()
        except Exception as exc:  # noqa: BLE001 - one failed variant must not stop the others
            ev.status, ev.error = "failed", str(exc)[:2000]
            log.error("render failed", extra={"variant": variant, "error": str(exc)[:300]})
        results.append(ev)
    session.flush()
    return results


@register("edit.render")
def _job_render(session: Session, payload: dict) -> dict:
    evs = render_request(session, EditRequest(**payload))
    failed = [e.variant for e in evs if e.status != "completed"]
    if failed and len(failed) == len(evs):
        raise RuntimeError(f"all variants failed: {[e.error for e in evs][:1]}")
    return {"edited_video_ids": [e.id for e in evs], "failed": failed}
