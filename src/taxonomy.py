"""Keyword taxonomy, region mapping and small text helpers.

Used by the deterministic rule-based classifier (fallback when no LLM key is
configured) and by collectors to normalize regions / experience strings.
"""

from __future__ import annotations

import re
from typing import Iterable

# ---------------------------------------------------------------------------
# Category keyword weights: a "strong" hit counts 3 points, a "weak" hit 1.
# ASCII keywords are matched on word boundaries; Korean keywords as substrings.
# ---------------------------------------------------------------------------
CATEGORY_KEYWORDS: dict[str, dict[str, list[str]]] = {
    "IT": {
        "strong": [
            # Korean
            "개발자", "백엔드", "프론트엔드", "풀스택", "소프트웨어", "데이터 엔지니어",
            "데이터 분석", "데이터 사이언티스트", "머신러닝", "딥러닝", "인공지능", "생성형 AI",
            "클라우드", "데브옵스", "정보보호", "보안 엔지니어", "보안 담당", "네트워크 엔지니어",
            "시스템 엔지니어", "QA 엔지니어", "QA 매니저", "테스트 엔지니어", "안드로이드 개발",
            "iOS 개발", "웹 개발", "웹개발", "게임 개발", "게임 클라이언트", "게임 서버",
            "임베디드", "펌웨어", "알고리즘", "프로그래머", "IT 개발", "전산 개발",
            "프론트엔드 개발", "백엔드 개발", "서버 개발", "풀스택 개발", "앱 개발", "DBA",
            "MLOps", "DevOps", "SRE", "AI 엔지니어", "AI 개발", "LLM",
            # English / stacks
            "developer", "software engineer", "backend", "frontend", "full-stack", "fullstack",
            "data engineer", "data scientist", "data analyst", "machine learning",
            "deep learning", "artificial intelligence", "devops", "mlops", "security engineer",
            "cybersecurity", "cloud engineer", "qa engineer", "test engineer", "site reliability",
            "android developer", "ios developer", "web developer", "game developer",
            "python", "java", "javascript", "typescript", "react", "next.js", "node.js",
            "spring boot", "kotlin", "swift", "golang", "rust", "c++", "c#", "kubernetes",
            "docker", "aws", "gcp", "azure", "linux", "sql", "api", "unity", "unreal",
            "front-end", "back-end", "ai engineer", "ml engineer", "prompt engineer",
        ],
        "weak": [
            "개발", "엔지니어", "IT", "AI", "ML", "QA", "서버", "데이터", "모바일", "앱",
            "시스템", "보안", "클라우드", "로봇", "자율주행", "임베디드", "SW", "코딩",
            "engineer", "software", "server", "mobile", "data", "cloud", "security",
            "platform", "infra", "infrastructure", "tech", "technical",
        ],
    },
    "Business": {
        "strong": [
            # Korean
            "마케팅", "마케터", "퍼포먼스", "그로스", "브랜드 마케팅", "콘텐츠 마케팅",
            "영업", "세일즈", "기술영업", "영업관리", "사업개발", "사업 기획", "사업기획",
            "경영", "전략 기획", "전략기획", "컨설팅", "재무", "회계", "세무", "금융", "투자",
            "인사", "HR", "리크루터", "노무", "총무", "행정", "사무", "비서",
            "구매", "자재", "SCM", "물류", "유통", "무역", "수출입", "통관",
            "MD", "상품기획", "고객 성공", "CS 매니저", "리테일", "이커머스", "커머스",
            "PM", "PO", "프로덕트 매니저", "서비스 기획", "제휴", "파트너십", "비즈니스",
            "운영 관리", "운영 담당", "총괄", "매출 관리", "수익",
            # English
            "marketing", "marketer", "performance marketing", "growth marketing",
            "brand marketing", "content marketing", "sales", "business development",
            "strategy", "operations", "finance", "accounting", "accountant", "investment",
            "human resources", "recruiter", "recruiting", "procurement", "purchasing",
            "scm", "logistics", "trade", "import", "export", "e-commerce", "ecommerce",
            "merchandiser", "customer success", "project manager", "product manager",
            "product owner", "consulting", "partnership", "business analyst", "admin",
            "office manager", "ir", "treasury", "audit", "payroll", "compliance",
        ],
        "weak": [
            "기획", "운영", "고객", "CS", "관리", "담당자", "매니저", "광고", "SNS",
            "콘텐츠", "커뮤니케이션", "리서치", "조사", "분석", "지원", "사업", "서비스",
            "marketing", "sales", "business", "operations", "management", "manager",
            "planning", "customer", "support", "content", "commerce", "retail",
            "purchasing", "vendor", "b2b", "client", "account",
        ],
    },
    "English Teaching": {
        "strong": [
            # Korean
            "영어강사", "영어 강사", "원어민 강사", "원어민강사", "영어 교사", "영어교사",
            "영어 교육", "영어교육", "영어 회화", "영어회화", "영어 학원", "영어학원",
            "어학원", "유치원 영어", "초등 영어", "초등영어", "중등 영어", "중등영어",
            "고등 영어", "아동 영어", "영어 전임", "영어강사님", "원어민 교사", "영어 수업",
            "영어 캠프", "영어캠프", "영어 놀이", "키즈 영어", "파닉스", "영어 독서",
            "IELTS", "아이엘츠", "TOEFL", "토플", "TOEIC Speaking", "TESOL", "TEFL", "CELTA",
            "ESL", "EFL", "English Teacher", "English Instructor", "English teacher",
            "English instructor", "Native English", "native English", "Native Speaker",
            "native speaker", "English Academy", "English Tutor", "english tutor",
            "hagwon", "Hagwon", "영어 원어민", "외국어 강사", "외국어교육",
        ],
        "weak": [
            "강사", "교육", "교사", "교습", "수업", "학원", "teacher", "instructor",
            "tutor", "teaching", "academy", "education", "language school",
        ],
    },
}

