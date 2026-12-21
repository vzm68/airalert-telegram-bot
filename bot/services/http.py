"""Shared HTTP client with sane timeouts and a small TTL cache."""

from __future__ import annotations

import ssl
import time
from typing import Any

import aiohttp
import certifi

USER_AGENT = "airalert-bot/2.0 (+https://github.com/vzm68/airalert-telegram-bot)"


class HttpError(RuntimeError):
    pass


class Http:
    def __init__(self, timeout: float = 15.0) -> None:
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[float, Any]] = {}

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            # certifi CA bundle: works the same on macOS python.org builds (no system certs) and in Docker
            ssl_ctx = ssl.create_default_context(cafile=certifi.where())
            self._session = aiohttp.ClientSession(
                timeout=self._timeout,
                headers={"User-Agent": USER_AGENT},
                connector=aiohttp.TCPConnector(ssl=ssl_ctx),
            )
        return self._session

    async def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        cache_ttl: float = 0,
    ) -> Any:
        cache_key = f"{url}?{sorted((params or {}).items())}"
        if cache_ttl:
            hit = self._cache.get(cache_key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
        try:
            async with self.session.get(url, params=params, headers=headers) as resp:
                if resp.status >= 400:
                    body = (await resp.text())[:200]
                    raise HttpError(f"{resp.status} from {resp.url.host}: {body}")
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HttpError(f"{type(err).__name__} for {url.split('?')[0]}: {err}") from err
        if cache_ttl:
            self._cache[cache_key] = (time.monotonic() + cache_ttl, data)
        return data

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
