"""Agentic job pipeline: classify -> filter -> enrich -> dedupe -> rank.

Two engines work together:

* **LLM engine** – Google Gemini free tier (REST) or Groq free tier
  (OpenAI-compatible).  It classifies each posting into ``IT`` / ``Business``
  / ``English Teaching`` / ``Skip``, scores relevance, extracts fields and
  writes a 1–2 line summary in the configured post language.
* **Rule engine** – deterministic keyword/regex fallback that always runs
  (as the baseline and whenever no API key is configured or the LLM call
  fails / is rate-limited).  This keeps dry-runs and unit tests offline-safe.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

import requests

from .config import Config, VALID_CATEGORIES
from .models import JobPosting, OTHER_CATEGORY
from .taxonomy import (
    CATEGORY_KEYWORDS,
    CATEGORY_THRESHOLD,
    HINT_BONUS,
    category_keyword_scores,
    clean_snippet,
    find_foreigner_note,
    matched_keywords,
    normalize_region,
    translate_title_rule_based,
)

logger = logging.getLogger("korea_job_agent.agent")

CATEGORY_ORDER: tuple[str, ...] = ("IT", "Business", "English Teaching")
SKIP_CATEGORY = "Skip"

# ---------------------------------------------------------------------------
# Section 1 — Rule-based classifier & enricher
# ---------------------------------------------------------------------------

_EXPERIENCE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"신입\s*[·/&,]\s*경력|신입\s*경력"), "신입·경력"),
    (re.compile(r"경력\s*무관|경력무관"), "경력무관"),
    (re.compile(r"경력\s*(\d+)\s*[~\-]\s*(\d+)\s*년"), r"경력 \1~\2년"),
    (re.compile(r"경력\s*(\d+)\s*년\s*(이상|↑|\+)"), r"경력 \1년 이상"),
    (re.compile(r"(\d+)\s*[~\-]\s*(\d+)\s*년\s*(경력|이상)?"), r"경력 \1~\2년"),
    (re.compile(r"(\d+)\s*년\s*이상"), r"경력 \1년 이상"),
    (re.compile(r"신입(?!\s*[·/&,]\s*경력)"), "신입"),
    (re.compile(r"entry[\s-]?level|new\s?grad", re.IGNORECASE), "Entry-level"),
    (re.compile(r"(\d+)\s*\+\s*years?", re.IGNORECASE), r"\1+ years experience"),
    (re.compile(r"(\d+)\s*[-~]\s*(\d+)\s*years?", re.IGNORECASE), r"\1-\2 years experience"),
    (re.compile(r"\b(?:experienced|career)\b", re.IGNORECASE), "Experienced"),
]

_DEGREE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"학력\s*무관|학력무관"), "학력무관"),
    (re.compile(r"초대졸|전문대\s*졸"), "초대졸"),
    (re.compile(r"대졸\s*\(4년\)|4년제\s*대졸|대학교\s*졸업|대졸"), "대졸"),
    (re.compile(r"석사"), "석사"),
    (re.compile(r"박사"), "박사"),
    (re.compile(r"고졸|고등학교\s*졸업"), "고졸"),
    (re.compile(r"bachelor", re.IGNORECASE), "Bachelor"),
    (re.compile(r"master'?s", re.IGNORECASE), "Master"),
    (re.compile(r"\bph\.?d\b|doctorate", re.IGNORECASE), "PhD"),
    (re.compile(r"any\s+degree|education\s+irrelevant", re.IGNORECASE), "Any"),
]

_SALARY_RE = re.compile(
    r"(연봉|월급|월\s?급여|급여|시급|일급|年薪|salary|KRW|₩)\s*[:：]?\s*"
    r"[0-9,\.]+\s*(만\s?원|원|million|M|k)?(?:\s*[~\-]\s*[0-9,\.]+\s*(만\s?원|원|million)?)?",
    re.IGNORECASE,
)

_DEADLINE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"~\s*(\d{1,2})[./](\d{1,2})"), r"~\1/\2"),
    (re.compile(r"마감\s*일?[:：]?\s*(\d{4}[.\-/]\d{1,2}[.\-/]\d{1,2})"), r"~\1"),
    (re.compile(r"(\d{4})[.\-](\d{1,2})[.\-](\d{1,2})\s*(마감|까지)"), r"~\1.\2.\3"),
    (re.compile(r"\bD\s*-\s*(\d+)\b"), r"D-\1"),
    (re.compile(r"채용\s*시\s*까지|채용시까지"), "채용시까지"),
    (re.compile(r"상시\s*채용|상시모집"), "상시채용"),
    (re.compile(r"수시\s*채용|수시모집"), "수시채용"),
]


def _posting_text(posting: JobPosting) -> str:
    parts = [
        posting.title,
        posting.company,
        posting.region,
        posting.experience,
        posting.degree,
        posting.salary,
        posting.deadline,
        " ".join(posting.tags),
        posting.raw_text,
    ]
    return "\n".join(p for p in parts if p)


def classify_with_rules(posting: JobPosting) -> tuple[str, int, str]:
    """Return ``(category, score, reason)`` using deterministic keywords."""
    text = _posting_text(posting)
    scores = category_keyword_scores(text)
    hint_weight = max(0, int(getattr(posting, "hint_weight", HINT_BONUS) or 0))
    if posting.category_hint in scores:
        scores[posting.category_hint] += hint_weight

    best_cat = OTHER_CATEGORY
    best_score = 0
    # Tie-break: hint match first, then canonical order.
    ranked = sorted(
        scores.items(),
        key=lambda kv: (kv[1], kv[0] == posting.category_hint, -CATEGORY_ORDER.index(kv[0])),
        reverse=True,
    )
    if ranked:
        best_cat, best_score = ranked[0]

    if best_score < CATEGORY_THRESHOLD:
        return SKIP_CATEGORY, 0, "no matching category keywords"

    raw_points = category_keyword_scores(text).get(best_cat, 0)
    note = find_foreigner_note(text)
    score = 42 + min(30, raw_points * 3)
    if note:
        score += 12
    if posting.deadline:
        score += 5
    if posting.salary:
        score += 5
    if posting.category_hint == best_cat:
        score += 3
    score = max(0, min(98, score))
    hits = matched_keywords(text, best_cat, limit=4)
    reason = "keywords: " + ", ".join(hits) if hits else f"category hint: {best_cat}"
    return best_cat, score, reason


def _extract_first(patterns: list[tuple[re.Pattern[str], str]], text: str) -> str:
    for pattern, replacement in patterns:
        m = pattern.search(text)
        if m:
            return m.expand(replacement).strip()
    return ""


def _extract_region_from_text(text: str) -> str:
    # Only trust strong province/city matches, not stray words.
    region = normalize_region(text)
    if region and region != text.strip():
        return region
    return ""


def _compose_summary_rule(posting: JobPosting, lang: str) -> str:
    company = posting.company.strip() or "The company"
    role = (posting.title_en or posting.title).strip() or "this role"
    region = posting.region.strip() or "Korea"

    if lang == "ko":
        first = f"{company}에서 {region} 지역 {role} 채용 중입니다."
        labels = ("경력", "급여", "마감")
    elif lang == "uz":
        first = f"{company} kompaniyasi {region}da {role} lavozimiga xodim qidirmoqda."
        labels = ("Tajriba", "Maosh", "Muddat")
    else:  # en and uz_mix (frame is Uzbek, item content English)
        article = "an" if role[:1].lower() in "aeiou" else "a"
        first = f"{company} is hiring {article} {role} in {region}."
        labels = ("Experience", "Salary", "Deadline")

    pairs = [
        (labels[0], posting.experience),
        (labels[1], posting.salary),
        (labels[2], posting.deadline),
    ]
    extras = [(label, value) for label, value in pairs if value][:2]
    if not extras:
        return first
    second = " · ".join(f"{label}: {val}" for label, val in extras)
    return f"{first} {second}."


def enrich_with_rules(posting: JobPosting, lang: str, category: str | None = None) -> JobPosting:
    """Fill any missing fields of ``posting`` with deterministic regex extraction."""
    text = _posting_text(posting)
    cat = category or posting.category

    if posting.region and "(" not in posting.region:
        posting.region = normalize_region(posting.region)
    if not posting.region:
        posting.region = _extract_region_from_text(text)

    if not posting.experience:
        posting.experience = _extract_first(_EXPERIENCE_PATTERNS, text)
    if not posting.degree:
        posting.degree = _extract_first(_DEGREE_PATTERNS, text)
    if not posting.salary:
        m = _SALARY_RE.search(text)
        if m:
            posting.salary = clean_snippet(m.group(0), max_len=40)
    if not posting.deadline:
        posting.deadline = _extract_first(_DEADLINE_PATTERNS, text)

    if not posting.tags and cat in CATEGORY_KEYWORDS:
        posting.tags = matched_keywords(text, cat, limit=6)
    elif cat in CATEGORY_KEYWORDS:
        merged = list(posting.tags)
        for kw in matched_keywords(text, cat, limit=6):
            if kw not in merged and len(merged) < 8:
                merged.append(kw)
        posting.tags = merged

    if not posting.foreigner_friendly_note:
        posting.foreigner_friendly_note = find_foreigner_note(text)
    if not posting.title_en:
        posting.title_en = translate_title_rule_based(posting.title)
    if not posting.key_snippet and posting.raw_text:
        residual = posting.raw_text.replace(posting.title or "", " ").replace(posting.company or "", " ")
        if len(residual.strip()) >= 40:
            posting.key_snippet = clean_snippet(posting.raw_text, max_len=150)
    if not posting.summary:
        posting.summary = _compose_summary_rule(posting, lang)
    return posting


def apply_rule_classification(posting: JobPosting, lang: str) -> JobPosting:
    """Classify + enrich a posting purely with rules."""
    category, score, reason = classify_with_rules(posting)
    posting.category = category if category != SKIP_CATEGORY else OTHER_CATEGORY
    posting.score = score
    posting.reason = reason
    if category != SKIP_CATEGORY:
        enrich_with_rules(posting, lang, category=category)
    return posting


# ---------------------------------------------------------------------------
# Section 2 — LLM client (Gemini REST + Groq OpenAI-compatible)
# ---------------------------------------------------------------------------

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"


class LLMError(RuntimeError):
    pass


_LANG_INSTRUCTIONS = {
    "uz_mix": (
        "Write \"summary\" in clear, simple ENGLISH (1–2 short sentences). "
        "\"title_en\" must be a concise natural English job title."
    ),
    "en": (
        "Write \"summary\" in clear, simple ENGLISH (1–2 short sentences). "
        "\"title_en\" must be a concise natural English job title."
    ),
    "uz": (
        "Write \"summary\" in Latin-script UZBEK (1–2 short sentences). "
        "\"title_en\" must be a concise natural English job title."
    ),
    "ko": (
        "Write \"summary\" in concise KOREAN (1–2 sentences). "
        "\"title_en\" must be a concise natural English job title."
    ),
}

SYSTEM_PROMPT = """You are an agentic job-posting analyst for a public Korean job channel that covers ALL of South Korea.
You receive raw job postings scraped from Korean job boards (mostly Korean text, sometimes English).