# Scores below this threshold mean "Skip".
CATEGORY_THRESHOLD = 3
HINT_BONUS = 2

# ---------------------------------------------------------------------------
# Foreigner / visa friendliness signals
# ---------------------------------------------------------------------------
FOREIGNER_PATTERNS: list[tuple[str, str]] = [
    (r"\bF-?2\b", "Mentions F-2 visa"),
    (r"\bF-?4\b", "Mentions F-4 visa"),
    (r"\bF-?5\b", "Mentions F-5 visa"),
    (r"\bF-?6\b", "Mentions F-6 visa"),
    (r"\bE-?7\b", "Mentions E-7 work visa"),
    (r"\bE-?2\b", "Mentions E-2 teaching visa"),
    (r"\bD-?10\b", "Mentions D-10 job-seeking visa"),
    (r"\bH-?1\b", "Mentions H-1 working holiday visa"),
    (r"F\s?비자|F비자", "Mentions F-series visa"),
    (r"비자\s?지원|비자\s?스폰서|스폰서십|visa\s?sponsor", "Visa sponsorship mentioned"),
    (
        r"(?<![가-힣])비자(?=$|[\s,./·)\]]|지원|스폰서|소지|보유|발급|취득|필수|우대|무관|문제|있|없|필요|가능|요건)",
        "Visa / residency status mentioned",
    ),
    (r"체류자격|work\s?permit", "Visa / residency status mentioned"),
    (r"외국인|foreigner|foreign\s?worker|global\s?talent", "Foreign applicants mentioned"),
    (r"원어민|native\s?(english\s?)?speaker", "Native English speaker role"),
    (r"한국어\s?(불필요|못해도|없이|우대\s?없음)|no\s?korean\s?required|korean\s?not\s?required",
     "No Korean required"),
    (
        r"영어\s?(가능|우대|능통|유창|의사소통|커뮤니케이션)|english\s?(speaking|fluent|preferred|required|communication)|bilingual",
        "English-friendly workplace",
    ),
    (r"국적\s?무관|국적불문|any\s?nationality", "Any nationality welcome"),
]

