"""Check RTSP cameras from config.toml (or a URL given as argument).

docker compose run --rm bot python -m bot.tools.check_rtsp
docker compose run --rm bot python -m bot.tools.check_rtsp rtsp://user:pass@host:554/stream
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path

from bot.config import Camera, load_app_config
from bot.services import camera


def mask(url: str) -> str:
    return re.sub(r"//([^:@/]+):([^@/]+)@", r"//\1:***@", url)


async def check(cam: Camera) -> bool:
    print(f"→ {cam.name}: {mask(cam.url)}")
    try:
        info = await camera.probe(cam.url)
        print("  stream:", info.replace("\n", ", "))
        data = await camera.snapshot(cam.url)
    except camera.CameraError as err:
        print(f"  ❌ {err}")
        return False
    out = Path("data") / f"check_{cam.id}.jpg"
    out.parent.mkdir(exist_ok=True)
    out.write_bytes(data)
    print(f"  ✅ snapshot {len(data) // 1024} KB saved to {out}")
    return True


async def main() -> int:
    if len(sys.argv) > 1:
        cams = [Camera(id="arg", name="argument", url=sys.argv[1])]
    else:
        cams = load_app_config(Path(os.environ.get("CONFIG_PATH", "config.toml"))).cameras
    if not cams:
        print("No cameras configured in config.toml")
        return 1
    results = [await check(c) for c in cams]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
