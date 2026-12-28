"""Saramin (사람인) public search-page collector (best-effort HTML parsing).

Saramin is a huge Korean job board; this collector reads the public search
result pages (nationwide, newest first) with polite sequential requests.
The HTML layout changes occasionally and Saramin may block datacenter IPs
(e.g. GitHub Actions runners).  When that happens the collector reports
``ok=False`` or 0 postings and the pipeline continues with the other sources.

For a reliable, officially supported feed set ``SARAMIN_ACCESS_KEY`` so that
:mod:`src.collectors.saramin_api` (official Open API) is used automatically.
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

logger = logging.getLogger("korea_job_agent.collectors.saramin_web")

SARAMIN_BASE = "https://www.saramin.co.kr"
SARAMIN_SEARCH_URL = "https://www.saramin.co.kr/zf_user/search/recruit"

SARAMIN_QUERIES: dict[str, list[str]] = {
    "IT": ["개발자", "IT 개발", "데이터"],
    "Business": ["마케팅", "영업", "사무"],
    "English Teaching": ["영어강사", "원어민 강사"],
}

_REC_IDX_RE = re.compile(r"rec_idx=(\d+)")


def _text(node) -> str:
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def parse_saramin_html(html: str, hint: str) -> list[JobPosting]:
    """Parse a Saramin search result page into postings (defensive selectors)."""
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    postings: list[JobPosting] = []
    seen_ids: set[str] = set()

    items = soup.select("div.item_recruit")
    for item in items:
        anchor = (
            item.select_one("h2.job_tit a")
            or item.select_one(".job_tit a")
            or item.select_one("a[href*='rec_idx=']")
        )
        if anchor is None:
            continue
        href = str(anchor.get("href") or "")
        match = _REC_IDX_RE.search(href)
        rec_idx = match.group(1) if match else str(item.get("value") or "").strip()
        if not rec_idx:
            continue
        uid = f"saramin_web:{rec_idx}"
        if uid in seen_ids:
            continue

        title = str(anchor.get("title") or "").strip() or _text(anchor)
        if not title:
            continue

        company = _text(
            item.select_one("strong.corp_name a")
            or item.select_one(".corp_name a")
            or item.select_one("strong.corp_name")
            or item.select_one(".corp_name")
        )
        sector = _text(item.select_one(".job_sector"))
        conditions = [
            _text(span) for span in item.select(".job_condition span") if _text(span)
        ]
        region_raw = conditions[0] if conditions else _text(item.select_one(".work_place"))
        condition_text = " ".join(conditions)
        deadline = _text(
            item.select_one(".job_date .date")
            or item.select_one(".job_date")
            or item.select_one(".date")
        )
        raw_text = clean_snippet(
            " ".join(p for p in [sector, condition_text, _text(item.select_one(".job_snippet"))] if p),
            max_len=900,
        )

        url = urljoin(SARAMIN_BASE, href.split("&utm_source")[0]) if href else ""
        if deadline and re.match(r"^\d", deadline) and "~" not in deadline:
            deadline = f"~{deadline}"
        seen_ids.add(uid)
        postings.append(
            JobPosting(
                id=uid,
                source="saramin_web",
                title=title,
                company=company,
                url=url,
                region=region_raw,
                deadline=deadline,
                category_hint=hint,
                raw_text=raw_text,
            )
        )

    # Fallback: if the card markup changed, salvage any rec_idx links.
    if not postings:
        for anchor in soup.select("a[href*='rec_idx=']"):
            href = str(anchor.get("href") or "")
            match = _REC_IDX_RE.search(href)
            if not match:
                continue
            rec_idx = match.group(1)
            uid = f"saramin_web:{rec_idx}"
            if uid in seen_ids:
                continue
            title = (str(anchor.get("title") or "").strip() or _text(anchor)).strip()
            if not title or len(title) < 2:
                continue
            seen_ids.add(uid)
            postings.append(
                JobPosting(
                    id=uid,
                    source="saramin_web",
                    title=title,
                    company="",
                    url=urljoin(SARAMIN_BASE, href),
                    category_hint=hint,
                    raw_text=title,
                )
            )
    return postings


class SaraminWebCollector(BaseCollector):
    name = "saramin_web"

    def __init__(self, session=None):
        self._session = session

    def collect(self, limit: int, config: Config) -> list[JobPosting]:
        session = self._session or new_session()
        page_size = max(5, min(20, limit))

        queries: list[tuple[str, str]] = []
        if limit <= 5:
            for category, words in SARAMIN_QUERIES.items():
                queries.append((category, words[0]))
        else:
            for category, words in SARAMIN_QUERIES.items():
                for word in words:
                    queries.append((category, word))

        collected: dict[str, JobPosting] = {}
        zero_streak = 0
        first_request = True

        for idx, (category, word) in enumerate(queries):
            if len(collected) >= max(1, limit) * 3:
                break
            params = {
                "searchType": "search",
                "searchword": word,
                "recruitPage": "1",
                "recruitPageCount": str(page_size),
                "recruitSort": "reg_dt",
                "search_done": "y",
                "search_optional_item": "n",
            }
            try:
                resp = polite_get(session, SARAMIN_SEARCH_URL, params=params, config=config, retries=0)
            except CollectorError:
                if first_request:
                    raise
                logger.warning("[saramin_web] query %r failed; stopping", word)
                break
            first_request = False

            blocked = detect_block(resp.status_code, resp.text)
            if blocked:
                raise CollectorError(f"Saramin {blocked}")
            if resp.status_code >= 400:
                if idx == 0:
                    raise CollectorError(f"Saramin HTTP {resp.status_code}")
                break

            jobs = parse_saramin_html(resp.text, category)
            if not jobs:
                zero_streak += 1
                if zero_streak >= 2:
                    logger.warning("[saramin_web] no cards parsed; layout may have changed")
                    break
            else:
                zero_streak = 0
            for posting in jobs:
                collected.setdefault(posting.uid(), posting)

            if idx < len(queries) - 1:
                polite_sleep(config)

        return list(collected.values())[: max(1, limit) * 3]