# ---------------------------------------------------------------------------
# Region normalization (Korean -> "English (Korean)")
# ---------------------------------------------------------------------------
REGION_MAP: dict[str, str] = {
    "서울": "Seoul", "서울특별시": "Seoul", "서울시": "Seoul",
    "경기": "Gyeonggi", "경기도": "Gyeonggi",
    "인천": "Incheon", "인천광역시": "Incheon",
    "부산": "Busan", "부산광역시": "Busan",
    "대구": "Daegu", "대구광역시": "Daegu",
    "대전": "Daejeon", "대전광역시": "Daejeon",
    "광주": "Gwangju", "광주광역시": "Gwangju",
    "울산": "Ulsan", "울산광역시": "Ulsan",
    "세종": "Sejong", "세종특별자치시": "Sejong",
    "강원": "Gangwon", "강원도": "Gangwon", "강원특별자치도": "Gangwon",
    "충북": "Chungbuk", "충청북도": "Chungbuk",
    "충남": "Chungnam", "충청남도": "Chungnam",
    "전북": "Jeonbuk", "전라북도": "Jeonbuk", "전북특별자치도": "Jeonbuk",
    "전남": "Jeonnam", "전라남도": "Jeonnam",
    "경북": "Gyeongbuk", "경상북도": "Gyeongbuk",
    "경남": "Gyeongnam", "경상남도": "Gyeongnam",
    "제주": "Jeju", "제주도": "Jeju", "제주특별자치도": "Jeju",
    "전국": "Nationwide",
    "원격": "Remote", "재택": "Remote", "재택근무": "Remote", "Remote": "Remote",
}

# Longer keys first so "서울특별시" wins over "서울".
_REGION_KEYS = sorted(REGION_MAP.keys(), key=len, reverse=True)

_EN_REGIONS = {
    "seoul": "Seoul", "busan": "Busan", "incheon": "Incheon", "daegu": "Daegu",
    "daejeon": "Daejeon", "gwangju": "Gwangju", "ulsan": "Ulsan", "sejong": "Sejong",
    "gyeonggi": "Gyeonggi", "gangwon": "Gangwon", "chungbuk": "Chungbuk",
    "chungnam": "Chungnam", "jeonbuk": "Jeonbuk", "jeonnam": "Jeonnam",
    "gyeongbuk": "Gyeongbuk", "gyeongnam": "Gyeongnam", "jeju": "Jeju",
    "remote": "Remote", "nationwide": "Nationwide",
}

