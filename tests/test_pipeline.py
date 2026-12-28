"""Offline unit + integration tests for Korea Job Agent (no network needed)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.agent import (
    LLMClient,
    LLMError,
    SYSTEM_PROMPT,
    _extract_json,
    apply_llm_result,
    apply_rule_classification,
    build_llm_prompt,
    classify_with_rules,
    enrich_with_rules,
    run_agent,
)
from src.collectors import BaseCollector
from src.collectors.base import CollectorError
from src.collectors.jobkorea_web import parse_jobkorea_html
from src.collectors.saramin_api import parse_saramin_api_payload
from src.collectors.saramin_web import parse_saramin_html
from src.collectors.wanted_api import (
    apply_wanted_detail,
    format_wanted_experience,
    parse_wanted_item,
)
from src.collectors.work24_api import parse_work24_xml
from src.config import Config, VALID_CATEGORIES, normalize_lang
from src.main import run_pipeline
from src.models import JobPosting
from src.storage import SeenStore
from src.telegram_publisher import (
    DigestMessage,
    PublishResult,
    build_job_block,
    format_digest,
    format_digest_messages,
    telegram_length,
)


# ---------------------------------------------------------------------------
# Helpers & fixtures
# ---------------------------------------------------------------------------
def make_job(
    jid: str,
    title: str,
    company: str = "테스트컴퍼니",
    *,
    category_hint: str = "Other",
    raw_text: str = "",
    source: str = "wanted",
    url: str | None = None,
    **kwargs,
) -> JobPosting:
    return JobPosting(
        id=jid,
        source=source,
        title=title,
        company=company,
        url=url or f"https://example.com/jobs/{jid}",
        category_hint=category_hint,
        raw_text=raw_text,
        **kwargs,
    )


class FakeCollector(BaseCollector):
    def __init__(self, name: str, jobs: list[JobPosting]):
        self.name = name
        self._jobs = jobs

    def collect(self, limit: int, config: Config) -> list[JobPosting]:
        return list(self._jobs[:limit])


class RecordingPublisher:
    """Fake Telegram publisher for tests (simulates a successful real run)."""

    def __init__(self, fail_categories: set[str] | None = None):
        self.calls: list[list[DigestMessage]] = []
        self.fail_categories = fail_categories or set()

    def publish(self, messages: list[DigestMessage], digest_date: str) -> PublishResult:
        self.calls.append(list(messages))
        sent = {m.category for m in messages if m.category not in self.fail_categories}
        failed = {m.category for m in messages if m.category in self.fail_categories}
        return PublishResult(
            dry_run=False,
            sent=sum(1 for m in messages if m.category not in self.fail_categories),
            failed=sum(1 for m in messages if m.category in self.fail_categories),
            total=len(messages),
            sent_categories=sent,
            failed_categories=failed,
        )


class FakeLLM:
    """Duck-typed LLM client for testing the LLM merge + fallback paths."""

    def __init__(self, results_by_title: dict[str, dict] | None = None, fail: bool = False):
        self.provider = "gemini"
        self.available = True
        self.results_by_title = results_by_title or {}
        self.fail = fail
        self.calls = 0

    def analyze_batch(self, postings, lang):
        self.calls += 1
        if self.fail:
            raise LLMError("Gemini rate limit (429)")
        out = {}
        for posting in postings:
            if posting.title in self.results_by_title:
                out[posting.uid()] = dict(self.results_by_title[posting.title], id=posting.uid())
        return out


def sample_jobs() -> list[JobPosting]:
    return [
        make_job(
            "wanted:it-1",
            "백엔드 개발자 (Python/Django)",
            "테크스타트업",
            raw_text=(
                "경력 3~5년 · 대졸 · 연봉 4500만원 · ~01/31 · 서울 강남구 · "
                "F-2 비자 우대 · Python, Django, AWS 백엔드 API 개발"
            ),
        ),
        make_job(
            "saramin_web:it-1-dup",
            "백엔드 개발자 (Python/Django)",
            "테크스타트업",
            source="saramin_web",
            raw_text="경력 3~5년 Python Django 백엔드 개발",
        ),
        make_job(
            "wanted:biz-1",
            "퍼포먼스 마케터",
            "마케팅에이전시",
            raw_text="경력 2~4년 · 대졸 · ~02/15 · 서울 서초구 · Google Ads, Meta 퍼포먼스 마케팅 운영",
        ),
        make_job(
            "wanted:eng-1",
            "아이엘츠 원어민 강사",
            "어학원",
            raw_text="경력 1년 이상 · 학력무관 · 원어민 강사 · F-4 비자 우대 · IELTS Speaking 수업",
        ),
        make_job(
            "wanted:skip-1",
            "주방 보조원",
            "식당",
            raw_text="시간제 · 주방 설거지 및 청소 보조",
        ),
    ]


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def test_config_defaults_and_provider_resolution():
    cfg = Config.from_env({})
    assert cfg.post_lang == "uz_mix"
    assert cfg.lang == "uz_mix"
    assert cfg.resolved_provider == "rule"
    assert cfg.max_per_category == 6
    assert cfg.dry_run is False

    assert Config.from_env({"GEMINI_API_KEY": "k"}).resolved_provider == "gemini"
    assert Config.from_env({"GROQ_API_KEY": "k"}).resolved_provider == "groq"
    assert (
        Config.from_env({"GEMINI_API_KEY": "g", "GROQ_API_KEY": "x"}).resolved_provider == "gemini"
    )
    assert (
        Config.from_env({"LLM_PROVIDER": "groq", "GROQ_API_KEY": "k"}).resolved_provider == "groq"
    )
    # Explicit provider without its key safely degrades to rules
    assert Config.from_env({"LLM_PROVIDER": "gemini"}).resolved_provider == "rule"


def test_config_lang_and_env_overrides():
    assert normalize_lang("uz") == "uz"
    assert normalize_lang("UZBEK") == "uz"
    assert normalize_lang("english") == "en"
    assert normalize_lang("korean") == "ko"
    assert normalize_lang("??") == "uz_mix"

    cfg = Config.from_env(
        {
            "POST_LANG": "ko",
            "MAX_PER_CATEGORY": "4",
            "MAX_POSTS_PER_DAY": "12",
            "DRY_RUN": "true",
            "TELEGRAM_BOT_TOKEN": "tok",
        }
    )
    assert cfg.lang == "ko"
    assert cfg.max_per_category == 4
    assert cfg.max_posts_per_day == 12
    assert cfg.dry_run is True
    assert cfg.telegram_bot_token == "tok"

    cfg2 = cfg.with_overrides(post_lang="en", max_posts_per_day=3)
    assert cfg2.lang == "en"
    assert cfg2.max_posts_per_day == 3
    assert cfg.max_posts_per_day == 12  # original untouched
    with pytest.raises(AttributeError):
        cfg.with_overrides(no_such_field=1)


# ---------------------------------------------------------------------------
# Rule-based classifier & enrichment
# ---------------------------------------------------------------------------
def test_rule_classifier_handles_all_three_categories_and_skip():
    it = make_job("x:1", "백엔드 개발자 (Python/Django)", raw_text="Python, Django, AWS API 개발")
    biz = make_job("x:2", "퍼포먼스 마케터", raw_text="Google Ads 마케팅 운영, 매출 분석")
    eng = make_job("x:3", "아이엘츠 원어민 강사", raw_text="원어민 강사, IELTS 수업, F-4 비자 우대")
    skip = make_job("x:4", "주방 보조원", raw_text="시간제 주방 설거지 및 청소 보조")

    assert classify_with_rules(it)[0] == "IT"
    assert classify_with_rules(biz)[0] == "Business"
    assert classify_with_rules(eng)[0] == "English Teaching"
    assert classify_with_rules(skip)[0] == "Skip"

    for job in (it, biz, eng):
        _, score, _ = classify_with_rules(job)
        assert 45 <= score <= 100
    assert classify_with_rules(skip)[1] == 0


def test_rule_hint_weight_respected():
    # Wanted-tagged IT job whose text mentions business words is still IT when hinted strongly
    job = make_job(
        "wanted:1",
        "Junior FDE",
        category_hint="IT",
        hint_weight=8,
        raw_text="고객 현장 운영, 유통 매장 문제 해결, 개발 및 배포",
    )
    assert classify_with_rules(job)[0] == "IT"

    # A fuzzy teaching search result with a marketing title stays Business
    fuzzy = make_job(
        "wanted:2",
        "영어권 마케터",
        category_hint="English Teaching",
        hint_weight=2,
        raw_text="글로벌 마케팅, 콘텐츠 기획",
    )
    assert classify_with_rules(fuzzy)[0] == "Business"


def test_rule_enrichment_extracts_fields_and_summary():
    job = make_job(
        "wanted:10",
        "백엔드 개발자",
        "테크스타트업",
        raw_text=(
            "경력 3~5년 · 대졸 · 연봉 3500~4500만원 · ~01/15 · 서울 강남구 · "
            "F-2 비자 우대 · Python/Django 백엔드 API 개발, 영어 우대"
        ),
    )
    apply_rule_classification(job, "uz_mix")

    assert job.category == "IT"
    assert job.experience == "경력 3~5년"
    assert job.degree == "대졸"
    assert "연봉" in job.salary and "만원" in job.salary
    assert job.deadline == "~01/15"
    assert job.region == "Seoul (서울)"
    assert "F-2" in job.foreigner_friendly_note
    assert job.title_en == "Backend Developer"
    assert job.key_snippet and "Python" in job.key_snippet
    assert "테크스타트업" in job.summary
    assert "Backend Developer" in job.summary
    assert "Seoul" in job.summary
    assert job.tags


@pytest.mark.parametrize(
    "lang,expected_fragment",
    [
        ("uz_mix", "is hiring"),
        ("en", "is hiring"),
        ("uz", "xodim qidirmoqda"),
        ("ko", "채용 중입니다"),
    ],
)
def test_summary_language_variants(lang, expected_fragment):
    job = make_job(
        "wanted:11",
        "백엔드 개발자",
        "테크스타트업",
        raw_text="경력 3년 이상 · 서울 강남구 · Python",
    )
    enrich_with_rules(job, lang, category="IT")
    assert expected_fragment in job.summary


def test_apply_llm_result_merges_and_handles_skip():
    job = make_job("wanted:12", "Customer Hero", "Acme", raw_text="Help users onboard")
    apply_rule_classification(job, "en")
    assert job.category == "Other"  # rule cannot classify it

    apply_llm_result(
        job,
        {
            "id": job.uid(),
            "category": "Business",
            "score": 82,
            "title_en": "Customer Success Hero",
            "summary": "Acme is hiring a Customer Hero in Seoul.",
            "region": "서울",
            "experience": "경력무관",
            "tags": ["Customer Success", "Onboarding"],
            "foreigner_friendly_note": "English-friendly workplace",
        },
    )
    assert job.category == "Business"
    assert job.score == 82
    assert job.title_en == "Customer Success Hero"
    assert job.summary.startswith("Acme is hiring")
    assert job.region == "Seoul (서울)"
    assert "Onboarding" in job.tags
    assert job.foreigner_friendly_note == "English-friendly workplace"

    # Valid category but missing score gets a safe default score instead of 0
    job2 = make_job("wanted:13", "알 수 없는 직무", "Beta")
    apply_rule_classification(job2, "en")
    apply_llm_result(job2, {"category": "IT", "summary": "Beta is hiring."})
    assert job2.category == "IT"
    assert job2.score >= 55

    # Skip removes the posting from category
    job3 = make_job("wanted:14", "주방 보조", "Gamma")
    apply_rule_classification(job3, "en")
    apply_llm_result(job3, {"category": "Skip", "score": 10})
    assert job3.category == "Other"
    assert job3.score == 0


def test_llm_prompt_and_json_extraction():
    prompt = build_llm_prompt(sample_jobs()[:2], "uz_mix")
    assert "English Teaching" in SYSTEM_PROMPT and "Skip" in SYSTEM_PROMPT
    assert "ENGLISH" in prompt
    assert "POSTINGS JSON" in prompt
    data = _extract_json('```json\n{"results": [{"id": "a", "category": "IT"}]}\n```')
    assert data["results"][0]["category"] == "IT"
    with pytest.raises(LLMError):
        _extract_json("no json here")


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)[:200]

    def json(self):
        return self._payload


class _FakeHTTPSession:
    """Captures the HTTP request shape for Gemini/Groq clients (no network)."""

    def __init__(self, response: _FakeResponse):
        self.response = response
        self.calls: list[dict] = []

    def post(self, url, params=None, json=None, headers=None, timeout=None):  # noqa: A002
        self.calls.append({"url": url, "params": params, "json": json, "headers": headers})
        return self.response


def test_gemini_and_groq_client_request_shapes():
    jobs = [make_job("wanted:g1", "백엔드 개발자", raw_text="Python Django")]
    llm_json = json.dumps(
        {
            "results": [
                {"id": "wanted:g1", "category": "IT", "score": 88, "title_en": "Backend Developer", "summary": "Acme is hiring a Backend Developer in Seoul."}
            ]
        },
        ensure_ascii=False,
    )

    # --- Gemini REST shape
    gemini_resp = _FakeResponse(
        200, {"candidates": [{"content": {"parts": [{"text": llm_json}]}}]}
    )
    gemini_session = _FakeHTTPSession(gemini_resp)
    gemini_cfg = Config.from_env({"GEMINI_API_KEY": "test-key", "LLM_PROVIDER": "gemini"})
    gemini = LLMClient(gemini_cfg, session=gemini_session)
    assert gemini.available is True and gemini.provider == "gemini"
    out = gemini.analyze_batch(jobs, "uz_mix")
    assert out["wanted:g1"]["category"] == "IT"
    call = gemini_session.calls[0]
    assert call["url"].endswith("/models/gemini-2.5-flash:generateContent")
    assert call["params"] == {"key": "test-key"}
    assert call["json"]["generationConfig"]["responseMimeType"] == "application/json"
    assert "English Teaching" in call["json"]["system_instruction"]["parts"][0]["text"]

    # --- Groq OpenAI-compatible shape
    groq_resp = _FakeResponse(200, {"choices": [{"message": {"content": llm_json}}]})
    groq_session = _FakeHTTPSession(groq_resp)
    groq_cfg = Config.from_env({"GROQ_API_KEY": "gsk-test", "LLM_PROVIDER": "groq"})
    groq = LLMClient(groq_cfg, session=groq_session)
    assert groq.available is True and groq.provider == "groq"
    out2 = groq.analyze_batch(jobs, "en")
    assert out2["wanted:g1"]["summary"].startswith("Acme")
    gcall = groq_session.calls[0]
    assert gcall["url"].endswith("/openai/v1/chat/completions")
    assert gcall["headers"]["Authorization"] == "Bearer gsk-test"
    assert gcall["json"]["response_format"] == {"type": "json_object"}

    # --- HTTP error -> LLMError (agent then falls back to rules)
    err_session = _FakeHTTPSession(_FakeResponse(500, {"error": "boom"}))
    err_client = LLMClient(gemini_cfg, session=err_session)
    with pytest.raises(LLMError):
        err_client.analyze_batch(jobs, "uz_mix")

    # --- No key -> provider resolves to rule and is not "available"
    rule_client = LLMClient(Config.from_env({}), session=_FakeHTTPSession(gemini_resp))
    assert rule_client.provider == "rule" and rule_client.available is False


# ---------------------------------------------------------------------------
# Agent pipeline: dedupe, ranking, caps, LLM merge + fallback
# ---------------------------------------------------------------------------
def test_agent_dedupes_by_uid_url_and_company_title():
    a = make_job("wanted:dup-a", "백엔드 개발자", "테크스타트업", raw_text="Python Django 백엔드 개발")
    b = make_job("saramin_web:dup-b", "백엔드 개발자", "테크스타트업", raw_text="Python Django 백엔드 개발")
    c = make_job(
        "wanted:dup-c",
        "데이터 엔지니어",
        "다른회사",
        url="https://example.com/jobs/shared-url",
        raw_text="데이터 엔지니어 Python SQL",
    )
    d = make_job(
        "saramin_web:dup-d",
        "데이터 엔지니어",
        "또다른회사",
        url="https://example.com/jobs/shared-url?utm=1",
        raw_text="데이터 엔지니어 Python SQL",
    )
    cfg = Config.from_env({}).with_overrides(max_posts_per_day=10, max_per_category=10)
    selected, stats = run_agent([a, b, c, d], cfg, force_rule=True)
    all_kept = [j for jobs in selected.values() for j in jobs]
    assert len(all_kept) == 2
    assert stats.duplicates == 2
    assert {j.company for j in all_kept} == {"테크스타트업", "다른회사"}


def test_agent_ranks_and_caps_round_robin_across_three_categories():
    jobs: list[JobPosting] = []
    for i in range(6):
        jobs.append(
            make_job(f"it:{i}", f"백엔드 개발자 {i}", "A", raw_text="Python Django AWS 백엔드 개발 " * (i + 1))
        )
        jobs.append(
            make_job(f"biz:{i}", f"퍼포먼스 마케터 {i}", "B", raw_text="Google Ads 마케팅 운영 " * (i + 1))
        )
        jobs.append(
            make_job(f"eng:{i}", f"원어민 영어 강사 {i}", "C", raw_text="원어민 강사 IELTS 비자 우대 " * (i + 1))
        )
    cfg = Config.from_env({}).with_overrides(max_posts_per_day=5, max_per_category=2, min_score=40)
    selected, stats = run_agent(jobs, cfg, force_rule=True)

    # Round-robin: IT 2, Business 2, English Teaching 1 (total capped at 5)
    assert set(selected.keys()) == set(VALID_CATEGORIES)
    assert len(selected["IT"]) == 2
    assert len(selected["Business"]) == 2
    assert len(selected["English Teaching"]) == 1
    assert stats.kept == 5
    for cat, items in selected.items():
        scores = [j.score for j in items]
        assert scores == sorted(scores, reverse=True)

    # Per-category cap is honoured when total cap is generous
    cfg2 = Config.from_env({}).with_overrides(max_posts_per_day=20, max_per_category=2, min_score=40)
    selected2, _ = run_agent(
        [make_job(f"copy-{i}", j.title, j.company, raw_text=j.raw_text) for i, j in enumerate(jobs)],
        cfg2,
        force_rule=True,
    )
    assert all(len(v) <= 2 for v in selected2.values())


def test_agent_llm_enrichment_and_fallback():
    jobs = [
        make_job("wanted:llm-1", "Customer Hero", "Acme", raw_text="Help our users onboard"),
        make_job("wanted:llm-2", "주방 보조원", "식당", raw_text="설거지와 청소"),
        make_job("wanted:llm-3", "백엔드 개발자", "테크", raw_text="Python Django 백엔드 개발"),
    ]
    cfg = Config.from_env({}).with_overrides(max_posts_per_day=10, max_per_category=10)

    fake = FakeLLM(
        results_by_title={
            "Customer Hero": {
                "category": "Business",
                "score": 80,
                "title_en": "Customer Success Hero",
                "summary": "Acme is hiring a Customer Success Hero in Seoul.",
                "region": "Seoul",
            },
            "주방 보조원": {"category": "Skip", "score": 5},
            "백엔드 개발자": {
                "category": "IT",
                "score": 91,
                "title_en": "Backend Developer",
                "summary": "테크 is hiring a Backend Developer in Seoul.",
            },
        }
    )
    selected, stats = run_agent(jobs, cfg, llm_client=fake)
    titles = {j.title for items in selected.values() for j in items}
    assert "Customer Hero" in titles
    assert "백엔드 개발자" in titles
    assert "주방 보조원" not in titles
    assert stats.llm_calls == 1
    assert stats.llm_jobs == 3
    hero = next(j for items in selected.values() for j in items if j.title == "Customer Hero")
    assert hero.category == "Business" and hero.score == 80
    assert hero.summary == "Acme is hiring a Customer Success Hero in Seoul."
    assert hero.title_en == "Customer Success Hero"

    # LLM failure (rate limit etc.) -> rule fallback still keeps the IT job
    failing = FakeLLM(fail=True)
    selected2, stats2 = run_agent(jobs, cfg, llm_client=failing)
    assert stats2.llm_failures == 1
    assert stats2.llm_provider == "gemini"
    titles2 = {j.title for items in selected2.values() for j in items}
    assert "백엔드 개발자" in titles2


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def test_seen_store_roundtrip_cap_and_filter(tmp_path: Path):
    seen_path = tmp_path / "seen_ids.json"
    db_path = tmp_path / "jobs.db"
    store = SeenStore(str(seen_path), str(db_path), limit=5)
    store.add_many([f"wanted:{i}" for i in range(7)])
    store.save_ids()
    store.close()

    data = json.loads(seen_path.read_text(encoding="utf-8"))
    assert data["count"] == 5
    assert data["ids"] == [f"wanted:{i}" for i in range(2, 7)]

    store2 = SeenStore(str(seen_path), str(db_path), limit=5)
    assert store2.count == 5
    assert store2.is_seen("wanted:6")
    assert not store2.is_seen("wanted:0")  # trimmed

    jobs = [
        make_job("wanted:6", "백엔드 개발자"),
        make_job("wanted:99", "퍼포먼스 마케터"),
    ]
    fresh, skipped = store2.filter_new(jobs)
    assert [j.uid() for j in fresh] == ["wanted:99"]
    assert skipped == 1

    store2.add_many(jobs)
    store2.record_jobs(jobs)
    assert store2.history_count() == 2
    store2.save_ids()
    store2.close()


# ---------------------------------------------------------------------------
# Telegram formatting
# ---------------------------------------------------------------------------
def test_telegram_block_escapes_html_and_has_uzbek_frame():
    job = make_job(
        "wanted:777",
        '백엔드 개발자 <script>alert("x")</script> & C++',
        "A&B <Corp>",
        raw_text="경력 3년 이상 · 대졸 · 연봉 4000만원 · ~03/01 · 서울 강남구 · F-2 비자 우대 · Python",
    )
    apply_rule_classification(job, "uz_mix")
    job.title_en = "Backend Developer <b> & C++"
    job.summary = "A&B <Corp> is hiring a Backend Developer in Seoul."
    job.foreigner_friendly_note = "Mentions F-2 visa"
    job.key_snippet = "Python <3 & Django"
    job.url = 'https://example.com/jobs/777?a=1&b="2"'

    block = build_job_block(3, job, "uz_mix")

    # Raw HTML must be escaped
    assert "<script>" not in block
    assert "&lt;script&gt;" in block
    assert "A&amp;B &lt;Corp&gt;" in block
    assert "<b>" in block and "</b>" in block
    assert 'href="https://example.com/jobs/777?a=1&amp;b=&quot;2&quot;"' in block

    # Uzbek framing / labels
    for label in (
        "Hudud:",
        "Tajriba:",
        "Ma’lumot:",
        "Maosh:",
        "Muddat:",
        "Viza / xorijliklar eslatmasi:",
        "Xulosa:",
        "Asl matndan:",
        "Manba:",
        "To‘liq e’lon",
        "🇬🇧 Inglizcha nomi:",
    ):
        assert label in block, label

    # Original Korean title + company, English title + summary
    assert "백엔드 개발자" in block
    assert "A&amp;B &lt;Corp&gt;" in block
    assert "Backend Developer &lt;b&gt; &amp; C++" in block
    assert "is hiring a Backend Developer" in block
    assert "3. " in block


def test_telegram_digest_has_three_category_sections_and_languages():
    jobs = [
        make_job("it:1", "백엔드 개발자", raw_text="경력 3년 이상 · 서울 · Python 백엔드"),
        make_job("biz:1", "퍼포먼스 마케터", raw_text="경력 2년 이상 · 서울 · 마케팅"),
        make_job("eng:1", "원어민 영어 강사", raw_text="원어민 강사 · IELTS 수업 · 비자 우대"),
    ]
    cfg = Config.from_env({}).with_overrides(max_posts_per_day=10, max_per_category=5)
    selected, _ = run_agent(jobs, cfg, force_rule=True)
    assert set(selected.keys()) == set(VALID_CATEGORIES)

    msgs_uz = format_digest(selected, "uz_mix", "2026-12-28", max_len=3800)
    assert [m.category for m in msgs_uz] == ["IT", "Business", "English Teaching"]
    assert "Koreya bo‘ylab kunlik ish o‘rinlari" in msgs_uz[0].text
    assert "💻 IT" in msgs_uz[0].text and "💼 Biznes" in msgs_uz[1].text
    assert "📚 Ingliz tili o‘qituvchilari" in msgs_uz[2].text
    for m in msgs_uz:
        assert "Har kuni avtomatik yangilanadi" in m.text  # Uzbek footer
        assert "To‘liq e’lon" in m.text

    msgs_en = format_digest(selected, "en", "2026-12-28")
    assert "Daily Korea Job Digest" in msgs_en[0].text
    assert "Region:" in msgs_en[0].text and "View full posting" in msgs_en[0].text
    assert "Always verify conditions" in msgs_en[0].text

    msgs_ko = format_digest(selected, "ko", "2026-12-28")
    assert "한국 전역 일일 채용 다이제스트" in msgs_ko[0].text
    assert "지역:" in msgs_ko[0].text and "전체 공고 보기" in msgs_ko[0].text

    msgs_uz_only = format_digest(selected, "uz", "2026-12-28")
    assert "Koreya bo‘ylab" in msgs_uz_only[0].text  # Uzbek frame unchanged

    # Pure-Uzbek summaries come from running the agent with POST_LANG=uz
    jobs_uz = [
        make_job("it:u1", "백엔드 개발자", raw_text="경력 3년 이상 · 서울 · Python 백엔드"),
    ]
    cfg_uz = Config.from_env({}).with_overrides(post_lang="uz", max_posts_per_day=5)
    selected_uz, _ = run_agent(jobs_uz, cfg_uz, force_rule=True)
    assert "xodim qidirmoqda" in format_digest(selected_uz, "uz", "2026-12-28")[0].text

    empty_uz = format_digest({}, "uz_mix", "2026-12-28")
    assert len(empty_uz) == 1 and "yangi e’lon topilmadi" in empty_uz[0].text
    empty_en = format_digest_messages({}, "en", "2026-12-28")
    assert "No new IT, Business or English Teaching postings" in empty_en[0]


def test_telegram_chunking_respects_limit_and_continuation_headers():
    jobs = []
    for i in range(14):
        job = make_job(
            f"it:{i}",
            f"백엔드 개발자 역할 {i}",
            f"회사{i}",
            raw_text="경력 3년 이상 · 서울 강남구 · Python Django AWS 백엔드 개발 · " + "요구사항 " * 40,
        )
        jobs.append(job)

    from src.agent import run_agent as _run_agent

    cfg = Config.from_env({}).with_overrides(max_posts_per_day=20, max_per_category=20)
    selected, _ = _run_agent(jobs, cfg, force_rule=True)
    limit = 1200
    messages = format_digest(selected, "uz_mix", "2026-12-28", max_len=limit)

    assert len(messages) > 1
    for msg in messages:
        assert msg.category == "IT"
        assert msg.text.startswith("<b>")
        assert telegram_length(msg.text) <= limit
    assert "Koreya bo‘ylab" in messages[0].text
    assert "davomi" in messages[1].text  # continuation header
    assert "Har kuni avtomatik yangilanadi" in messages[-1].text  # footer only on last chunk

    # Every job title appears exactly once across the chunked messages
    combined = "\n".join(m.text for m in messages)
    for i in range(14):
        assert combined.count(f"백엔드 개발자 역할 {i}<") == 1


# ---------------------------------------------------------------------------
# End-to-end pipeline
# ---------------------------------------------------------------------------
def test_end_to_end_dry_run(tmp_path: Path):
    cfg = Config.from_env({}).with_overrides(
        dry_run=True,
        llm_provider="rule",
        max_posts_per_day=6,
        max_per_category=3,
        seen_ids_path=str(tmp_path / "seen_ids.json"),
        db_path=str(tmp_path / "jobs.db"),
        dry_run_dir=str(tmp_path / "dry_run"),
    )
    collector = FakeCollector("wanted", sample_jobs())
    result = run_pipeline(
        cfg,
        collectors=[collector],
        digest_date="2026-12-28",
        out=None,
    )

    assert result.exit_code == 0
    assert result.collected == 5
    assert result.seen_skipped == 0
    assert set(result.selected.keys()) == set(VALID_CATEGORIES)
    assert len(result.selected["IT"]) == 1
    assert len(result.selected["Business"]) == 1
    assert len(result.selected["English Teaching"]) == 1
    assert result.agent_stats.skipped >= 1  # 주방 보조원 dropped
    assert result.agent_stats.duplicates == 1  # duplicate backend job removed

    assert len(result.messages) == 3
    assert Path(result.preview_path).exists()
    preview = Path(result.preview_path).read_text(encoding="utf-8")
    assert "DRY RUN preview" in preview
    assert "Koreya bo‘ylab kunlik" in preview
    assert "아이엘츠 원어민 강사" in preview

    # Dry-run must NOT persist seen IDs by default
    assert result.seen_persisted is False
    assert not (tmp_path / "seen_ids.json").exists()


def test_end_to_end_real_run_publishes_once_and_persists_seen(tmp_path: Path):
    cfg = Config.from_env({}).with_overrides(
        dry_run=False,
        llm_provider="rule",
        max_posts_per_day=6,
        max_per_category=3,
        seen_ids_path=str(tmp_path / "seen_ids.json"),
        db_path=str(tmp_path / "jobs.db"),
        dry_run_dir=str(tmp_path / "dry_run"),
        telegram_delay_seconds=0,
    )
    publisher = RecordingPublisher()

    first = run_pipeline(
        cfg,
        collectors=[FakeCollector("wanted", sample_jobs())],
        digest_date="2026-12-28",
        publisher=publisher,
        out=None,
    )
    assert first.exit_code == 0
    assert first.published is True
    assert first.publish is not None and first.publish.sent == 3
    assert first.seen_persisted is True
    assert len(publisher.calls) == 1
    assert (tmp_path / "seen_ids.json").exists()
    seen_ids = json.loads((tmp_path / "seen_ids.json").read_text(encoding="utf-8"))["ids"]
    assert "wanted:it-1" in seen_ids
    assert "wanted:skip-1" in seen_ids  # rejected posting remembered too

    # Second run with the same sources: everything is already seen -> nothing posted
    second = run_pipeline(
        cfg,
        collectors=[FakeCollector("wanted", sample_jobs())],
        digest_date="2026-12-29",
        publisher=publisher,
        out=None,
    )
    assert second.exit_code == 0
    assert second.published is False
    assert second.seen_skipped == 5
    assert not second.selected
    assert len(publisher.calls) == 1  # no new publish call
    assert "No new matching postings" in second.note


def test_pipeline_handles_all_collectors_failing(tmp_path: Path):
    class BrokenCollector(BaseCollector):
        name = "broken"

        def collect(self, limit, config):
            raise CollectorError("network error: ConnectTimeout")

    cfg = Config.from_env({}).with_overrides(
        dry_run=True,
        seen_ids_path=str(tmp_path / "seen_ids.json"),
        db_path=str(tmp_path / "jobs.db"),
        dry_run_dir=str(tmp_path / "dry_run"),
    )
    result = run_pipeline(cfg, collectors=[BrokenCollector()], digest_date="2026-12-28")
    assert result.exit_code == 1
    assert result.reports[0].ok is False
    assert "All collectors failed" in result.note


# ---------------------------------------------------------------------------
# Collector parsers (offline fixtures)
# ---------------------------------------------------------------------------
WANTED_ITEM = {
    "id": 405177,
    "position": "백엔드 개발자",
    "annual_from": 3,
    "annual_to": 8,
    "due_time": "2027-01-10",
    "company": {"id": 1, "name": "테스트컴퍼니", "industry_name": "IT, 컨텐츠"},
    "address": {
        "location": "서울",
        "district": "강남구",
        "full_location": "서울시 강남구 테헤란로 1",
    },
    "skill_tags": [{"title": "Python"}],
    "category_tags": [{"parent_id": 518, "id": 872}],
}

WANTED_DETAIL = {
    "job": {
        "due_time": "2027-01-10",
        "annual_from": 3,
        "annual_to": 8,
        "detail": {
            "main_tasks": "백엔드 API 개발 및 운영",
            "requirements": "Python 3년 이상, Django, F-2 비자 우대",
            "preferred_points": "AWS 경험",
        },
        "skill_tags": [{"title": "Django"}, {"title": "Python"}],
    }
}


def test_wanted_parser_and_detail_enrichment():
    assert format_wanted_experience(0, 0) == "경력무관"
    assert format_wanted_experience(0, 3) == "신입~3년"
    assert format_wanted_experience(3, 0) == "경력 3년 이상"
    assert format_wanted_experience(3, 8) == "경력 3~8년"

    posting = parse_wanted_item(WANTED_ITEM, "IT", 8)
    assert posting is not None
    assert posting.uid() == "wanted:405177"
    assert posting.source == "wanted"
    assert posting.title == "백엔드 개발자"
    assert posting.company == "테스트컴퍼니"
    assert posting.region == "Seoul (서울) · 강남구"
    assert posting.experience == "경력 3~8년"
    assert posting.deadline == "~2027-01-10"
    assert posting.url == "https://www.wanted.co.kr/wd/405177"
    assert posting.category_hint == "IT"
    assert posting.hint_weight == 8
    assert posting.tags == ["Python"]
    assert posting.raw_text == ""

    apply_wanted_detail(posting, WANTED_DETAIL)
    assert "백엔드 API 개발" in posting.raw_text
    assert "Python 3년 이상" in posting.key_snippet
    assert "Django" in posting.tags
    apply_rule_classification(posting, "uz_mix")
    assert posting.category == "IT"
    assert "F-2" in posting.foreigner_friendly_note

    assert parse_wanted_item({"id": 1, "position": ""}) is None


def test_saramin_web_html_parser():
    html = """
    <div class="item_recruit" value="49000001">
      <div class="area_corp"><strong class="corp_name"><a href="/zf_user/company-info/view?csn=1">사람인테크</a></strong></div>
      <div class="area_job">
        <h2 class="job_tit"><a href="/zf_user/jobs/relay/view?rec_idx=49000001&utm_source=search" title="백엔드 개발자 (Python)">백엔드 개발자 (Python)</a></h2>
        <div class="job_sector">IT개발·데이터 <span>웹개발</span></div>
        <div class="job_condition"><span><a href="#">서울 강남구</a></span><span>경력 3년 이상</span><span>대졸</span></div>
      </div>
      <div class="job_date"><span class="date">~01/31</span></div>
    </div>
    <div class="item_recruit" value="49000002">
      <div class="area_corp"><strong class="corp_name"><a href="#">영어학원</a></strong></div>
      <div class="area_job">
        <h2 class="job_tit"><a href="/zf_user/jobs/relay/view?rec_idx=49000002" title="영어강사">영어강사</a></h2>
        <div class="job_sector">교육·강사</div>
        <div class="job_condition"><span>부산 해운대구</span><span>신입·경력</span></div>
      </div>
      <div class="job_date"><span class="date">채용시까지</span></div>
    </div>
    """
    jobs = parse_saramin_html(html, "IT")
    assert len(jobs) == 2
    first = jobs[0]
    assert first.uid() == "saramin_web:49000001"
    assert first.title == "백엔드 개발자 (Python)"
    assert first.company == "사람인테크"
    assert first.region == "서울 강남구"
    assert first.deadline == "~01/31"
    assert "https://www.saramin.co.kr/zf_user/jobs/relay/view?rec_idx=49000001" == first.url
    assert "IT개발·데이터" in first.raw_text
    assert jobs[1].uid() == "saramin_web:49000002"
    assert jobs[1].company == "영어학원"
    assert jobs[1].deadline == "채용시까지"

    # Fallback link salvage when card markup changes completely
    fallback_html = '<div><a href="/zf_user/jobs/relay/view?rec_idx=555" title="데이터 분석가">데이터 분석가</a></div>'
    fallback_jobs = parse_saramin_html(fallback_html, "IT")
    assert len(fallback_jobs) == 1 and fallback_jobs[0].uid() == "saramin_web:555"
    assert parse_saramin_html("", "IT") == []


def test_jobkorea_web_html_parser():
    html = """
    <div class="list-item">
      <a href="/Recruit/RecruitView?GI_No=99001122" title="퍼포먼스 마케터">퍼포먼스 마케터</a>
      <span class="corp-name">잡코테크</span>
      <span class="loc">서울 서초구</span>
      <span class="option"><span>경력 2~5년</span><span>대졸</span></span>
      <span class="date">~02/10</span>
    </div>
    """
    jobs = parse_jobkorea_html(html, "Business")
    assert len(jobs) == 1
    job = jobs[0]
    assert job.uid() == "jobkorea_web:99001122"
    assert job.title == "퍼포먼스 마케터"
    assert job.company == "잡코테크"
    assert job.region == "서울 서초구"
    assert job.deadline == "~02/10"
    assert job.url == "https://www.jobkorea.co.kr/Recruit/RecruitView?GI_No=99001122"
    assert "경력 2~5년" in job.raw_text
    assert parse_jobkorea_html("<html>blocked</html>", "IT") == []


def test_saramin_api_parser_and_error():
    payload = {
        "jobs": {
            "count": 1,
            "start": 0,
            "total": "1",
            "job": [
                {
                    "id": "49123456",
                    "url": "http://www.saramin.co.kr/zf_user/jobs/relay/view?rec_idx=49123456",
                    "active": 1,
                    "posting-date": "2026-12-27T10:00:00+0900",
                    "expiration-date": "2027-01-20T23:59:59+0900",
                    "close-type": {"code": "1", "name": "접수 마감일"},
                    "company": {"detail": {"name": "사람인"}},
                    "position": {
                        "title": "AI 엔지니어",
                        "location": {"code": "101000", "name": "서울 강남구"},
                        "job-type": {"code": "1", "name": "정규직"},
                        "industry": {"code": "301", "name": "IT·웹·통신"},
                        "experience-level": {"code": "3", "min": 3, "max": 10, "name": "경력 3~10년"},
                        "required-education-level": {"code": "5", "name": "대졸"},
                    },
                    "keyword": "AI, 머신러닝, Python",
                    "salary": {"code": "1", "name": "연봉 5000만원 이상"},
                }
            ],
        }
    }
    jobs = parse_saramin_api_payload(payload, "IT")
    assert len(jobs) == 1
    job = jobs[0]
    assert job.uid() == "saramin_api:49123456"
    assert job.title == "AI 엔지니어"
    assert job.company == "사람인"
    assert job.region == "서울 강남구"
    assert job.experience == "경력 3~10년"
    assert job.degree == "대졸"
    assert job.salary == "연봉 5000만원 이상"
    assert job.deadline == "~2027-01-20"
    assert job.posted_date == "2026-12-27"
    assert {"AI", "머신러닝", "Python"} <= set(job.tags)
    assert job.url.startswith("http://www.saramin.co.kr/")
    assert job.category_hint == "IT"

    with pytest.raises(CollectorError) as exc:
        parse_saramin_api_payload({"code": 2, "message": "사용 불가능한 access-key 입니다."}, "IT")
    assert "access-key" in str(exc.value)


def test_work24_xml_parser_and_error():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <wantedRoot>
      <total>1</total>
      <wanted>
        <wantedAuthNo>K123456789</wantedAuthNo>
        <company>워크24컴퍼니</company>
        <title>영어강사 (주말반)</title>
        <salTpNm>월급</salTpNm>
        <sal>2800000</sal>
        <region>서울</region>
        <holidayTpNm>주 5일 근무</holidayTpNm>
        <minEdubg>학력무관</minEdubg>
        <maxEdubg>학력무관</maxEdubg>
        <career>경력무관</career>
        <regDt>2026-12-27</regDt>
        <closeDt>20270110</closeDt>
        <wantedInfoUrl>https://www.work24.go.kr/wk/a/b/1500/selectWkReList.do</wantedInfoUrl>
        <basicAddr>서울 강남구</basicAddr>
      </wanted>
    </wantedRoot>
    """
    jobs = parse_work24_xml(xml, "English Teaching")
    assert len(jobs) == 1
    job = jobs[0]
    assert job.uid() == "work24:K123456789"
    assert job.title == "영어강사 (주말반)"
    assert job.company == "워크24컴퍼니"
    assert job.region == "서울"
    assert job.salary == "월급 2800000"
    assert job.degree == "학력무관"
    assert job.experience == "경력무관"
    assert job.deadline == "~2027-01-10"
    assert job.posted_date == "2026-12-27"
    assert job.url.startswith("https://www.work24.go.kr")
    assert job.category_hint == "English Teaching"

    with pytest.raises(CollectorError) as exc:
        parse_work24_xml(
            "<?xml version='1.0' encoding='UTF-8'?><GO24><error>인증키가 존재하지 않습니다</error></GO24>",
            "IT",
        )
    assert "인증키" in str(exc.value)
    with pytest.raises(CollectorError):
        parse_work24_xml("not xml", "IT")
