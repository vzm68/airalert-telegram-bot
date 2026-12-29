"""Turns a Telegram voice message into what Discord plays: 20 ms Opus frames."""

from __future__ import annotations

import asyncio
import io

FRAME = 0.02  # seconds


class VoiceError(RuntimeError):
    """The text is shown to the user."""


async def to_frames(ogg: bytes, max_seconds: int, timeout: float = 30) -> list[bytes]:
    """Telegram's voice is Opus too, but often in 60 ms frames, which Discord would play three times too fast.

    Everything is converted before the playback, so nothing but the bot itself works while the voice sounds.
    """
    from discord.oggparse import OggError, OggStream

    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-t", str(max_seconds),
            "-vn", "-ac", "2", "-ar", "48000", "-c:a", "libopus", "-b:a", "64k", "-frame_duration", "20",
            "-f", "ogg", "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
    except FileNotFoundError as err:
        raise VoiceError("на сервері немає ffmpeg") from err
    try:
        out, stderr = await asyncio.wait_for(proc.communicate(ogg), timeout)
    except TimeoutError as err:
        proc.kill()
        await proc.wait()
        raise VoiceError("не вдалося обробити голосове") from err
    try:
        # the first two packets are headers
        frames = [p for p in OggStream(io.BytesIO(out)).iter_packets() if not p.startswith((b"OpusHead", b"OpusTags"))]
    except OggError:
        frames = []
    if proc.returncode or not frames:
        raise VoiceError("не вдалося обробити голосове") from RuntimeError(stderr.decode(errors="replace")[-300:])
    return frames