# ---------------------------------------------------------------------------
# Rule-based English title glossary (longest phrases replaced first)
# ---------------------------------------------------------------------------
TITLE_GLOSSARY: dict[str, str] = {
    # Roles
    "백엔드 개발자": "Backend Developer", "프론트엔드 개발자": "Frontend Developer",
    "풀스택 개발자": "Full-stack Developer", "서버 개발자": "Server Developer",
    "웹 개발자": "Web Developer", "앱 개발자": "App Developer",
    "안드로이드 개발자": "Android Developer", "iOS 개발자": "iOS Developer",
    "소프트웨어 엔지니어": "Software Engineer", "데이터 엔지니어": "Data Engineer",
    "데이터 분석가": "Data Analyst", "머신러닝 엔지니어": "Machine Learning Engineer",
    "AI 엔지니어": "AI Engineer", "QA 엔지니어": "QA Engineer",
    "DevOps 엔지니어": "DevOps Engineer", "보안 엔지니어": "Security Engineer",
    "임베디드 개발자": "Embedded Developer", "게임 개발자": "Game Developer",
    "프로그래머": "Programmer", "개발자": "Developer", "엔지니어": "Engineer",
    "영어강사": "English Instructor", "영어 강사": "English Instructor",
    "원어민 강사": "Native English Instructor", "원어민강사": "Native English Instructor",
    "영어 교사": "English Teacher", "영어교사": "English Teacher",
    "영어 회화 강사": "English Conversation Instructor", "영어회화 강사": "English Conversation Instructor",
    "영어 전임강사": "Full-time English Instructor", "아이엘츠 강사": "IELTS Instructor",
    "IELTS 강사": "IELTS Instructor", "토플 강사": "TOEFL Instructor",
    "퍼포먼스 마케터": "Performance Marketer", "콘텐츠 마케터": "Content Marketer",
    "그로스 마케터": "Growth Marketer", "브랜드 마케터": "Brand Marketer",
    "마케터": "Marketer", "마케팅": "Marketing", "영업 담당자": "Sales Representative",
    "기술영업": "Technical Sales", "영업": "Sales", "사업개발": "Business Development",
    "전략기획": "Strategic Planning", "서비스기획": "Service Planning",
    "상품기획": "Product Planning", "프로덕트 매니저": "Product Manager",
    "프로젝트 매니저": "Project Manager", "데이터 분석": "Data Analysis",
    "고객 성공": "Customer Success", "고객지원": "Customer Support",
    "인사 담당자": "HR Specialist", "재무 담당자": "Finance Specialist",
    "회계 담당자": "Accountant", "물류 담당자": "Logistics Specialist",
    "구매 담당자": "Procurement Specialist", "무역 담당자": "Trade Specialist",
    "사무보조": "Office Assistant", "사무": "Office Admin", "총무": "General Affairs",
    "인사": "HR", "회계": "Accounting", "재무": "Finance", "물류": "Logistics",
    "구매": "Procurement", "무역": "Trade", "기획": "Planning", "운영": "Operations",
    "매니저": "Manager", "담당자": "Staff", "팀장": "Team Lead", "리드": "Lead",
    "주니어": "Junior", "시니어": "Senior", "신입": "Entry-level", "경력": "Experienced",
    "인턴": "Intern", "정규직": "Full-time", "계약직": "Contract",
    # Common modifiers
    "퍼포먼스": "Performance", "콘텐츠": "Content", "브랜드": "Brand", "그로스": "Growth",
    "서비스": "Service", "상품": "Product", "고객": "Customer", "운영": "Operations",
    "관리": "Management", "지원": "Support", "분석": "Analysis", "연구": "Research",
    "설계": "Design", "제작": "Production", "편집": "Editorial", "번역": "Translation",
    "통역": "Interpretation", "상담": "Consulting", "연구원": "Researcher",
    "기획자": "Planner", "분석가": "Analyst", "컨설턴트": "Consultant",
    "디자이너": "Designer", "에디터": "Editor", "아티스트": "Artist",
    "품질": "Quality", "생산": "Production", "해외영업": "Overseas Sales",
    "국내영업": "Domestic Sales", "법무": "Legal", "감사": "Audit",
    "수출입": "Import/Export", "통관": "Customs", "배송": "Delivery",
    "프로젝트": "Project", "시스템": "System", "네트워크": "Network", "데이터": "Data",
    "플랫폼": "Platform", "솔루션": "Solution", "캠퍼스": "Campus", "학원": "Academy",
    "어학원": "Language Academy", "센터": "Center", "연구소": "Research Lab",
    # Major business districts (useful for rule-based English titles)
    "강남": "Gangnam", "서초": "Seocho", "판교": "Pangyo", "분당": "Bundang",
    "잠실": "Jamsil", "여의도": "Yeouido", "을지로": "Euljiro", "광화문": "Gwanghwamun",
    "선릉": "Seolleung", "역삼": "Yeoksam", "가산": "Gasan", "마곡": "Magok",
    "구로": "Guro", "종로": "Jongno", "테헤란로": "Teheran-ro",
    # Bracketed tags that show up a lot
    "신사업": "New Business", "글로벌": "Global", "국내": "Domestic", "해외": "Overseas",
    "개발": "Development", "강사": "Instructor", "교육": "Education",
}

# Pre-sorted longest-first for greedy replacement.
_GLOSSARY_KEYS = sorted(TITLE_GLOSSARY.keys(), key=len, reverse=True)

