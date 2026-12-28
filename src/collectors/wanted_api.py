"""Wanted (원티드) public job-listing JSON collector.

Uses the same public JSON endpoints the Wanted website calls:

* ``GET https://www.wanted.co.kr/api/v4/jobs?...&tag_type_id=<job group>``
* ``GET https://www.wanted.co.kr/api/v4/jobs/<id>`` (details, optional)
* ``GET https://www.wanted.co.kr/api/v4/jobs?...&query=<keyword>`` (teaching search)

Job-group ids were verified against ``/api/v4/tags?country=kr``:
518 개발, 10566 정보보호, 959 게임 제작, 513 엔지니어링·설계,
523 마케팅·광고, 507 경영·비즈니스, 530 영업, 517 HR, 508 금융,
532 물류·무역, 510 고객서비스·리테일, 10101 교육 (10106 = 외국어교육).
"""

from __future__ import annotations

import logging
from typing import Any

import requests

from ..config import Config
from ..models import JobPosting, OTHER_CATEGORY
from ..taxonomy import clean_snippet, normalize_region
from .base import BaseCollector, CollectorError, new_session, polite_get, polite_sleep

logger = logging.getLogger("korea_job_agent.collectors.wanted")

WANTED_API = "https://www.wanted.co.kr/api/v4/jobs"
WANTED_DETAIL_API = "https://www.wanted.co.kr/api/v4/jobs/{job_id}"
WANTED_JOB_URL = "https://www.wanted.co.kr/wd/{job_id}"
WANTED_REFERER = "https://www.wanted.co.kr/jobs"

WANTED_GROUPS: dict[str, list[int]] = {
    "IT": [518, 10566, 959, 513],
    "Business": [523, 507, 530, 517, 508, 532, 510],
    "English Teaching": [10101],
}
EDUCATION_GROUP_ID = 10101
FOREIGN_LANGUAGE_SUBTAG_ID = 10106  # 외국어교육 under 교육

WANTED_TEACHING_QUERIES = [
    "영어강사",
    "영어 강사",
    "원어민 강사",
    "영어회화",
    "English teacher",
    "ESL teacher",
]


def format_wanted_experience(annual_from: Any, annual_to: Any) -> str:
    try:
        lo = int(annual_from or 0)
    except (TypeError, ValueError):
        lo = 0
    try:
        hi = int(annual_to or 0)
    except (TypeError, ValueError):
        hi = 0
    if lo <= 0 and (hi <= 0 or hi >= 100):
        return "경력무관"
    if lo <= 0 and hi > 0:
        return f"신입~{hi}년" if hi < 100 else "신입"
    if hi >= 100 or hi <= 0:
        return f"경력 {lo}년 이상"
    if lo == hi:
        return f"경력 {lo}년"
    return f"경력 {lo}~{hi}년"


def _teaching_hint(item: dict[str, Any]) -> str:
    """교육 group jobs are only hinted as English Teaching for 외국어교육 / English titles."""
    for tag in item.get("category_tags") or []:
        try:
            if int(tag.get("id", 0)) == FOREIGN_LANGUAGE_SUBTAG_ID:
                return "English Teaching"
        except (TypeError, ValueError):
            continue
    position = str(item.get("position") or "").lower()
    markers = ("영어", "원어민", "english", "esl", "ielts", "toefl", "tefl", "tesol")
    if any(m in position for m in markers):
        return "English Teaching"
    return OTHER_CATEGORY


def parse_wanted_item(
    item: dict[str, Any], hint: str = OTHER_CATEGORY, hint_weight: int = 2
) -> JobPosting | None:
    """Convert one Wanted API job object into a :class:`JobPosting`."""
    if not isinstance(item, dict):
        return None
    job_id = item.get("id")
    if job_id is None:
        return None
    title = str(item.get("position") or item.get("title") or "").strip()
    if not title:
        return None

    company_obj = item.get("company") or {}
    company = str(company_obj.get("name") or "").strip()

    address = item.get("address") or {}
    region = normalize_region(str(address.get("location") or ""))
    district = str(address.get("district") or "").strip()
    if region and district:
        region = f"{region} · {district}"
    elif not region and address.get("full_location"):
        region = normalize_region(str(address.get("full_location")))

    experience = format_wanted_experience(item.get("annual_from"), item.get("annual_to"))
    due = str(item.get("due_time") or "").strip()
    deadline = f"~{due}" if due else ""

    tags: list[str] = []
    for tag in item.get("skill_tags") or []:
        if isinstance(tag, dict) and tag.get("title"):
            tags.append(str(tag["title"]).strip())

    return JobPosting(
        id=f"wanted:{job_id}",
        source="wanted",
        title=title,
        company=company,
        url=WANTED_JOB_URL.format(job_id=job_id),
        region=region,
        experience=experience,
        deadline=deadline,
        tags=tags[:8],
        raw_text="",  # filled in by apply_wanted_detail when the detail call succeeds
        category_hint=hint if hint else OTHER_CATEGORY,
        hint_weight=hint_weight,
    )


