"""Telegram HTML digest formatter and publisher.

Layout (default ``POST_LANG=uz_mix``):
* channel framing, section titles, metadata labels and footer are in **Uzbek**;
* inside every job item the original Korean title & company are shown together
  with an English title + 1–2 line English summary and a short Korean snippet.

Other ``POST_LANG`` values: ``uz`` (Uzbek summary), ``en`` (English frame),
``ko`` (Korean frame).  Every dynamic string is HTML-escaped; long digests are
chunked safely under Telegram's 4096-character limit (measured in UTF-16
code units, which is how Telegram counts).
"""

from __future__ import annotations

import html
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

from .agent import CATEGORY_ORDER
from .config import Config
from .models import JobPosting

logger = logging.getLogger("korea_job_agent.telegram")

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
TELEGRAM_HARD_LIMIT = 4096

SOURCE_LABELS = {
    "wanted": "Wanted",
    "saramin_web": "Saramin",
    "saramin_api": "Saramin Open API",
    "jobkorea_web": "JobKorea",
    "work24": "Work24",
}

# ---------------------------------------------------------------------------
# Localized strings
# ---------------------------------------------------------------------------
UZ_STRINGS: dict = {
    "title": "🇰🇷 Koreya bo‘ylab kunlik ish o‘rinlari — IT, Biznes va Ingliz tili o‘qituvchilari",
    "categories": {
        "IT": "💻 IT · Dasturlash · AI · Ma’lumotlar",
        "Business": "💼 Biznes · Marketing · Sotuv · Moliya · Operatsiyalar",
        "English Teaching": "📚 Ingliz tili o‘qituvchilari · ESL · Hagwon · Native & English instructor",
    },
    "count_line": "🆕 {count} ta yangi e’lon",
    "continued": "davomi",
    "labels": {
        "en_title": "🇬🇧 Inglizcha nomi",
        "region": "📍 Hudud",
        "experience": "🧭 Tajriba",
        "degree": "🎓 Ma’lumot",
        "salary": "💰 Maosh",
        "deadline": "⏳ Muddat",
        "visa": "🛂 Viza / xorijliklar eslatmasi",
        "summary": "📝 Xulosa",
        "snippet": "🇰🇷 Asl matndan",
        "source": "🔗 Manba",
        "link": "To‘liq e’lon",
    },
    "footer": (
        "🤖 Har kuni avtomatik yangilanadi · Manbalar: Wanted, Saramin, JobKorea, Work24\n"
        "⚠️ Yuborishdan oldin e’lon shartlarini manbada tekshirib oling."
    ),
    "empty": (
        "📭 Bugun hozircha IT, Biznes yoki Ingliz tili o‘qituvchiligi bo‘yicha yangi e’lon "
        "topilmadi. Ertaga yana yangilanadi!"
    ),
}