_HANGUL_RE = re.compile(r"[가-힣]")


def has_hangul(text: str) -> bool:
    return bool(_HANGUL_RE.search(text or ""))


def _ascii_pattern(keyword: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-zA-Z0-9])" + re.escape(keyword.lower()) + r"(?![a-zA-Z0-9])")


_ASCII_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}


def _match_keyword(text_lower: str, keyword: str) -> bool:
    kw = keyword.lower()
    if kw.isascii():
        pat = _ASCII_PATTERN_CACHE.get(kw)
        if pat is None:
            pat = _ascii_pattern(keyword)
            _ASCII_PATTERN_CACHE[kw] = pat
        return bool(pat.search(text_lower))
    return kw in text_lower


def category_keyword_scores(text: str) -> dict[str, int]:
    """Return raw keyword points per category for the given text."""
    text_lower = (text or "").lower()
    scores: dict[str, int] = {}
    for category, groups in CATEGORY_KEYWORDS.items():
        points = 0
        for kw in groups.get("strong", []):
            if _match_keyword(text_lower, kw):
                points += 3
        for kw in groups.get("weak", []):
            if _match_keyword(text_lower, kw):
                points += 1
        scores[category] = points
    return scores


def matched_keywords(text: str, category: str, limit: int = 6) -> list[str]:
    text_lower = (text or "").lower()
    hits: list[str] = []
    groups = CATEGORY_KEYWORDS.get(category, {})
    for kw in groups.get("strong", []) + groups.get("weak", []):
        if _match_keyword(text_lower, kw) and kw not in hits:
            hits.append(kw)
            if len(hits) >= limit:
                break
    return hits


def normalize_region(raw: str | None) -> str:
    """Return a compact bilingual region label like ``Seoul (서울)``."""
    text = (raw or "").strip()
    if not text:
        return ""
    for key in _REGION_KEYS:
        if key in text:
            eng = REGION_MAP[key]
            if key.lower() == eng.lower():
                return eng
            return f"{eng} ({key})"
    lowered = text.lower()
    for eng_key, eng_name in _EN_REGIONS.items():
        if re.search(r"(?<![a-z])" + re.escape(eng_key) + r"(?![a-z])", lowered):
            return eng_name
    return text


def clean_snippet(text: str | None, max_len: int = 150) -> str:
    """Collapse whitespace and trim a raw snippet for display."""
    if not text:
        return ""
    cleaned = re.sub(r"[\u200b\xa0]+", " ", text)
    cleaned = re.sub(r"[\t\r\n]+", " ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ·-•\u2022")
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def translate_title_rule_based(title: str) -> str:
    """Best-effort Korean->English title using the glossary.

    Returns the original title when nothing could be translated (the LLM
    providers produce proper translations; this is only the offline fallback).
    """
    if not title or not has_hangul(title):
        return title.strip()
    result = title
    replaced = False
    for key in _GLOSSARY_KEYS:
        if key in result:
            result = result.replace(key, f" {TITLE_GLOSSARY[key]} ")
            replaced = True
    result = re.sub(r"\s{2,}", " ", result).strip(" -/·")
    result = re.sub(r"\s+([,.)\]])", r"\1", result)
    result = re.sub(r"\(\s+", "(", result)
    if not replaced:
        return title.strip()
    # If barely anything was translated, keep the original title.
    remaining = len(_HANGUL_RE.findall(result))
    original = len(_HANGUL_RE.findall(title))
    if original - remaining < 2:
        return title.strip()
    return result


def find_foreigner_note(text: str) -> str:
    """Return a short English note if the text mentions visa / foreigner signals."""
    if not text:
        return ""
    notes: list[str] = []
    for pattern, label in FOREIGNER_PATTERNS:
        if re.search(pattern, text, flags=re.IGNORECASE) and label not in notes:
            notes.append(label)
        if len(notes) >= 2:
            break
    return "; ".join(notes)


def iter_unique(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out
