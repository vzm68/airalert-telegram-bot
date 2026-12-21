"""ICMP reachability check using the system `ping` binary."""

from __future__ import annotations

import asyncio
import logging
import sys

log = logging.getLogger(__name__)


async def ping(host: str, count: int = 3, timeout: float = 2.0) -> bool:
    """True if at least one echo reply came back."""
    wait_flag = ["-W", str(int(timeout * 1000))] if sys.platform == "darwin" else ["-W", str(int(timeout))]
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping",
            "-c",
            str(count),
            "-q",
            *wait_flag,
            host,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return await asyncio.wait_for(proc.wait(), timeout=count * timeout + 5) == 0
    except TimeoutError:
        proc.kill()
        return False
    except OSError as err:  # ping binary missing etc.
        log.error("ping %s failed: %s", host, err)
        raise
