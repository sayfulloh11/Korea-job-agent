"""Core data models shared by collectors, the agent pipeline and the publisher."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .config import VALID_CATEGORIES

OTHER_CATEGORY = "Other"


def _norm_key_part(value: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", (value or "").lower())


@dataclass
class JobPosting:
    """A single normalized job posting."""

    id: str
    source: str
    title: str
    company: str
    url: str
    region: str = ""
    category: str = OTHER_CATEGORY
    experience: str = ""
    degree: str = ""
    salary: str = ""
    deadline: str = ""
    posted_date: str = ""
    summary: str = ""
    title_en: str = ""
    key_snippet: str = ""
    tags: list[str] = field(default_factory=list)
    foreigner_friendly_note: str = ""
    raw_text: str = ""
    score: int = 0
    category_hint: str = OTHER_CATEGORY
    hint_weight: int = 2  # how strongly the source category hint is trusted by rule classifier
    reason: str = ""

    # ------------------------------------------------------------------ keys
    def uid(self) -> str:
        """Stable unique identifier used for deduplication and the seen store."""
        if self.id:
            return self.id
        if self.url:
            return f"{self.source}:url:{hashlib.sha1(self.url.encode('utf-8')).hexdigest()[:16]}"
        basis = f"{self.company}|{self.title}|{self.region}".encode("utf-8")
        return f"{self.source}:hash:{hashlib.sha1(basis).hexdigest()[:16]}"

    def content_key(self) -> str:
        """Loose key (company + title) to catch the same job from two sources."""
        return f"{_norm_key_part(self.company)}|{_norm_key_part(self.title)}"

    def url_key(self) -> str:
        return self.url.split("?")[0].rstrip("/") if self.url else ""

    @property
    def is_valid_category(self) -> bool:
        return self.category in VALID_CATEGORIES

    # -------------------------------------------------------------- serialize
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobPosting":
        valid = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        cleaned = {k: v for k, v in data.items() if k in valid}
        if cleaned.get("tags") is None:
            cleaned["tags"] = []
        return cls(**cleaned)
