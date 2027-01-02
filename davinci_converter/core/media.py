import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from typing import Optional

from ..helpers import format_size, format_time, get_file_size_mb
from .ffmpeg import TOOLS


@dataclass
class MediaInfo:
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    vcodec: str = ""
    acodec: str = ""
    size_mb: float = 0.0

    @property
    def ok(self) -> bool:
        return self.duration > 0


def probe_media(path: str) -> MediaInfo:
    """One ffprobe call per file: duration plus first video and audio streams."""
    info = MediaInfo(size_mb=get_file_size_mb(path))
    try:
        res = subprocess.run(
            [TOOLS.ffprobe, "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate",
             "-of", "json", path],
            capture_output=True, text=True, timeout=30,
        )
        data = json.loads(res.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return info
    try:
        info.duration = float((data.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        info.duration = 0.0
    for st in data.get("streams") or []:
        ctype = st.get("codec_type")
        if ctype == "video" and not info.width and st.get("width"):
            info.width = int(st.get("width") or 0)
            info.height = int(st.get("height") or 0)
            info.vcodec = st.get("codec_name") or ""
            num, _, den = (st.get("avg_frame_rate") or "0/1").partition("/")
            try:
                info.fps = float(num) / float(den) if float(den) else 0.0
            except ValueError:
                info.fps = 0.0
        elif ctype == "audio" and not info.acodec:
            info.acodec = st.get("codec_name") or ""
    return info


CODEC_PRETTY = {"h264": "H.264", "hevc": "H.265", "prores": "ProRes", "dnxhd": "DNxHD/HR",
                "vp9": "VP9", "av1": "AV1", "mpeg4": "MPEG-4", "mjpeg": "MJPEG"}
AUDIO_PRETTY = {"aac": "AAC", "mp3": "MP3", "opus": "Opus", "vorbis": "Vorbis",
                "flac": "FLAC", "pcm_s16le": "PCM 16-bit", "pcm_s24le": "PCM 24-bit",
                "pcm_s32le": "PCM 32-bit", "pcm_f32le": "PCM Float", "ac3": "AC-3",
                "eac3": "E-AC-3"}
_RESOLVE_READY_VIDEO = {"dnxhd", "prores", "mjpeg"}
_RESOLVE_READY_AUDIO = {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_s16be", "pcm_s24be", "flac"}


def describe_media(info: Optional[MediaInfo]) -> str:
    if info is None:
        return "Reading file info…"
    bits = []
    if info.vcodec:
        bits.append(CODEC_PRETTY.get(info.vcodec, info.vcodec.upper()))
    if info.acodec:
        bits.append(AUDIO_PRETTY.get(info.acodec, info.acodec.upper()))
    if info.width:
        bits.append(f"{info.width}×{info.height}")
    if info.fps:
        bits.append(f"{info.fps:.2f}".rstrip("0").rstrip(".") + " fps")
    bits.append(format_size(info.size_mb))
    if info.duration:
        bits.append(format_time(info.duration))
    return " · ".join(bits)


def resolve_compatibility(info: Optional[MediaInfo]) -> tuple:
    """Return (short_badge_text, status_kind) for DaVinci Resolve Free on Linux."""
    if info is None or not info.ok:
        return ("", "neutral")
    v_ok = (not info.vcodec) or (info.vcodec in _RESOLVE_READY_VIDEO)
    a_ok = (not info.acodec) or (info.acodec in _RESOLVE_READY_AUDIO)
    if v_ok and a_ok:
        return ("Resolve-ready", "ok")
    if not v_ok and not a_ok:
        v_name = CODEC_PRETTY.get(info.vcodec, info.vcodec.upper())
        a_name = AUDIO_PRETTY.get(info.acodec, info.acodec.upper())
        return (f"{v_name} + {a_name} · Convert for Resolve", "warn")
    if not v_ok:
        v_name = CODEC_PRETTY.get(info.vcodec, info.vcodec.upper())
        return (f"{v_name} video · Needs proxy/transcode", "warn")
    a_name = AUDIO_PRETTY.get(info.acodec, info.acodec.upper())
    return (f"{a_name} audio · Convert audio to PCM", "warn")


def _thumb_cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    path = os.path.join(base, "davcorter", "thumbs")
    os.makedirs(path, exist_ok=True)
    return path


def extract_thumbnail(path: str, duration: float = 0.0, width: int = 320) -> Optional[str]:
    """Extract a single JPEG preview frame using ffmpeg, cached by path+mtime+size."""
    if not TOOLS.found or not os.path.isfile(path):
        return None
    try:
        st = os.stat(path)
        cache_key = hashlib.sha1(
            f"{os.path.abspath(path)}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8")
        ).hexdigest()
        out_path = os.path.join(_thumb_cache_dir(), f"{cache_key}.jpg")
        if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
            return out_path
    except OSError:
        return None

    seek = max(0.0, min(duration * 0.1, 10.0)) if duration > 1.0 else 0.0
    attempts = [seek, 0.0] if seek > 0 else [0.0]
    for ss in attempts:
        cmd = [TOOLS.ffmpeg, "-y", "-v", "error"]
        if ss > 0:
            cmd += ["-ss", f"{ss:.2f}"]
        cmd += ["-i", path, "-frames:v", "1", "-vf", f"scale={width}:-1", "-q:v", "5", out_path]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            if res.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
                return out_path
        except (OSError, subprocess.SubprocessError):
            break
    return None