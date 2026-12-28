"""Work24 (고용24, formerly WorkNet) Open API collector — optional.

Enabled automatically when ``WORK24_AUTH_KEY`` is configured (free key from
https://www.work24.go.kr → OPEN-API).  Uses the 채용정보 목록 API:

    GET https://www.work24.go.kr/cm/openApi/call/wk/callOpenApiSvcInfo210L01.do
        ?authKey=...&callTp=L&returnType=XML&startPage=1&display=50&keyword=...

Response root: ``<wantedRoot><wanted>...</wanted></wantedRoot>``.
Error shape:   ``<GO24><error>...</error></GO24>``.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET

from ..config import Config
from ..models import JobPosting
from ..taxonomy import clean_snippet
from .base import BaseCollector, CollectorError, new_session, polite_get, polite_sleep

logger = logging.getLogger("korea_job_agent.collectors.work24_api")

WORK24_API_URL = "https://www.work24.go.kr/cm/openApi/call/wk/callOpenApiSvcInfo210L01.do"

WORK24_QUERIES: dict[str, list[str]] = {
    "IT": ["개발", "데이터"],
    "Business": ["마케팅", "영업"],
    "English Teaching": ["영어강사"],
}


def _t(element: ET.Element, tag: str) -> str:
    node = element.find(tag)
    if node is None or node.text is None:
        return ""
    return re.sub(r"\s+", " ", node.text).strip()


def _format_work24_deadline(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    digits = re.sub(r"[^0-9]", "", raw)
    if len(digits) == 8:
        return f"~{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return raw


def parse_work24_xml(xml_text: str, hint: str) -> list[JobPosting]:
    """Parse a Work24 채용정보 XML list response into postings."""
    if not xml_text or not xml_text.strip():
        raise CollectorError("Work24 API returned empty response")
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError as exc:
        raise CollectorError(f"Work24 API returned invalid XML: {exc}") from exc

    # Error envelope: <GO24><error>인증키가 존재하지 않습니다</error></GO24>
    if root.tag.upper() == "GO24":
        err = root.find("error")
        raise CollectorError(f"Work24 API error: {(err.text if err is not None else '').strip() or 'unknown'}")

    wanted_nodes = root.findall(".//wanted")
    postings: list[JobPosting] = []
    for node in wanted_nodes:
        auth_no = _t(node, "wantedAuthNo")
        title = _t(node, "title")
        if not title:
            continue
        uid = f"work24:{auth_no or title}"
        company = _t(node, "company")
        region = _t(node, "region")
        sal_type = _t(node, "salTpNm")
        sal = _t(node, "sal")
        salary = f"{sal_type} {sal}".strip() if (sal_type or sal) else ""
        min_edu = _t(node, "minEdubg")
        max_edu = _t(node, "maxEdubg")
        degree = max_edu or min_edu
        if degree in ("학력무관", ""):
            degree = "학력무관" if degree else ""
        career = _t(node, "career")
        work_type = _t(node, "holidayTpNm")
        reg_date = _t(node, "regDt")
        posted_date = _format_work24_deadline(reg_date).lstrip("~")
        deadline = _format_work24_deadline(_t(node, "closeDt"))
        url = _t(node, "wantedInfoUrl") or _t(node, "wantedMobileInfoUrl") or "https://www.work24.go.kr"
        address = " ".join(p for p in [_t(node, "basicAddr"), _t(node, "detailAddr")] if p)
        raw_text = clean_snippet(
            " ".join(
                p
                for p in [
                    title,
                    company,
                    region,
                    career,
                    work_type,
                    salary,
                    degree,
                    address,
                ]
                if p
            ),
            max_len=700,
        )
        postings.append(
            JobPosting(
                id=uid,
                source="work24",
                title=title,
                company=company,
                url=url,
                region=region,
                experience=career,
                degree=degree,
                salary=salary,
                deadline=deadline,
                posted_date=posted_date,
                category_hint=hint,
                raw_text=raw_text,
            )
        )
    return postings


class Work24Collector(BaseCollector):
    name = "work24"

    def __init__(self, session=None):
        self._session = session

    def collect(self, limit: int, config: Config) -> list[JobPosting]:
        if not config.work24_auth_key:
            raise CollectorError("WORK24_AUTH_KEY is not set")
        session = self._session or new_session()
        display = max(10, min(100, limit * 2))

        queries: list[tuple[str, str]] = []
        if limit <= 5:
            for category, words in WORK24_QUERIES.items():
                queries.append((category, words[0]))
        else:
            for category, words in WORK24_QUERIES.items():
                for word in words:
                    queries.append((category, word))

        collected: dict[str, JobPosting] = {}
        first_request = True
        for idx, (category, word) in enumerate(queries):
            if len(collected) >= max(1, limit) * 3:
                break
            params = {
                "authKey": config.work24_auth_key,
                "callTp": "L",
                "returnType": "XML",
                "startPage": "1",
                "display": str(display),
                "keyword": word,
                "regDate": "D-3",
                "sortOrderBy": "DESC",
            }
            try:
                resp = polite_get(session, WORK24_API_URL, params=params, config=config, retries=1)
            except CollectorError:
                if first_request:
                    raise
                break
            first_request = False

            if resp.status_code >= 400:
                raise CollectorError(f"Work24 API HTTP {resp.status_code}")
            try:
                jobs = parse_work24_xml(resp.text, category)
            except CollectorError:
                if first_request:
                    raise
                break
            for posting in jobs:
                collected.setdefault(posting.uid(), posting)
            if idx < len(queries) - 1:
                polite_sleep(config)

        return list(collected.values())[: max(1, limit) * 3]
