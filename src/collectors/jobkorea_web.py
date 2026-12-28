"""JobKorea (잡코리아) public search-page collector — optional / best-effort.

JobKorea aggressively blocks automated traffic (403 / redirect / empty list).
This collector therefore treats every outcome as optional: blocks, timeouts
and layout changes are reported cleanly and never fail the daily run.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..config import Config
from ..models import JobPosting
from ..taxonomy import clean_snippet
from .base import (
    BaseCollector,
    CollectorError,
    detect_block,
    new_session,
    polite_get,
    polite_sleep,
)

logger = logging.getLogger("korea_job_agent.collectors.jobkorea_web")

JOBKOREA_BASE = "https://www.jobkorea.co.kr"
JOBKOREA_SEARCH_URL = "https://www.jobkorea.co.kr/Search/"

JOBKOREA_QUERIES: dict[str, list[str]] = {
    "IT": ["개발자", "IT"],
    "Business": ["마케팅", "영업"],
    "English Teaching": ["영어강사"],
}

_GI_NO_RE = re.compile(r"GI_No=(\d+)", re.IGNORECASE)


def _text(node) -> str:
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def parse_jobkorea_html(html: str, hint: str) -> list[JobPosting]:
    """Parse a JobKorea search page defensively into postings."""
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    postings: list[JobPosting] = []
    seen: set[str] = set()

    items = soup.select("div.list-item") or soup.select("li.list-item") or soup.select("div.recruit-info")
    for item in items:
        anchor = item.select_one("a[href*='GI_No=']") or item.select_one("a[href*='/Recruit/RecruitView']")
        if anchor is None:
            continue
        href = str(anchor.get("href") or "")
        match = _GI_NO_RE.search(href)
        gi_no = match.group(1) if match else ""
        if not gi_no:
            continue
        uid = f"jobkorea_web:{gi_no}"
        if uid in seen:
            continue
        title = (str(anchor.get("title") or "").strip() or _text(anchor)).strip()
        if not title:
            continue

        company = _text(
            item.select_one(".corp-name")
            or item.select_one(".name")
            or item.select_one("a[href*='Company']")
        )
        options = [_text(el) for el in item.select(".option span") if _text(el)]
        region = _text(item.select_one(".loc")) or (options[0] if options else "")
        deadline = _text(item.select_one(".date") or item.select_one(".exp"))
        raw_text = clean_snippet(" ".join(options), max_len=600)

        seen.add(uid)
        postings.append(
            JobPosting(
                id=uid,
                source="jobkorea_web",
                title=title,
                company=company,
                url=urljoin(JOBKOREA_BASE, href),
                region=region,
                deadline=deadline,
                category_hint=hint,
                raw_text=raw_text,
            )
        )
    return postings


class JobKoreaWebCollector(BaseCollector):
    name = "jobkorea_web"

    def __init__(self, session=None):
        self._session = session

    def collect(self, limit: int, config: Config) -> list[JobPosting]:
        session = self._session or new_session()
        page_size = max(5, min(20, limit))

        queries: list[tuple[str, str]] = []
        if limit <= 5:
            for category, words in JOBKOREA_QUERIES.items():
                queries.append((category, words[0]))
        else:
            for category, words in JOBKOREA_QUERIES.items():
                for word in words:
                    queries.append((category, word))

        collected: dict[str, JobPosting] = {}
        first_request = True
        for idx, (category, word) in enumerate(queries):
            if len(collected) >= max(1, limit) * 3:
                break
            params = {
                "stext": word,
                "tabType": "recruit",
                "Page_No": "1",
                "Page_Size": str(page_size),
                "order": "2",
            }
            try:
                resp = polite_get(session, JOBKOREA_SEARCH_URL, params=params, config=config, retries=0)
            except CollectorError:
                if first_request:
                    raise
                break
            first_request = False

            blocked = detect_block(resp.status_code, resp.text)
            if blocked:
                raise CollectorError(f"JobKorea {blocked}")
            if resp.status_code >= 400:
                if idx == 0:
                    raise CollectorError(f"JobKorea HTTP {resp.status_code}")
                break

            jobs = parse_jobkorea_html(resp.text, category)
            if not jobs and idx == 0:
                logger.warning("[jobkorea_web] no cards parsed (likely blocked or layout changed)")
                break
            for posting in jobs:
                collected.setdefault(posting.uid(), posting)
            if idx < len(queries) - 1:
                polite_sleep(config)

        return list(collected.values())[: max(1, limit) * 3]
