"""Official Saramin Open API (사람인 채용공고 API) collector.

Enabled automatically when ``SARAMIN_ACCESS_KEY`` is configured (the key is
free from https://oapi.saramin.co.kr).  Docs:
https://oapi.saramin.co.kr/guide/job-search

    GET https://oapi.saramin.co.kr/job-search
        ?access-key=...&keywords=...&count=...&sort=pd&fields=posting-date,expiration-date
"""

from __future__ import annotations

import logging
from typing import Any

from ..config import Config
from ..models import JobPosting
from ..taxonomy import clean_snippet
from .base import BaseCollector, CollectorError, new_session, polite_get, polite_sleep

logger = logging.getLogger("korea_job_agent.collectors.saramin_api")

SARAMIN_API_URL = "https://oapi.saramin.co.kr/job-search"

SARAMIN_API_QUERIES: dict[str, list[str]] = {
    "IT": ["개발자", "데이터 엔지니어"],
    "Business": ["마케팅", "영업"],
    "English Teaching": ["영어강사", "원어민 강사"],
}


def _s(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return str(value.get("name") or value.get("code") or "").strip()
    return str(value).strip()


def _format_experience(level: Any) -> str:
    if isinstance(level, dict):
        name = str(level.get("name") or "").strip()
        if name:
            return name
        try:
            lo = int(level.get("min") or 0)
            hi = int(level.get("max") or 0)
        except (TypeError, ValueError):
            return ""
        if lo == 0 and hi == 0:
            return "경력무관"
        if lo == 0:
            return "신입"
        if hi in (0, 100):
            return f"경력 {lo}년 이상"
        return f"경력 {lo}~{hi}년"
    return _s(level)


def _format_deadline(job: dict[str, Any]) -> str:
    exp = _s(job.get("expiration-date"))
    if exp:
        date_part = exp.split("T")[0]
        return f"~{date_part}"
    try:
        ts = int(job.get("expiration-timestamp") or 0)
    except (TypeError, ValueError):
        ts = 0
    if ts > 0:
        from datetime import datetime, timedelta, timezone

        kst = timezone(timedelta(hours=9))
        return "~" + datetime.fromtimestamp(ts, kst).strftime("%Y-%m-%d")
    close_name = _s(job.get("close-type"))
    return close_name


def parse_saramin_api_job(job: dict[str, Any], hint: str) -> JobPosting | None:
    if not isinstance(job, dict):
        return None
    job_id = job.get("id")
    if job_id is None:
        return None
    position = job.get("position") or {}
    title = _s(position.get("title"))
    if not title:
        return None
    company_detail = ((job.get("company") or {}).get("detail") or {})
    company = _s(company_detail.get("name")) or _s((job.get("company") or {}).get("name"))

    location = position.get("location")
    region = _s(location)

    posted_raw = _s(job.get("posting-date")) or _s(job.get("posting-timestamp"))
    posted_date = posted_raw.split("T")[0] if posted_raw else ""
    if posted_date.isdigit() and len(posted_date) >= 10:
        from datetime import datetime, timedelta, timezone

        kst = timezone(timedelta(hours=9))
        posted_date = datetime.fromtimestamp(int(posted_date), kst).strftime("%Y-%m-%d")

    tags = [t.strip() for t in _s(job.get("keyword")).split(",") if t.strip()]
    job_type = _s(position.get("job-type"))
    industry = _s(position.get("industry"))
    experience = _format_experience(position.get("experience-level"))
    degree = _s(position.get("required-education-level"))
    salary = _s(job.get("salary"))
    deadline = _format_deadline(job)

    raw_text = clean_snippet(
        " ".join(
            p
            for p in [
                title,
                company,
                industry,
                job_type,
                " ".join(tags),
                experience,
                degree,
                salary,
                region,
            ]
            if p
        ),
        max_len=700,
    )

    return JobPosting(
        id=f"saramin_api:{job_id}",
        source="saramin_api",
        title=title,
        company=company,
        url=_s(job.get("url")),
        region=region,
        experience=experience,
        degree=degree,
        salary=salary,
        deadline=deadline,
        posted_date=posted_date,
        tags=tags[:8],
        raw_text=raw_text,
        category_hint=hint,
    )


def parse_saramin_api_payload(payload: dict[str, Any], hint: str) -> list[JobPosting]:
    """Parse a Saramin Open API JSON payload (raises on error responses)."""
    if not isinstance(payload, dict):
        raise CollectorError("Saramin API returned unexpected JSON")
    if "code" in payload and "message" in payload:
        raise CollectorError(f"Saramin API error {payload.get('code')}: {payload.get('message')}")
    jobs_block = payload.get("jobs")
    if not isinstance(jobs_block, dict):
        raise CollectorError("Saramin API response missing 'jobs'")
    raw_jobs = jobs_block.get("job") or []
    if isinstance(raw_jobs, dict):
        raw_jobs = [raw_jobs]
    out: list[JobPosting] = []
    for item in raw_jobs:
        posting = parse_saramin_api_job(item, hint)
        if posting:
            out.append(posting)
    return out


class SaraminAPICollector(BaseCollector):
    name = "saramin_api"

    def __init__(self, session=None):
        self._session = session

    def collect(self, limit: int, config: Config) -> list[JobPosting]:
        if not config.saramin_access_key:
            raise CollectorError("SARAMIN_ACCESS_KEY is not set")
        session = self._session or new_session({"Accept": "application/json"})
        count = max(10, min(110, limit * 2))

        queries: list[tuple[str, str]] = []
        if limit <= 5:
            for category, words in SARAMIN_API_QUERIES.items():
                queries.append((category, words[0]))
        else:
            for category, words in SARAMIN_API_QUERIES.items():
                for word in words:
                    queries.append((category, word))

        collected: dict[str, JobPosting] = {}
        first_request = True
        for idx, (category, word) in enumerate(queries):
            if len(collected) >= max(1, limit) * 3:
                break
            params = {
                "access-key": config.saramin_access_key,
                "keywords": word,
                "count": str(count),
                "start": "0",
                "sort": "pd",
                "fields": "posting-date,expiration-date",
            }
            try:
                resp = polite_get(session, SARAMIN_API_URL, params=params, config=config, retries=1)
            except CollectorError:
                if first_request:
                    raise
                break
            first_request = False

            if resp.status_code >= 400:
                raise CollectorError(f"Saramin API HTTP {resp.status_code}: {resp.text[:150]}")
            try:
                payload = resp.json()
            except ValueError as exc:
                raise CollectorError("Saramin API returned non-JSON") from exc
            for posting in parse_saramin_api_payload(payload, category):
                collected.setdefault(posting.uid(), posting)
            if idx < len(queries) - 1:
                polite_sleep(config)

        return list(collected.values())[: max(1, limit) * 3]
