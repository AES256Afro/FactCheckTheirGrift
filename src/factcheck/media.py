"""Speech-to-text for video posts, run locally with faster-whisper (CPU) when it is installed."""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

MAX_VIDEO_BYTES = 80 * 1024 * 1024
MAX_TRANSCRIPT_CHARS = 12000

_model = None


def available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return shutil.which("ffmpeg") is not None


def _whisper(model_name: str, cache_dir: Path):
    global _model
    if _model is None:
        from faster_whisper import WhisperModel

        _model = WhisperModel(
            model_name, device="cpu", compute_type="int8", download_root=str(cache_dir)
        )
    return _model


def transcribe(video_url: str, model_name: str, cache_dir: Path) -> str:
    """Return the spoken text of a video, or "" when it cannot be transcribed."""
    if not video_url or not available():
        return ""
    with tempfile.TemporaryDirectory() as tmp:
        video = Path(tmp) / "video.mp4"
        audio = Path(tmp) / "audio.wav"
        req = urllib.request.Request(video_url, headers={"User-Agent": "factcheck-bot"})
        with urllib.request.urlopen(req, timeout=60) as resp, video.open("wb") as out:
            read = 0
            while chunk := resp.read(1 << 16):
                read += len(chunk)
                if read > MAX_VIDEO_BYTES:
                    log.warning("video larger than %s bytes, transcribing the first part", MAX_VIDEO_BYTES)
                    break
                out.write(chunk)
        subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1",
             "-ar", "16000", str(audio)],
            check=True,
            timeout=300,
        )
        segments, _info = _whisper(model_name, cache_dir).transcribe(str(audio), vad_filter=True)
        text = " ".join(seg.text.strip() for seg in segments).strip()
    return text[:MAX_TRANSCRIPT_CHARS]
