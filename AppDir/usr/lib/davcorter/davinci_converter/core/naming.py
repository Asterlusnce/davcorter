import os
from typing import Optional

from .codecs import codec_info
from .settings import ConversionSettings


def get_audio_codec_name(audio_codec: str) -> str:
    return {
        "PCM 16-bit": "pcm_s16le", "PCM 24-bit": "pcm_s24le",
        "FLAC": "flac", "AAC": "aac", "MP3": "libmp3lame",
    }.get(audio_codec, "pcm_s16le")


def get_audio_quality(audio_codec: str, quality: str) -> Optional[str]:
    from ..helpers import pick, q_word
    q = q_word(quality)
    if audio_codec in ("AAC", "MP3"):
        return pick({"Low": "128k", "Medium": "192k", "High": "256k", "Ultra": "320k"}, q)
    if audio_codec == "FLAC":
        return pick({"Low": "5", "Medium": "8", "High": "10", "Ultra": "12"}, q)
    return None


def get_output_extension(video_codec: str, output_type: str, audio_codec: str,
                         video_mode: str = "", input_file: str = "",
                         convert_audio: bool = True) -> str:
    if output_type == "Audio only":
        if audio_codec.startswith("PCM"):
            return "wav"
        return {"FLAC": "flac", "AAC": "m4a", "MP3": "mp3"}.get(audio_codec, "flac")
    if video_mode.startswith("Copy"):
        in_ext = os.path.splitext(input_file)[1].lstrip(".").lower() if input_file else ""
        if in_ext in ("mov", "mkv", "mp4"):
            if convert_audio and output_type != "Video only":
                if in_ext == "mp4" and audio_codec.startswith("PCM"):
                    return "mov"
                if in_ext == "mov" and audio_codec == "FLAC":
                    return "mkv"
            return in_ext
        if in_ext == "webm":
            return "mkv" if (convert_audio and output_type != "Video only") else "webm"
        return "mkv" if (convert_audio and audio_codec == "FLAC") else "mov"
    if codec_info(video_codec).family in ("dnxhr", "prores", "mjpeg"):
        return "mov"
    return "mp4"


def workflow_suffix(s: ConversionSettings) -> str:
    """original.mp4 -> original_720p_DNxHR_LB.mov, _DNxHR_HQ.mov, _youtube_h264.mp4 ..."""
    if s.video_mode.startswith("Copy"):
        return "_copy"
    ci = codec_info(s.video_codec)
    parts = []
    if ci.family in ("h264", "h265") and s.preset.startswith("YouTube"):
        parts.append("youtube")
    if s.resolution != "Original" and not (parts == ["youtube"] and s.resolution == "1080p"):
        parts.append(s.resolution)
    parts.append(ci.name_tag)
    return "_" + "_".join(parts)


def get_suffix(s: ConversionSettings) -> str:
    mode = s.filename_mode
    if mode.startswith("Same"):
        return ""
    if mode.startswith("Custom"):
        return s.custom_suffix.replace("/", "_").replace("\\", "_").replace("\x00", "")
    if s.output_type == "Audio only":
        return "_audio"
    if mode.startswith("Add suffix"):
        return "_converted"
    return workflow_suffix(s)


def get_output_path(input_file: str, output_folder: str, s: ConversionSettings) -> str:
    stem = os.path.splitext(os.path.basename(input_file))[0]
    ext = get_output_extension(
        s.video_codec, s.output_type, s.audio_codec,
        video_mode=s.video_mode, input_file=input_file,
        convert_audio=s.convert_audio,
    )
    return os.path.join(output_folder, f"{stem}{get_suffix(s)}.{ext}")


def unique_path(path: str, taken: set) -> str:
    root, ext = os.path.splitext(path)
    n = 1
    while True:
        cand = f"{root}_{n}{ext}"
        if cand not in taken and not os.path.exists(cand):
            return cand
        n += 1


def partial_path(path: str) -> str:
    """ffmpeg writes here; renamed only on success so a cancelled encode
    never leaves a half-written file for Resolve to pick up."""
    root, ext = os.path.splitext(path)
    return f"{root}.partial{ext}"