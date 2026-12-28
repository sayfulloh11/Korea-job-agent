"""Environment-driven configuration for Korea Job Agent.

All settings can be provided through environment variables (or a local ``.env``
file loaded by ``src.main``).  Nothing here ever hard-codes a secret.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, fields
from typing import Any, Mapping

VALID_CATEGORIES: tuple[str, ...] = ("IT", "Business", "English Teaching")
VALID_LANGS: tuple[str, ...] = ("uz_mix", "uz", "en", "ko")
VALID_PROVIDERS: tuple[str, ...] = ("auto", "gemini", "groq", "rule")

# Aliases users might reasonably type for POST_LANG.
_LANG_ALIASES = {
    "uz_mix": "uz_mix",
    "uzmix": "uz_mix",
    "mix": "uz_mix",
    "uz-en": "uz_mix",
    "uz": "uz",
    "uzb": "uz",
    "uzbek": "uz",
    "uzbekcha": "uz",
    "en": "en",
    "eng": "en",
    "english": "en",
    "ko": "ko",
    "kr": "ko",
    "kor": "ko",
    "korean": "ko",
}


def _parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _parse_int(value: Any, default: int) -> int:
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _parse_float(value: Any, default: float) -> float:
    if value is None or str(value).strip() == "":
        return default
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def normalize_lang(value: str | None) -> str:
    """Return one of ``uz_mix``, ``uz``, ``en``, ``ko`` (default ``uz_mix``)."""
    if not value:
        return "uz_mix"
    return _LANG_ALIASES.get(str(value).strip().lower(), "uz_mix")


def normalize_provider(value: str | None) -> str:
    if not value:
        return "auto"
    cleaned = str(value).strip().lower()
    return cleaned if cleaned in VALID_PROVIDERS else "auto"


@dataclass
class Config:
    """Runtime configuration.  Use :meth:`from_env` to build from environment."""

    # --- Third-party credentials (all optional in dry-run / rule mode) ---
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    llm_provider: str = "auto"  # auto | gemini | groq | rule
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    saramin_access_key: str = ""
    work24_auth_key: str = ""

    # --- Publishing ---
    post_lang: str = "uz_mix"
    max_posts_per_day: int = 20
    max_per_category: int = 6
    min_score: int = 45
    dry_run: bool = False
    telegram_delay_seconds: float = 1.5
    max_message_len: int = 3800  # Telegram hard limit is 4096 UTF-16 units

    # --- Storage ---
    db_path: str = "data/jobs.db"
    seen_ids_path: str = "data/seen_ids.json"
    seen_limit: int = 2000
    dry_run_dir: str = "data/dry_run"

    # --- Collection ---
    collect_limit: int = 30
    request_timeout: float = 12.0
    request_connect_timeout: float = 5.0
    request_delay_seconds: float = 0.4
    enable_wanted: bool = True
    enable_saramin_web: bool = True
    enable_jobkorea_web: bool = True
    enable_saramin_api: bool = True
    enable_work24: bool = True
    wanted_fetch_details: bool = True
    wanted_detail_budget: int = 12

    # --- LLM tuning ---
    llm_batch_size: int = 8
    llm_max_jobs: int = 60  # cap postings sent to the LLM per run (top pre-ranked by rules)
    llm_timeout_seconds: float = 45.0

    @property
    def resolved_provider(self) -> str:
        """Pick the concrete LLM provider that will actually be used."""
        if self.llm_provider in ("gemini", "groq", "rule"):
            if self.llm_provider == "gemini" and not self.gemini_api_key:
                return "rule"
            if self.llm_provider == "groq" and not self.groq_api_key:
                return "rule"
            return self.llm_provider
        if self.gemini_api_key:
            return "gemini"
        if self.groq_api_key:
            return "groq"
        return "rule"

    @property
    def lang(self) -> str:
        return normalize_lang(self.post_lang)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        env = os.environ if env is None else env
        get = env.get
        return cls(
            telegram_bot_token=(get("TELEGRAM_BOT_TOKEN") or "").strip(),
            telegram_chat_id=(get("TELEGRAM_CHAT_ID") or "").strip(),
            llm_provider=normalize_provider(get("LLM_PROVIDER")),
            gemini_api_key=(get("GEMINI_API_KEY") or "").strip(),
            gemini_model=(get("GEMINI_MODEL") or "gemini-2.5-flash").strip(),
            groq_api_key=(get("GROQ_API_KEY") or "").strip(),
            groq_model=(get("GROQ_MODEL") or "llama-3.3-70b-versatile").strip(),
            saramin_access_key=(get("SARAMIN_ACCESS_KEY") or "").strip(),
            work24_auth_key=(get("WORK24_AUTH_KEY") or "").strip(),
            post_lang=normalize_lang(get("POST_LANG")),
            max_posts_per_day=_parse_int(get("MAX_POSTS_PER_DAY"), 20),
            max_per_category=_parse_int(get("MAX_PER_CATEGORY"), 6),
            min_score=_parse_int(get("MIN_SCORE"), 45),
            dry_run=_parse_bool(get("DRY_RUN"), False),
            telegram_delay_seconds=_parse_float(get("TELEGRAM_DELAY_SECONDS"), 1.5),
            max_message_len=_parse_int(get("MAX_MESSAGE_LEN"), 3800),
            db_path=(get("DB_PATH") or "data/jobs.db").strip(),
            seen_ids_path=(get("SEEN_IDS_PATH") or "data/seen_ids.json").strip(),
            seen_limit=_parse_int(get("SEEN_LIMIT"), 2000),
            dry_run_dir=(get("DRY_RUN_DIR") or "data/dry_run").strip(),
            collect_limit=_parse_int(get("COLLECT_LIMIT"), 30),
            request_timeout=_parse_float(get("REQUEST_TIMEOUT"), 12.0),
            request_connect_timeout=_parse_float(get("REQUEST_CONNECT_TIMEOUT"), 5.0),
            request_delay_seconds=_parse_float(get("REQUEST_DELAY_SECONDS"), 0.4),
            enable_wanted=_parse_bool(get("ENABLE_WANTED"), True),
            enable_saramin_web=_parse_bool(get("ENABLE_SARAMIN_WEB"), True),
            enable_jobkorea_web=_parse_bool(get("ENABLE_JOBKOREA_WEB"), True),
            enable_saramin_api=_parse_bool(get("ENABLE_SARAMIN_API"), True),
            enable_work24=_parse_bool(get("ENABLE_WORK24"), True),
            wanted_fetch_details=_parse_bool(get("WANTED_FETCH_DETAILS"), True),
            wanted_detail_budget=_parse_int(get("WANTED_DETAIL_BUDGET"), 12),
            llm_batch_size=_parse_int(get("LLM_BATCH_SIZE"), 8),
            llm_max_jobs=_parse_int(get("LLM_MAX_JOBS"), 60),
            llm_timeout_seconds=_parse_float(get("LLM_TIMEOUT_SECONDS"), 45.0),
        )

    def with_overrides(self, **overrides: Any) -> "Config":
        """Return a copy with only the given fields replaced."""
        valid = {f.name for f in fields(self)}
        unknown = set(overrides) - valid
        if unknown:
            raise AttributeError(f"Unknown config field(s): {sorted(unknown)}")
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data.update({k: v for k, v in overrides.items() if v is not None})
        return Config(**data)


def load_env_file(path: str = ".env") -> None:
    """Load ``KEY=VALUE`` pairs from a local .env file without extra dependencies."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