STRINGS: dict[str, dict] = {
    "uz_mix": UZ_STRINGS,
    "uz": UZ_STRINGS,
    "en": {
        "title": "🇰🇷 Daily Korea Job Digest — IT, Business & English Teaching",
        "categories": {
            "IT": "💻 IT · Software · AI · Data · Engineering",
            "Business": "💼 Business · Marketing · Sales · Finance · Operations · Trade · HR",
            "English Teaching": "📚 English Teaching · ESL · Hagwon · Native & English Instructor",
        },
        "count_line": "🆕 {count} new posting(s)",
        "continued": "continued",
        "labels": {
            "en_title": "🇬🇧 English title",
            "region": "📍 Region",
            "experience": "🧭 Experience",
            "degree": "🎓 Education",
            "salary": "💰 Salary",
            "deadline": "⏳ Deadline",
            "visa": "🛂 Visa / foreigner note",
            "summary": "📝 Summary",
            "snippet": "🇰🇷 Original snippet",
            "source": "🔗 Source",
            "link": "View full posting",
        },
        "footer": (
            "🤖 Auto-updated daily · Sources: Wanted, Saramin, JobKorea, Work24\n"
            "⚠️ Always verify conditions on the original posting before applying."
        ),
        "empty": (
            "📭 No new IT, Business or English Teaching postings found today. Check back tomorrow!"
        ),
    },
    "ko": {
        "title": "🇰🇷 한국 전역 일일 채용 다이제스트 — IT · 비즈니스 · 영어강사",
        "categories": {
            "IT": "💻 IT · 소프트웨어 · AI · 데이터 · 엔지니어링",
            "Business": "💼 비즈니스 · 마케팅 · 영업 · 재무 · 운영 · 무역 · HR",
            "English Teaching": "📚 영어강사 · ESL · 학원 · 원어민 강사",
        },
        "count_line": "🆕 새 공고 {count}건",
        "continued": "이어서",
        "labels": {
            "en_title": "🇬🇧 영문 직무명",
            "region": "📍 지역",
            "experience": "🧭 경력",
            "degree": "🎓 학력",
            "salary": "💰 급여",
            "deadline": "⏳ 마감",
            "visa": "🛂 비자·외국인 참고",
            "summary": "📝 요약",
            "snippet": "🇰🇷 원문 핵심",
            "source": "🔗 출처",
            "link": "전체 공고 보기",
        },
        "footer": (
            "🤖 매일 자동 업데이트 · 출처: Wanted, Saramin, JobKorea, Work24\n"
            "⚠️ 지원 전 원문 공고에서 조건을 확인하세요."
        ),
        "empty": "📭 오늘은 IT · 비즈니스 · 영어강사 분야의 새 공고가 없습니다. 내일 다시 업데이트됩니다!",
    },
}


def get_strings(lang: str) -> dict:
    return STRINGS.get(lang, STRINGS["uz_mix"])


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------
def escape(value: object) -> str:
    """Escape text for Telegram HTML (no quote escaping needed for body text)."""
    return html.escape(str(value or ""), quote=False)


def escape_url(url: str) -> str:
    return html.escape(str(url or "").strip(), quote=True)


def telegram_length(text: str) -> int:
    """Length in UTF-16 code units — the unit Telegram uses for the 4096 limit."""
    return len(text.encode("utf-16-le")) // 2


def source_label(source: str) -> str:
    return SOURCE_LABELS.get((source or "").strip().lower(), (source or "Source").replace("_", " ").title())


def _clean_line(value: str, max_len: int = 320) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


@dataclass
class DigestMessage:
    text: str
    category: str  # category name or "empty"


def build_job_block(index: int, job: JobPosting, lang: str) -> str:
    """Render one job posting as a Telegram HTML block."""
    strings = get_strings(lang)
    labels = strings["labels"]
    lines: list[str] = [f"<b>{index}. {escape(job.title)}</b>"]

    if job.company:
        lines.append(f"🏢 {escape(_clean_line(job.company, 80))}")

    if job.title_en and job.title_en.strip() and job.title_en.strip() != job.title.strip():
        lines.append(f"{labels['en_title']}: {escape(_clean_line(job.title_en, 120))}")

    meta = [
        ("region", job.region),
        ("experience", job.experience),
        ("degree", job.degree),
        ("salary", job.salary),
        ("deadline", job.deadline),
    ]
    for key, value in meta:
        if value:
            lines.append(f"{labels[key]}: {escape(_clean_line(value, 80))}")

    if job.foreigner_friendly_note:
        lines.append(f"{labels['visa']}: {escape(_clean_line(job.foreigner_friendly_note, 160))}")

    if job.summary:
        lines.append(f"{labels['summary']}: {escape(_clean_line(job.summary, 300))}")

    if job.key_snippet:
        snippet = escape(_clean_line(job.key_snippet, 140))
        if snippet:
            lines.append(f"{labels['snippet']}: {snippet}")

    link_label = labels["link"]
    url = (job.url or "").strip()
    if url.startswith("http"):
        lines.append(
            f"{labels['source']}: {escape(source_label(job.source))} · "
            f'<a href="{escape_url(url)}">{escape(link_label)}</a>'
        )
    else:
        lines.append(f"{labels['source']}: {escape(source_label(job.source))}")

    return "\n".join(lines)


