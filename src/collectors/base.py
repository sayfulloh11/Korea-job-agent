"""Collector interface and polite HTTP helpers.

Collectors are strictly non-abusive: sequential requests only (no threads),
a small limit, a polite User-Agent, short connect timeout and a small delay
between requests.  Every collector degrades gracefully (returns a report with
``ok=False`` and an error message) when a board blocks or times out.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

import requests

from ..config import Config
from ..models import JobPosting

logger = logging.getLogger("korea_job_agent.collectors")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
}


class CollectorError(RuntimeError):
    """Raised when a source is blocked, unreachable or returns a bad payload."""


@dataclass
class CollectorReport:
    name: str
    ok: bool
    count: int = 0
    error: str = ""
    note: str = ""
    elapsed_ms: int = 0


class BaseCollector(ABC):
    """Common interface for all job source collectors."""

    name: str = "base"

    @abstractmethod
    def collect(self, limit: int, config: Config) -> list[JobPosting]:
        """Fetch up to ``limit`` postings (best-effort) and return them."""
        raise NotImplementedError

    # Wrapper that turns exceptions into a clean report so one blocked source
    # never breaks the daily run.
    def run(self, limit: int, config: Config) -> tuple[list[JobPosting], CollectorReport]:
        started = time.monotonic()
        try:
            jobs = self.collect(limit, config)
            elapsed = int((time.monotonic() - started) * 1000)
            note = ""
            if not jobs:
                note = "0 postings returned (source may be blocked, empty or its layout changed)"
            return jobs, CollectorReport(
                name=self.name, ok=True, count=len(jobs), elapsed_ms=elapsed, note=note
            )
        except Exception as exc:  # noqa: BLE001 - intentional broad guard for a source
            elapsed = int((time.monotonic() - started) * 1000)
            logger.warning("[%s] failed: %s", self.name, exc)
            return [], CollectorReport(
                name=self.name,
                ok=False,
                count=0,
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=elapsed,
            )


def new_session(extra_headers: dict[str, str] | None = None) -> requests.Session:
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    if extra_headers:
        session.headers.update(extra_headers)
    return session


def polite_get(
    session: requests.Session,
    url: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    config: Config,
    retries: int = 1,
) -> requests.Response:
    """Sequential GET with connect/read timeouts and one polite retry."""
    timeout = (config.request_connect_timeout, config.request_timeout)
    attempt = 0
    last_exc: Exception | None = None
    while attempt <= retries:
        try:
            resp = session.get(url, params=params, headers=headers, timeout=timeout)
            if resp.status_code in (429, 500, 502, 503) and attempt < retries:
                time.sleep(1.0)
                attempt += 1
                continue
            return resp
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.8)
                attempt += 1
                continue
            raise CollectorError(f"network error: {type(exc).__name__}") from exc
        except requests.RequestException as exc:
            raise CollectorError(f"request error: {exc}") from exc
    raise CollectorError(f"request failed: {last_exc}")


def polite_sleep(config: Config) -> None:
    delay = max(0.0, float(config.request_delay_seconds))
    if delay:
        time.sleep(delay)


def detect_block(status_code: int, body: str) -> str | None:
    """Return a short reason string when a page looks blocked."""
    if status_code in (401, 403, 407, 429):
        return f"blocked (HTTP {status_code})"
    lowered = (body or "")[:5000].lower()
    for needle in ("captcha", "access denied", "비정상적인 접근", "로봇", "자동화"):
        if needle in lowered:
            return f"blocked ({needle})"
    return None
