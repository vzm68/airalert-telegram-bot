from __future__ import annotations

import os
import platform
import time
from datetime import timedelta

import psutil

from bot.utils import human_duration

STARTED = time.time()


def system_status() -> str:
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    load = ", ".join(f"{x:.2f}" for x in os.getloadavg())
    return (
        "🖥 <b>Система</b>\n"
        f"Host: <code>{platform.node()}</code> · Python {platform.python_version()}\n"
        f"CPU: {psutil.cpu_percent(interval=0.5):.0f}% · load {load}\n"
        f"RAM: {mem.used / 2**30:.1f} / {mem.total / 2**30:.1f} GB ({mem.percent:.0f}%)\n"
        f"Disk: {disk.used / 2**30:.1f} / {disk.total / 2**30:.1f} GB ({disk.percent:.0f}%)\n"
        f"Uptime бота: {human_duration(timedelta(seconds=time.time() - STARTED))}"
    )