For EVERY posting decide exactly one category:
- "IT": software, web/mobile/app development, AI/ML/data, cloud/devops/security, QA, game dev, embedded, and engineering roles (mechanical/electrical/robotics).
- "Business": marketing, sales, business development, strategy, finance/accounting, HR, operations, trade/logistics/procurement, customer service, retail MD, admin/office, PM/PO/consulting.
- "English Teaching": English teacher/instructor, native English speaker, ESL/EFL, hagwon/어학원, IELTS/TOEFL/TESOL instructor roles.
- "Skip": anything else (food service, manual labor, unrelated, spam, unclear, commission-only/unpaid).

Rules:
1. Never invent facts. If a field is not stated in the posting, return "" for it.
2. "score" is an integer 0–100: relevance and appeal for a broad job-seeking audience in Korea. Clear, legitimate roles score higher; roles that explicitly welcome foreigners/English speakers get a small boost.
3. "foreigner_friendly_note": short English note ONLY if the posting mentions a visa, foreign applicants, English-speaking workplace, or "no Korean required"; otherwise "".
4. Keep the original Korean company name and title as given; put an English title in "title_en".
5. "tags": up to 5 short skill/field tags (Korean or English as in the posting).
6. Return STRICT JSON only, no markdown, no commentary, in this exact shape:
{"results": [{"id": "...", "category": "IT", "score": 82, "title_en": "...", "summary": "...", "region": "...", "experience": "...", "degree": "...", "salary": "...", "deadline": "...", "tags": ["..."], "foreigner_friendly_note": "", "reason": "..."}]}
7. Return one result object for every input posting id, in the same order."""


def _extract_json(text: str) -> dict[str, Any]:
    if not text:
        raise LLMError("empty LLM response")
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("LLM response did not contain JSON")
        try:
            data = json.loads(stripped[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError(f"invalid JSON from LLM: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("LLM JSON is not an object")
    return data


def _posting_payload(posting: JobPosting) -> dict[str, Any]:
    return {
        "id": posting.uid(),
        "source": posting.source,
        "category_hint": posting.category_hint if posting.category_hint != OTHER_CATEGORY else "",
        "title": posting.title,
        "company": posting.company,
        "region": posting.region,
        "experience": posting.experience,
        "degree": posting.degree,
        "salary": posting.salary,
        "deadline": posting.deadline,
        "tags": posting.tags[:6],
        "text": clean_snippet(posting.raw_text, max_len=1100),
    }


def build_llm_prompt(postings: list[JobPosting], lang: str) -> str:
    payload = [_posting_payload(p) for p in postings]
    instruction = _LANG_INSTRUCTIONS.get(lang, _LANG_INSTRUCTIONS["en"])
    return (
        f"{instruction}\n\n"
        f"Classify and enrich these {len(postings)} job postings. Return JSON with a "
        f"\"results\" array containing one object per posting id.\n\n"
        f"POSTINGS JSON:\n{json.dumps(payload, ensure_ascii=False)}"
    )


class LLMClient:
    """Thin synchronous client for free LLM tiers (Gemini / Groq)."""

    def __init__(self, config: Config, session: requests.Session | None = None):
        self.config = config
        self.provider = config.resolved_provider
        self.session = session or requests.Session()

    @property
    def available(self) -> bool:
        return self.provider in ("gemini", "groq")

    def _call_gemini(self, prompt: str) -> str:
        url = GEMINI_ENDPOINT.format(model=self.config.gemini_model)
        body = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
                "maxOutputTokens": 4096,
            },
        }
        resp = self.session.post(
            url,
            params={"key": self.config.gemini_api_key},
            json=body,
            timeout=self.config.llm_timeout_seconds,
        )
        if resp.status_code == 429:
            raise LLMError("Gemini rate limit (429)")
        if resp.status_code >= 400:
            raise LLMError(f"Gemini HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(part.get("text", "") for part in parts)
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected Gemini response shape: {exc}") from exc

    def _call_groq(self, prompt: str) -> str:
        url = GROQ_ENDPOINT
        headers = {"Authorization": f"Bearer {self.config.groq_api_key}"}
        body = {
            "model": self.config.groq_model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
        resp = self.session.post(
            url, headers=headers, json=body, timeout=self.config.llm_timeout_seconds
        )
        if resp.status_code == 429:
            raise LLMError("Groq rate limit (429)")
        if resp.status_code >= 400:
            raise LLMError(f"Groq HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected Groq response shape: {exc}") from exc

    def _call(self, prompt: str) -> str:
        if self.provider == "gemini":
            return self._call_gemini(prompt)
        if self.provider == "groq":
            return self._call_groq(prompt)
        raise LLMError("no LLM provider configured")

    def analyze_batch(self, postings: list[JobPosting], lang: str) -> dict[str, dict[str, Any]]:
        """Return ``{posting_uid: result_dict}`` for the batch (raises LLMError)."""
        prompt = build_llm_prompt(postings, lang)
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                raw = self._call(prompt)
                data = _extract_json(raw)
                results = data.get("results")
                if not isinstance(results, list):
                    raise LLMError("LLM JSON missing 'results' array")
                out: dict[str, dict[str, Any]] = {}
                for item in results:
                    if not isinstance(item, dict) or not item.get("id"):
                        continue
                    out[str(item["id"])] = item
                return out
            except (LLMError, requests.RequestException) as exc:
                last_error = exc
                if "rate limit" in str(exc).lower() and attempt == 0:
                    time.sleep(2.0)
                    continue
                break
        raise LLMError(str(last_error) if last_error else "LLM call failed")


def _normalize_llm_string(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v).strip() for v in value if str(v).strip())
    return re.sub(r"\s+", " ", str(value)).strip()


def apply_llm_result(posting: JobPosting, result: dict[str, Any]) -> None:
    """Merge one LLM result object onto a posting (rule baseline already applied)."""
    raw_cat = _normalize_llm_string(result.get("category"))
    cat_lookup = {c.lower(): c for c in CATEGORY_ORDER}
    cat_lookup["skip"] = SKIP_CATEGORY
    cat = cat_lookup.get(raw_cat.lower())
    if cat is not None:
        posting.category = OTHER_CATEGORY if cat == SKIP_CATEGORY else cat

    raw_score = result.get("score")
    if raw_score is None:
        raw_score = posting.score
    try:
        score = int(float(raw_score))
        if posting.category == OTHER_CATEGORY:
            posting.score = 0
        elif score <= 0 and posting.score <= 0:
            posting.score = 55  # LLM picked a valid category but omitted the score
        else:
            posting.score = max(0, min(100, score))
    except (TypeError, ValueError):
        pass

    for field_name in (
        "title_en",
        "summary",
        "experience",
        "degree",
        "salary",
        "deadline",
        "foreigner_friendly_note",
        "reason",
    ):
        value = _normalize_llm_string(result.get(field_name))
        if value:
            setattr(posting, field_name, value)

    region = _normalize_llm_string(result.get("region"))
    if region:
        posting.region = normalize_region(region) if "(" not in region else region

    tags = result.get("tags")
    if isinstance(tags, list):
        merged = list(posting.tags)
        for tag in tags:
            tag_str = _normalize_llm_string(tag)
            if tag_str and tag_str not in merged and len(merged) < 8:
                merged.append(tag_str)
        posting.tags = merged


# ---------------------------------------------------------------------------
# Section 3 — Full agent pipeline
# ---------------------------------------------------------------------------


@dataclass
class AgentStats:
    collected: int = 0
    kept: int = 0
    skipped: int = 0
    duplicates: int = 0
    llm_provider: str = "rule"
    llm_calls: int = 0
    llm_failures: int = 0
    llm_jobs: int = 0
    rule_fallback_jobs: int = 0
    per_category: dict[str, int] = field(default_factory=dict)


def _dedupe_postings(postings: Iterable[JobPosting]) -> tuple[list[JobPosting], int]:
    """Remove duplicates by uid, URL and loose company+title key (keep best score)."""
    kept: list[JobPosting] = []
    index_by_key: dict[str, int] = {}
    removed = 0
    for posting in postings:
        keys = [f"uid:{posting.uid()}"]
        url_key = posting.url_key()
        if url_key:
            keys.append(f"url:{url_key}")
        content = posting.content_key()
        if content.strip("|"):
            keys.append(f"content:{content}")
        existing_idx = next((index_by_key[k] for k in keys if k in index_by_key), None)
        if existing_idx is not None:
            removed += 1
            existing = kept[existing_idx]
            if posting.score > existing.score:
                kept[existing_idx] = posting
                for k in keys:
                    index_by_key[k] = existing_idx
            continue
        idx = len(kept)
        kept.append(posting)
        for k in keys:
            index_by_key[k] = idx
    return kept, removed


def run_agent(
    postings: list[JobPosting],
    config: Config,
    *,
    llm_client: LLMClient | None = None,
    force_rule: bool = False,
) -> tuple[dict[str, list[JobPosting]], AgentStats]:
    """Run classify -> filter -> enrich -> dedupe -> rank and return jobs per category."""
    lang = config.lang
    stats = AgentStats(collected=len(postings))

    client = None if force_rule else (llm_client or LLMClient(config))
    use_llm = bool(client and client.available)
    stats.llm_provider = client.provider if use_llm and client else "rule"

    # ---- 1. Rule baseline (always applied first; also the offline fallback)
    for posting in postings:
        apply_rule_classification(posting, lang)

    # ---- 2. LLM classification & enrichment in small sequential batches
    if use_llm and client is not None:
        batch_size = max(1, config.llm_batch_size)
        used_count = 0
        targets: list[JobPosting] = postings
        max_llm = max(0, int(getattr(config, "llm_max_jobs", 60)))
        if max_llm and len(postings) > max_llm:
            # Pre-rank by the rule baseline so the most promising postings get LLM analysis.
            targets = sorted(postings, key=lambda p: p.score, reverse=True)[:max_llm]
            logger.info("LLM budget: analyzing top %d/%d postings", len(targets), len(postings))
        for start in range(0, len(targets), batch_size):
            batch = targets[start : start + batch_size]
            if not batch:
                continue
            stats.llm_calls += 1
            try:
                results = client.analyze_batch(batch, lang)
            except LLMError as exc:
                stats.llm_failures += 1
                stats.rule_fallback_jobs += len(batch)
                logger.warning("LLM batch failed (%s); using rule fallback for %d jobs", exc, len(batch))
                continue
            for posting in batch:
                result = results.get(posting.uid())
                if result:
                    apply_llm_result(posting, result)
                    used_count += 1
        stats.llm_jobs = used_count

    # ---- 3. Filter: valid category + minimum relevance score
    filtered: list[JobPosting] = []
    for posting in postings:
        if posting.category in VALID_CATEGORIES and posting.score >= config.min_score:
            filtered.append(posting)
        else:
            stats.skipped += 1

    # ---- 4. Enrich anything still missing (LLM may have left blanks)
    for posting in filtered:
        enrich_with_rules(posting, lang, category=posting.category)
        # Ensure score / reason are set even with rule-only mode
        if posting.score <= 0:
            posting.score = 50

    # ---- 5. Deduplicate (in-run)
    deduped, removed = _dedupe_postings(filtered)
    stats.duplicates = removed

    # ---- 6. Rank & cap: per-category cap + round-robin total cap
    by_cat: dict[str, list[JobPosting]] = {cat: [] for cat in CATEGORY_ORDER}
    for posting in deduped:
        by_cat[posting.category].append(posting)

    def sort_key(p: JobPosting) -> tuple[int, int, str]:
        deadline_bonus = 1 if p.deadline and any(k in p.deadline for k in ("~", "D-")) else 0
        return (-p.score, -deadline_bonus, p.deadline or "9999")

    for cat in CATEGORY_ORDER:
        by_cat[cat].sort(key=sort_key)
        by_cat[cat] = by_cat[cat][: max(0, config.max_per_category)]

    selected: dict[str, list[JobPosting]] = {cat: [] for cat in CATEGORY_ORDER}
    total_cap = max(0, config.max_posts_per_day)
    total = 0
    # Round-robin across categories (IT -> Business -> English Teaching)
    while total < total_cap:
        progressed = False
        for cat in CATEGORY_ORDER:
            if total >= total_cap:
                break
            if len(selected[cat]) < len(by_cat[cat]):
                selected[cat].append(by_cat[cat][len(selected[cat])])
                total += 1
                progressed = True
        if not progressed:
            break

    # Preserve round-robin ranking inside each category (already score-sorted)
    result = {cat: selected[cat] for cat in CATEGORY_ORDER if selected[cat]}
    stats.kept = total
    stats.per_category = {cat: len(jobs) for cat, jobs in result.items()}
    return result, stats