def apply_wanted_detail(posting: JobPosting, detail_payload: dict[str, Any]) -> JobPosting:
    """Merge ``GET /api/v4/jobs/<id>`` response (detail text, skills, deadline)."""
    job = (detail_payload or {}).get("job") or detail_payload or {}
    detail = job.get("detail") or {}
    parts = [
        str(detail.get("main_tasks") or "").strip(),
        str(detail.get("requirements") or "").strip(),
        str(detail.get("preferred_points") or "").strip(),
    ]
    text = "\n".join(p for p in parts if p)
    if text:
        posting.raw_text = clean_snippet(text, max_len=1400)
        posting.key_snippet = clean_snippet(
            str(detail.get("requirements") or detail.get("main_tasks") or text), max_len=150
        )

    skills = job.get("skill_tags") or []
    for tag in skills:
        if isinstance(tag, dict) and tag.get("title"):
            title = str(tag["title"]).strip()
            if title and title not in posting.tags and len(posting.tags) < 8:
                posting.tags.append(title)

    due = str(job.get("due_time") or "").strip()
    if due and not posting.deadline:
        posting.deadline = f"~{due}"
    if not posting.experience and ("annual_from" in job or "annual_to" in job):
        posting.experience = format_wanted_experience(job.get("annual_from"), job.get("annual_to"))
    return posting


class WantedAPICollector(BaseCollector):
    name = "wanted"

    def __init__(self, session: requests.Session | None = None):
        self._session = session

    def _get_json(self, session: requests.Session, url: str, params: dict[str, str], config: Config) -> dict:
        resp = polite_get(session, url, params=params, config=config, retries=1)
        if resp.status_code in (403, 407, 429):
            raise CollectorError(f"Wanted API blocked (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise CollectorError(f"Wanted API HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise CollectorError("Wanted API returned non-JSON response") from exc
        if not isinstance(data, dict):
            raise CollectorError("Wanted API returned unexpected JSON")
        return data

    def collect(self, limit: int, config: Config) -> list[JobPosting]:
        session = self._session or new_session(
            {"Accept": "application/json, text/plain, */*", "Referer": WANTED_REFERER}
        )
        max_items = max(1, limit)
        page_size = max(10, min(20, max_items))
        groups_budget = 2 if max_items <= 5 else max(2, min(7, max_items))
        category_cap = max(10, max_items * 2)

        collected: dict[str, JobPosting] = {}
        per_category_count: dict[str, int] = {cat: 0 for cat in WANTED_GROUPS}
        requests_made = 0
        first_request = True

        def add(item: dict[str, Any], hint: str, hint_weight: int = 2) -> bool:
            posting = parse_wanted_item(item, hint, hint_weight)
            if posting and posting.uid() not in collected:
                collected[posting.uid()] = posting
                if hint in per_category_count:
                    per_category_count[hint] += 1
                return True
            return False

        # --- 1. Category job groups ------------------------------------------------
        for category, groups in WANTED_GROUPS.items():
            selected_groups = groups[:groups_budget]
            for gid in selected_groups:
                if per_category_count.get(category, 0) >= category_cap:
                    break
                params = {
                    "country": "kr",
                    "locations": "all",
                    "years": "-1",
                    "limit": str(page_size),
                    "offset": "0",
                    "job_sort": "job.latest_order",
                    "tag_type_id": str(gid),
                }
                try:
                    data = self._get_json(session, WANTED_API, params, config)
                except CollectorError:
                    if first_request:
                        raise
                    logger.warning("[wanted] group %s failed; continuing with other groups", gid)
                    continue
                first_request = False
                requests_made += 1
                if requests_made > 1:
                    polite_sleep(config)
                for item in data.get("data") or []:
                    hint = category
                    weight = 8 if category in ("IT", "Business") else 2
                    if gid == EDUCATION_GROUP_ID:
                        hint = _teaching_hint(item)
                        weight = 2
                    add(item, hint, weight)

        # --- 2. Extra keyword queries for English teaching -------------------------
        query_count = 1 if max_items <= 5 else min(3, len(WANTED_TEACHING_QUERIES))
        for query in WANTED_TEACHING_QUERIES[:query_count]:
            if per_category_count.get("English Teaching", 0) >= category_cap:
                break
            params = {
                "country": "kr",
                "locations": "all",
                "years": "-1",
                "limit": str(page_size),
                "offset": "0",
                "job_sort": "job.latest_order",
                "query": query,
            }
            try:
                data = self._get_json(session, WANTED_API, params, config)
            except CollectorError as exc:
                logger.warning("[wanted] query %r failed: %s", query, exc)
                continue
            polite_sleep(config)
            for item in data.get("data") or []:
                add(item, "English Teaching", 2)

        # --- 3. Optional detail fetch (polite budget) ------------------------------
        if config.wanted_fetch_details and collected:
            budget = max(0, config.wanted_detail_budget)
            # Interleave hints so every category gets some detail text.
            ordered: list[JobPosting] = []
            buckets: dict[str, list[JobPosting]] = {}
            for posting in collected.values():
                buckets.setdefault(posting.category_hint, []).append(posting)
            priority = ["English Teaching", "IT", "Business", OTHER_CATEGORY]
            keys = priority + [k for k in buckets if k not in priority]
            while any(buckets.get(k) for k in keys):
                for k in keys:
                    if buckets.get(k):
                        ordered.append(buckets[k].pop(0))
            consecutive_failures = 0
            for posting in ordered[:budget]:
                job_id = posting.id.split(":", 1)[-1]
                try:
                    payload = self._get_json(
                        session, WANTED_DETAIL_API.format(job_id=job_id), {}, config
                    )
                    apply_wanted_detail(posting, payload)
                    consecutive_failures = 0
                except CollectorError as exc:
                    consecutive_failures += 1
                    logger.debug("[wanted] detail %s failed: %s", job_id, exc)
                    if consecutive_failures >= 2:
                        break
                polite_sleep(config)

        return list(collected.values())
