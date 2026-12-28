"""Collector registry: builds the enabled collectors for a run."""

from __future__ import annotations

from ..config import Config
from .base import BaseCollector, CollectorError, CollectorReport, new_session, polite_get
from .jobkorea_web import JobKoreaWebCollector
from .saramin_api import SaraminAPICollector
from .saramin_web import SaraminWebCollector
from .wanted_api import WantedAPICollector
from .work24_api import Work24Collector

__all__ = [
    "BaseCollector",
    "CollectorError",
    "CollectorReport",
    "JobKoreaWebCollector",
    "SaraminAPICollector",
    "SaraminWebCollector",
    "WantedAPICollector",
    "Work24Collector",
    "build_collectors",
    "new_session",
    "polite_get",
]

ALL_COLLECTOR_NAMES = ("wanted", "saramin_web", "jobkorea_web", "saramin_api", "work24")


def build_collectors(config: Config, only: list[str] | None = None) -> list[BaseCollector]:
    """Return enabled collectors in polite sequential order."""
    wanted_only = {name.strip().lower() for name in only} if only else None

    def enabled(name: str, flag: bool) -> bool:
        if wanted_only is not None:
            return name in wanted_only
        return flag

    collectors: list[BaseCollector] = []
    if enabled("wanted", config.enable_wanted):
        collectors.append(WantedAPICollector())
    if enabled("saramin_web", config.enable_saramin_web):
        collectors.append(SaraminWebCollector())
    if enabled("jobkorea_web", config.enable_jobkorea_web):
        collectors.append(JobKoreaWebCollector())
    if wanted_only is not None or config.enable_saramin_api:
        if enabled("saramin_api", config.enable_saramin_api) and config.saramin_access_key:
            collectors.append(SaraminAPICollector())
        elif wanted_only is not None and "saramin_api" in wanted_only:
            collectors.append(SaraminAPICollector())
    if wanted_only is not None or config.enable_work24:
        if enabled("work24", config.enable_work24) and config.work24_auth_key:
            collectors.append(Work24Collector())
        elif wanted_only is not None and "work24" in wanted_only:
            collectors.append(Work24Collector())
    return collectors
