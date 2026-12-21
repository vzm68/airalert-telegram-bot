"""RTSP snapshots and short clips via ffmpeg."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path


class CameraError(RuntimeError):
    pass


async def _ffmpeg(*args: str, timeout: float) -> None:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError as err:
        proc.kill()
        await proc.wait()
        raise CameraError(f"ffmpeg timed out after {timeout:.0f}s (камера недоступна?)") from err
    if proc.returncode != 0:
        msg = stderr.decode(errors="replace").strip().splitlines()
        raise CameraError(msg[-1] if msg else f"ffmpeg exited with {proc.returncode}")


def _input(url: str) -> list[str]:
    return ["-rtsp_transport", "tcp", "-timeout", "10000000", "-i", url]


async def snapshot(url: str) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "snap.jpg"
        await _ffmpeg(*_input(url), "-frames:v", "1", "-q:v", "3", str(out), timeout=25)
        return out.read_bytes()


async def clip(url: str, seconds: int = 10) -> bytes:
    """H.264/MP4 clip that Telegram can play inline, whatever the camera codec is."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "clip.mp4"
        await _ffmpeg(
            *_input(url),
            "-t",
            str(seconds),
            "-an",
            "-vf",
            "scale='min(1280,iw)':-2",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "28",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out),
            timeout=seconds + 40,
        )
        return out.read_bytes()


async def probe(url: str) -> str:
    """Short description of the stream (codec, resolution, fps) for diagnostics."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-rtsp_transport",
        "tcp",
        "-timeout",
        "10000000",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height,avg_frame_rate",
        "-of",
        "default=noprint_wrappers=1",
        url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=25)
    except TimeoutError as exc:
        proc.kill()
        raise CameraError("ffprobe timed out") from exc
    if proc.returncode != 0:
        raise CameraError(err.decode(errors="replace").strip() or "ffprobe failed")
    return out.decode().strip()