def _format_category_header(category: str, count: int, lang: str, digest_date: str) -> str:
    strings = get_strings(lang)
    cat_title = strings["categories"].get(category, category)
    count_line = strings["count_line"].format(count=count)
    return f"<b>{cat_title}</b>\n{count_line} · 📅 {digest_date}"


def _format_first_header(category: str, count: int, lang: str, digest_date: str) -> str:
    strings = get_strings(lang)
    return f"<b>{strings['title']}</b>\n\n{_format_category_header(category, count, lang, digest_date)}"


def _format_cont_header(category: str, part: int, total: int, lang: str) -> str:
    strings = get_strings(lang)
    cat_title = strings["categories"].get(category, category)
    return f"<b>{cat_title}</b> · ({strings['continued']} {part}/{total})"


def _truncate_block(block: str, budget: int) -> str:
    """Last-resort truncation so a single oversized block still fits."""
    if telegram_length(block) <= budget:
        return block
    # Cut on plain characters, then make sure we did not leave a broken tag.
    cut = block
    while cut and telegram_length(cut) > budget - 1:
        cut = cut[: max(1, len(cut) - max(10, len(cut) // 20))]
    cut = cut.rsplit("<", 1)[0] if cut.count("<") > cut.count(">") else cut
    return cut.rstrip() + "\n…"


def format_category_messages(
    category: str,
    jobs: list[JobPosting],
    lang: str,
    digest_date: str,
    max_len: int = 3800,
) -> list[DigestMessage]:
    """Build one or more chunked Telegram messages for a single category."""
    if not jobs:
        return []
    strings = get_strings(lang)
    max_len = min(int(max_len), TELEGRAM_HARD_LIMIT - 6)
    blocks = [build_job_block(i + 1, job, lang) for i, job in enumerate(jobs)]

    footer = strings["footer"]
    first_header = _format_first_header(category, len(jobs), lang, digest_date)
    # Worst-case continuation header length (part/total are 1–2 digits).
    cont_header_sample = _format_cont_header(category, 8, 8, lang)
    header_reserve = max(telegram_length(first_header), telegram_length(cont_header_sample))
    footer_reserve = telegram_length(footer) + 4
    body_budget = max_len - header_reserve - footer_reserve

    # --- Pass 1: greedily pack blocks into chunks (separator "\n\n" = 2 chars)
    chunks: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    for block in blocks:
        if telegram_length(block) > body_budget:
            block = _truncate_block(block, body_budget)
        sep = 2 if current else 0
        block_len = telegram_length(block)
        if current and current_len + sep + block_len > body_budget:
            chunks.append(current)
            current = [block]
            current_len = block_len
        else:
            current.append(block)
            current_len += sep + block_len
    if current:
        chunks.append(current)

    # --- Pass 2: assemble messages (fix point if the footer only fits in its own chunk)
    messages: list[DigestMessage] = []
    total = len(chunks)
    idx = 0
    while idx < len(chunks):
        part = idx + 1
        header = first_header if part == 1 else _format_cont_header(category, part, total, lang)
        body = "\n\n".join(chunks[idx])
        msg = f"{header}\n\n{body}"
        is_last = idx == total - 1
        if is_last:
            candidate = f"{msg}\n\n{footer}"
            if telegram_length(candidate) <= max_len:
                msg = candidate
            else:
                # Move the last block of this chunk to a new final chunk so the
                # footer gets its own room.
                if len(chunks[idx]) > 1:
                    moved = chunks[idx].pop()
                    total += 1
                    chunks.insert(idx + 1, [moved])
                    header = first_header if part == 1 else _format_cont_header(category, part, total, lang)
                    body = "\n\n".join(chunks[idx])
                    msg = f"{header}\n\n{body}"
                else:
                    footer_msg = f"{footer}"
                    messages.append(DigestMessage(text=msg, category=category))
                    messages.append(DigestMessage(text=footer_msg, category=category))
                    idx += 1
                    continue
        messages.append(DigestMessage(text=msg, category=category))
        idx += 1
    return messages


def format_empty_message(lang: str, digest_date: str) -> DigestMessage:
    strings = get_strings(lang)
    text = f"<b>{strings['title']}</b>\n📅 {digest_date}\n\n{strings['empty']}\n\n{strings['footer']}"
    return DigestMessage(text=text, category="empty")


def format_digest(
    jobs_by_category: dict[str, list[JobPosting]],
    lang: str,
    digest_date: str,
    max_len: int = 3800,
) -> list[DigestMessage]:
    """Format all categories into a list of digest messages (one per category chunk)."""
    messages: list[DigestMessage] = []
    for category in CATEGORY_ORDER:
        jobs = jobs_by_category.get(category) or []
        if not jobs:
            continue
        messages.extend(format_category_messages(category, jobs, lang, digest_date, max_len))
    if not messages:
        messages.append(format_empty_message(lang, digest_date))
    return messages


def format_digest_messages(
    jobs_by_category: dict[str, list[JobPosting]],
    lang: str,
    digest_date: str,
    max_len: int = 3800,
) -> list[str]:
    """Convenience wrapper returning plain message strings."""
    return [m.text for m in format_digest(jobs_by_category, lang, digest_date, max_len)]


# ---------------------------------------------------------------------------
# Publisher
# ---------------------------------------------------------------------------
class PublishError(RuntimeError):
    pass


@dataclass
class PublishResult:
    dry_run: bool
    sent: int = 0
    failed: int = 0
    total: int = 0
    preview_path: str = ""
    errors: list[str] = field(default_factory=list)
    sent_categories: set[str] = field(default_factory=set)
    failed_categories: set[str] = field(default_factory=set)


class TelegramPublisher:
    def __init__(self, config: Config, session: requests.Session | None = None):
        self.config = config
        self.session = session or requests.Session()

    # ------------------------------------------------------------- dry run
    def _write_preview(self, messages: list[DigestMessage], digest_date: str) -> str:
        out_dir = Path(self.config.dry_run_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        lang = self.config.lang
        path = out_dir / f"digest_{digest_date}_{lang}.html"
        parts = [
            f"<!-- DRY RUN preview · {digest_date} · POST_LANG={lang} · "
            f"{len(messages)} message(s) · parse_mode=HTML -->"
        ]
        for i, message in enumerate(messages, start=1):
            parts.append(
                f"<!-- ===== MESSAGE {i}/{len(messages)} · category={message.category} · "
                f"utf16_len={telegram_length(message.text)} ===== -->"
            )
            parts.append(message.text)
        path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
        return str(path)

    # ------------------------------------------------------------- real send
    def _send_one(self, text: str) -> None:
        url = TELEGRAM_API.format(token=self.config.telegram_bot_token)
        payload = {
            "chat_id": self.config.telegram_chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
        for attempt in range(6):
            resp = self.session.post(url, data=payload, timeout=20)
            try:
                data = resp.json()
            except ValueError:
                data = {}
            if resp.status_code == 200 and data.get("ok"):
                return
            if resp.status_code == 429:
                retry_after = int((data.get("parameters") or {}).get("retry_after", 3))
                logger.warning("Telegram rate limit; sleeping %ss", retry_after)
                time.sleep(min(60, max(1, retry_after)) + 0.5)
                continue
            description = data.get("description") or resp.text[:200]
            raise PublishError(f"Telegram HTTP {resp.status_code}: {description}")
        raise PublishError("Telegram rate limit persisted after retries")

    def publish(self, messages: list[DigestMessage], digest_date: str) -> PublishResult:
        result = PublishResult(dry_run=self.config.dry_run, total=len(messages))
        if self.config.dry_run:
            result.preview_path = self._write_preview(messages, digest_date)
            return result
        if not self.config.telegram_bot_token or not self.config.telegram_chat_id:
            raise PublishError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required to publish")
        for i, message in enumerate(messages):
            if i > 0 and self.config.telegram_delay_seconds > 0:
                time.sleep(self.config.telegram_delay_seconds)
            try:
                self._send_one(message.text)
                result.sent += 1
                result.sent_categories.add(message.category)
            except (PublishError, requests.RequestException) as exc:
                result.failed += 1
                result.failed_categories.add(message.category)
                result.errors.append(f"{message.category}: {exc}")
                logger.error("Failed to send %s digest chunk: %s", message.category, exc)
        return result
