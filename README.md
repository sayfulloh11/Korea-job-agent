# 🇰🇷 Korea Job Agent — Daily Business, IT & English Teaching Job Digest

A portfolio-grade, **zero-cost** Python agent that researches fresh job postings across **all of South Korea** every day, classifies them into **IT**, **Business**, or **English Teaching**, writes a crisp bilingual summary (English/Korean job details inside an Uzbek channel frame), and publishes a clean Telegram digest to a public channel — fully automated with **GitHub Actions** (no server needed).

> Built for a public channel open to **everyone in Korea** (locals and foreigners alike): original Korean title & company + English title/summary + Korean key snippet, plus visa / foreigner-friendly notes when mentioned.

---

## ✨ What it does

| Step | What happens |
|---|---|
| 📡 **Collect** | Wanted (public JSON API — verified live), Saramin (HTML + official Open API when a key is set), JobKorea (best-effort HTML), Work24/고용24 (official Open API when a key is set) |
| 🧹 **Deduplicate** | `data/seen_ids.json` (git-tracked, capped at 2,000 IDs) + cross-source `company+title` and URL matching, so the same posting is **never sent twice** |
| 🧠 **Agent** | Free LLM (Google **Gemini** free tier primary, **Groq** free tier fallback) classifies → filters → enriches → ranks; a deterministic **rule-based engine** is the baseline and automatic fallback when no key / rate limits |
| 📊 **Rank & cap** | Relevance score 0–100, round-robin across the 3 categories, `MAX_PER_CATEGORY` and `MAX_POSTS_PER_DAY` caps |
| 📨 **Publish** | Telegram HTML messages (one per category, auto-chunked under Telegram's 4096 UTF-16 char limit), escaped safely, rate-limit friendly |
| 💾 **Persist** | `data/seen_ids.json` committed back by the workflow; optional local SQLite history (`data/jobs.db`) |

### The 3 categories

| Category | Emoji | Scope |
|---|---|---|
| **IT** | 💻 | Software, web/mobile/app dev, AI/ML/data, cloud/DevOps/security, QA, game dev, embedded, engineering (mechanical/electrical/robotics) |
| **Business** | 💼 | Marketing, sales, business development, strategy, finance/accounting, HR, operations, trade/logistics/procurement, customer service, retail MD, admin |
| **English Teaching** | 📚 | English teacher/instructor, native English speaker, ESL/EFL, hagwon/어학원, IELTS/TOEFL/TESOL roles |

### Posting format (`POST_LANG=uz_mix` default)

Channel framing, section titles, metadata labels and footer are in **Uzbek**; every job item carries the **original Korean title & company** + an **English title, summary and a short Korean snippet**:

```html
<b>🇰🇷 Koreya bo‘ylab kunlik ish o‘rinlari — IT, Biznes va Ingliz tili o‘qituvchilari</b>

<b>💻 IT · Dasturlash · AI · Ma’lumotlar</b>
🆕 2 ta yangi e’lon · 📅 2026-12-28

<b>1. AI 엔지니어, FDE</b>
🏢 오앤디랩
🇬🇧 Inglizcha nomi: AI Engineer, FDE
📍 Hudud: Ulsan (울산) · 울주군
🧭 Tajriba: 신입~1년
📝 Xulosa: 오앤디랩 is hiring an AI Engineer, FDE in Ulsan (울산) · 울주군. Experience: 신입~1년.
🇰🇷 Asl matndan: Co-founder 마인드 : 창업팀의 일원으로서 제품, 기술, 조직을 함께 책임질 수 있는 분 • 하네스 엔지니어링 : LLM Agent team을…
🔗 Manba: Wanted · <a href="https://www.wanted.co.kr/wd/405096">To‘liq e’lon</a>

🤖 Har kuni avtomatik yangilanadi · Manbalar: Wanted, Saramin, JobKorea, Work24
⚠️ Yuborishdan oldin e’lon shartlarini manbada tekshirib oling.
```

`POST_LANG` options:

| Value | Frame | Summary / item content |
|---|---|---|
| `uz_mix` *(default)* | Uzbek | English title + English summary + Korean snippet |
| `uz` | Uzbek | Uzbek summary + English title + Korean snippet |
| `en` | English | English title + English summary + Korean snippet |
| `ko` | Korean | Korean summary + English title + Korean snippet |

Visa / foreigner-friendly metadata label (`🛂 Viza / xorijliklar eslatmasi`) appears when the posting mentions signals like `F-2`, `F-4`, `E-7`, `비자 지원`, `원어민`, `영어 우대`, `한국어 불필요`, `no Korean required`, `비자 스폰서`, etc.

---

## 🏗 Architecture

```mermaid
flowchart LR
    subgraph Sources["Job Sources (all South Korea)"]
        W["Wanted<br/>public JSON API"]
        SW["Saramin<br/>search HTML"]
        JK["JobKorea<br/>search HTML (best-effort)"]
        SA["Saramin Open API<br/>(optional key)"]
        W24["Work24 Open API<br/>(optional key)"]
    end

    subgraph Collect["src/collectors/"]
        C["Sequential, polite collectors<br/>timeouts · delays · graceful failure"]
    end

    subgraph Store["src/storage.py"]
        S1["data/seen_ids.json<br/>git-tracked · last 2,000 IDs"]
        S2["data/jobs.db<br/>SQLite history (local)"]
    end

    subgraph Agent["src/agent.py — Agentic pipeline"]
        A1["1 · Classify<br/>LLM JSON / rule baseline"]
        A2["2 · Filter<br/>IT · Business · English Teaching"]
        A3["3 · Enrich<br/>region · experience · salary<br/>deadline · visa note · summary"]
        A4["4 · Deduplicate"]
        A5["5 · Rank & cap<br/>round-robin across 3 categories"]
    end

    subgraph LLM["Free LLM layer (src/agent.py)"]
        G["Gemini REST<br/>gemini-2.5-flash"]
        Q["Groq<br/>OpenAI-compatible"]
        R["Rule-based fallback<br/>always available offline"]
    end

    subgraph Out["src/telegram_publisher.py"]
        F["HTML formatter<br/>Uzbek frame + EN/KO content<br/>chunking < 4096 chars"]
        T["Telegram Bot API<br/>(or DRY_RUN preview)"]
    end

    W --> C
    SW --> C
    JK --> C
    SA --> C
    W24 --> C
    C --> S1
    S1 --> Agent
    A1 --> A2 --> A3 --> A4 --> A5 --> F
    A1 -. optional .-> G
    A1 -. optional .-> Q
    A1 -. always available .-> R
    F --> T
    A5 --> S2
```

### Pipeline in one line

```
collect → seen-store dedupe → agent (classify → filter → enrich → dedupe → rank/cap) → Telegram digest → persist seen IDs
```

---

## 🚀 Free setup guide (10 minutes)

You need **zero paid services**: Telegram bot is free, GitHub Actions is free, Gemini & Groq free tiers are free.

### 1) Create the Telegram bot & channel

1. Open Telegram → chat with **[@BotFather](https://t.me/BotFather)** → `/newbot` → choose a name & username.
2. Copy the token (`123456789:AA...`) → this is `TELEGRAM_BOT_TOKEN`.
3. Create a **public channel** (e.g. `@korea_job_digest`) and add your bot as an **administrator** (needed to post).
4. Get the channel ID:
   - easiest: use `@your_channel_username` directly as `TELEGRAM_CHAT_ID`, **or**
   - forward a channel post to [@userinfobot](https://t.me/userinfobot) / [@getidsbot](https://t.me/getidsbot) to get the numeric id (starts with `-100...`).

### 2) Get a free Gemini API key (optional but recommended)

1. Go to **Google AI Studio** → [aistudio.google.com/apikey](https://aistudio.google.com/apikey).
2. Create an API key for the free tier → this is `GEMINI_API_KEY`.
3. Default model: `gemini-2.5-flash` (change with `GEMINI_MODEL`, e.g. `gemini-2.0-flash`).

**Optional Groq fallback:** free key at [console.groq.com/keys](https://console.groq.com/keys) → `GROQ_API_KEY` (model `llama-3.3-70b-versatile`).

> No LLM key at all? The agent still runs with the deterministic rule engine (`LLM_PROVIDER=rule`), and automatically falls back per batch if the LLM is rate-limited or fails.

### 3) Add GitHub Secrets & Variables

Push the repo to GitHub, then in **Settings → Secrets and variables → Actions**:

**Secrets** (Settings → Secrets → Actions):

| Secret | Required | Purpose |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | ✅ real runs | BotFather token |
| `TELEGRAM_CHAT_ID` | ✅ real runs | `@channel` or `-100...` |
| `GEMINI_API_KEY` | recommended | Primary free LLM |
| `GROQ_API_KEY` | optional | Secondary free LLM |
| `SARAMIN_ACCESS_KEY` | optional | Enables official Saramin Open API (`oapi.saramin.co.kr`) |
| `WORK24_AUTH_KEY` | optional | Enables Work24/고용24 Open API |

**Variables** (Settings → Variables → Actions, all optional):

| Variable | Default | Notes |
|---|---|---|
| `POST_LANG` | `uz_mix` | `uz_mix` · `uz` · `en` · `ko` |
| `LLM_PROVIDER` | `auto` | `auto` · `gemini` · `groq` · `rule` |
| `GEMINI_MODEL` / `GROQ_MODEL` | `gemini-2.5-flash` / `llama-3.3-70b-versatile` | |
| `MAX_POSTS_PER_DAY` | `20` | Total postings per day |
| `MAX_PER_CATEGORY` | `6` | Per-category cap |

The workflow [`.github/workflows/daily-jobs.yml`](.github/workflows/daily-jobs.yml) runs **daily at 00:00 UTC = 09:00 KST** (edit the `cron:` line to change the time) and also exposes **Run workflow** (`workflow_dispatch`) with optional `dry_run`, `limit`, `lang`, `provider` inputs.

It runs tests → runs the agent → commits the updated `data/seen_ids.json` back to the repo (with `permissions: contents: write`) so the next day never re-posts the same job.

### 4) Test manually from the Actions tab

Actions → **Daily Korea Job Digest** → **Run workflow** → set `dry_run = true` first to see the logs without posting.

---

## 💻 Local usage

```bash
cd korea-job-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env       # fill in keys later; optional for dry runs

# Offline-safe / free dry run with the rule engine (no API key needed):
python -m src.main --dry-run --provider rule --limit 5

# Try another language:
python -m src.main --dry-run --lang en --limit 5

# Live run (posts to Telegram; needs TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID):
python -m src.main
```

Useful flags:

| Flag | Meaning |
|---|---|
| `--dry-run` | Print digest + save HTML preview to `data/dry_run/`, never call Telegram; does **not** persist seen IDs |
| `--limit N` | Max postings to publish this run (overrides `MAX_POSTS_PER_DAY`) |
| `--lang uz_mix\|uz\|en\|ko` | Override `POST_LANG` |
| `--provider auto\|gemini\|groq\|rule` | Override `LLM_PROVIDER` |
| `--collect-limit N` | Per-collector fetch cap (default `30`) |
| `--max-per-category N` | Per-category cap (default `6`) |
| `--collectors wanted,saramin_web,…` | Run only a subset of collectors |
| `--date YYYY-MM-DD` | Digest date (default: today, KST) |
| `--ignore-seen` | Ignore `data/seen_ids.json` (re-evaluate everything) |
| `--mark-seen` | Persist seen IDs even in `--dry-run` |
| `-v` / `--verbose` | Debug logging |

### 🐳 Docker (run anywhere, e.g. a VPS with cron)

```bash
docker build -t korea-job-agent .

# Dry run:
docker run --rm -v "$(pwd)/data:/app/data" korea-job-agent \
  python -m src.main --dry-run --provider rule --limit 5

# Real run with .env:
docker run --rm --env-file .env -v "$(pwd)/data:/app/data" korea-job-agent
```

Example crontab (09:00 KST) on a server:

```cron
0 0 * * * cd /opt/korea-job-agent && docker run --rm --env-file .env -v "$PWD/data:/app/data" korea-job-agent >> cron.log 2>&1
```

---

## ⚙️ Configuration reference

All settings are environment variables (see [`.env.example`](.env.example)):

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | — | BotFather token |
| `TELEGRAM_CHAT_ID` | — | Channel id or `@username` |
| `LLM_PROVIDER` | `auto` | `auto` = Gemini if key set → Groq if key set → rule |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | — / `gemini-2.5-flash` | Google Gemini REST API |
| `GROQ_API_KEY` / `GROQ_MODEL` | — / `llama-3.3-70b-versatile` | Groq OpenAI-compatible API |
| `POST_LANG` | `uz_mix` | `uz_mix` · `uz` · `en` · `ko` |
| `MAX_POSTS_PER_DAY` | `20` | Total posts per digest |
| `MAX_PER_CATEGORY` | `6` | Cap for IT / Business / English Teaching each |
| `MIN_SCORE` | `45` | Minimum relevance score to keep a posting |
| `DRY_RUN` | `false` | Print + save preview, no Telegram |
| `DB_PATH` | `data/jobs.db` | SQLite history file (local only) |
| `SEEN_IDS_PATH` | `data/seen_ids.json` | Git-tracked dedupe store |
| `SEEN_LIMIT` | `2000` | Max IDs kept in `seen_ids.json` |
| `DRY_RUN_DIR` | `data/dry_run` | Preview HTML output folder |
| `COLLECT_LIMIT` | `30` | Per-collector fetch cap |
| `REQUEST_TIMEOUT` / `REQUEST_CONNECT_TIMEOUT` | `12` / `5` | Seconds (connect timeout keeps blocked boards fast) |
| `REQUEST_DELAY_SECONDS` | `0.4` | Polite pause between source requests |
| `ENABLE_WANTED` / `ENABLE_SARAMIN_WEB` / `ENABLE_JOBKOREA_WEB` / `ENABLE_SARAMIN_API` / `ENABLE_WORK24` | `true` | Toggle collectors |
| `WANTED_FETCH_DETAILS` / `WANTED_DETAIL_BUDGET` | `true` / `12` | Fetch Wanted job detail text (requirements/tasks) for a bounded number of jobs |
| `LLM_BATCH_SIZE` | `8` | Postings per LLM request |
| `LLM_MAX_JOBS` | `60` | Max postings sent to the LLM per run (top pre-ranked) |
| `SARAMIN_ACCESS_KEY` | — | Official Saramin Open API key (optional) |
| `WORK24_AUTH_KEY` | — | Official Work24/고용24 Open API key (optional) |

---

## 📡 Data sources & verified status

| Source | Module | How | Status |
|---|---|---|---|
| **Wanted (원티드)** | `src/collectors/wanted_api.py` | Public JSON endpoints used by the website (`/api/v4/jobs?tag_type_id=…` + `/api/v4/jobs/{id}` details + keyword search for teaching) | ✅ **Verified live** — returns real IT, Business and English Teaching jobs across Korea |
| **Saramin (사람인)** | `src/collectors/saramin_web.py` | Public search HTML (defensive selectors + link fallback) | ⚠️ Best-effort — blocked/timeout in the build sandbox (datacenter IP); graceful `fail` report, pipeline continues |
| **JobKorea (잡코리아)** | `src/collectors/jobkorea_web.py` | Public search HTML | ⚠️ Best-effort — often blocks automated traffic; reports cleanly |
| **Saramin Open API** | `src/collectors/saramin_api.py` | Official `oapi.saramin.co.kr/job-search` (free key) | 🔑 Enabled automatically when `SARAMIN_ACCESS_KEY` is set |
| **Work24 / 고용24** | `src/collectors/work24_api.py` | Official `callOpenApiSvcInfo210L01.do` XML list (free key) | 🔑 Enabled automatically when `WORK24_AUTH_KEY` is set |

Wanted job-group IDs (`tag_type_id`) used: `518` 개발 · `10566` 정보보호 · `959` 게임 제작 · `513` 엔지니어링·설계 → **IT**; `523` 마케팅·광고 · `507` 경영·비즈니스 · `530` 영업 · `517` HR · `508` 금융 · `532` 물류·무역 · `510` 고객서비스·리테일 → **Business**; `10101` 교육 (only `10106 외국어교육` / English-titled roles) + keyword queries (`영어강사`, `원어민 강사`, `영어회화`, `English teacher`, …) → **English Teaching**.

Politeness: collectors make **sequential single requests only** (no concurrency), small page sizes, bounded detail budget (`WANTED_DETAIL_BUDGET`), timeouts, and stop retrying on the first network failure. Each collector returns a report; a blocked source never breaks the run.

---

## 🧪 Tests

```bash
pytest -q
# 27 passed in ~0.3s
```

`tests/test_pipeline.py` covers (all offline, no network):

- config defaults, provider resolution (Gemini / Groq / rule fallback), language aliases, `MAX_PER_CATEGORY`
- rule-based classifier for **all 3 categories** + Skip, hint weighting, field extraction (region / experience / degree / salary / deadline / visa note), summaries in `uz_mix`, `uz`, `en`, `ko`
- LLM result merging, Skip handling, JSON extraction, rate-limit/failure fallback to rules; mocked Gemini & Groq HTTP request/response shapes (primary + fallback providers)
- dedupe by uid / URL / company+title, ranking, round-robin caps across 3 categories
- `SeenStore`: JSON round-trip, 2,000-ID cap trimming, filter-new, SQLite history
- Telegram formatting: HTML escaping, Uzbek labels, Korean title + English title/summary, 3 category sections, all 4 languages, chunking under limit with continuation headers + footer on last chunk
- end-to-end dry-run (preview file written, seen IDs not persisted), real-run publish-once + dedupe on second day, all-collectors-failed exit code
- collector parsers from fixtures: Wanted JSON + detail, Saramin HTML (cards + fallback), JobKorea HTML, Saramin Open API JSON (+ error), Work24 XML (+ error)

---

## 🎬 Sample dry-run output (verified)

Command: `python -m src.main --dry-run --provider rule --limit 5 --date 2026-12-28`

```text
📡 Collectors
  wanted         ok    142 postings  (17.8 s)
  saramin_web    fail  CollectorError: network error: ConnectTimeout  (5.0 s)
  jobkorea_web   fail  CollectorError: network error: ConnectTimeout  (5.0 s)

🧠 Agent: provider=rule kept=5 skipped=10 dupes=0 per_category={'IT': 2, 'Business': 2, 'English Teaching': 1}

========== TELEGRAM MESSAGE 1/3 · category=IT · 1189 chars ==========
<b>🇰🇷 Koreya bo‘ylab kunlik ish o‘rinlari — IT, Biznes va Ingliz tili o‘qituvchilari</b>

<b>💻 IT · Dasturlash · AI · Ma’lumotlar</b>
🆕 2 ta yangi e’lon · 📅 2026-12-28

<b>1. AI Agent Engineer</b>
🏢 네오사피엔스(타입캐스트)
📍 Hudud: Seoul (서울) · 강남구
🧭 Tajriba: 경력 3~8년
📝 Xulosa: 네오사피엔스(타입캐스트) is hiring an AI Agent Engineer in Seoul (서울) · 강남구. Experience: 경력 3~8년.
🇰🇷 Asl matndan: AI Agent 또는 LLM chatbot 제품 개발 경험: 출시 후 운영하며 드러난 문제를 고쳐 본 경험 • RAG 파이프라인 구축 경험: 형식이 제각각인 문서를…
🔗 Manba: Wanted · <a href="https://www.wanted.co.kr/wd/405164">To‘liq e’lon</a>

<b>2. AI 엔지니어, FDE</b>
🏢 오앤디랩
🇬🇧 Inglizcha nomi: AI Engineer, FDE
📍 Hudud: Ulsan (울산) · 울주군
🧭 Tajriba: 신입~1년
📝 Xulosa: 오앤디랩 is hiring an AI Engineer, FDE in Ulsan (울산) · 울주군. Experience: 신입~1년.
🇰🇷 Asl matndan: Co-founder 마인드 : 창업팀의 일원으로서 제품, 기술, 조직을 함께 책임질 수 있는 분 • 하네스 엔지니어링 : LLM Agent team을…
🔗 Manba: Wanted · <a href="https://www.wanted.co.kr/wd/405096">To‘liq e’lon</a>

🤖 Har kuni avtomatik yangilanadi · Manbalar: Wanted, Saramin, JobKorea, Work24
⚠️ Yuborishdan oldin e’lon shartlarini manbada tekshirib oling.

========== TELEGRAM MESSAGE 2/3 · category=Business · 1523 chars ==========
… [스테니] 글로벌 마케터 (사각코퍼레이션, Seoul (서울) · 서초구, English-friendly workplace note) …

========== TELEGRAM MESSAGE 3/3 · category=English Teaching · 922 chars ==========
… 영어 R&amp;D Content Developer (계약직) (폴리인스퍼레이션, Seoul (서울) · 송파구) …

📝 Preview saved to: data/dry_run/digest_2026-12-28_uz_mix.html
```

A full rendered copy of the preview is kept at [`docs/sample-output.html`](docs/sample-output.html).

> **Honest notes from the sandbox run:** Wanted returned **142 real postings** (IT / Business / English Teaching). Saramin and JobKorea search pages timed out from this sandbox network (`ConnectTimeout`), so those two collectors reported `fail` and the pipeline continued — they may work from GitHub Actions runners, or you can enable the official **Saramin Open API** / **Work24** keys for reliable extra sources. With `--provider rule`, `title_en` is glossary-based (partial English for Korean-only titles); with `GEMINI_API_KEY` / `GROQ_API_KEY` set, the LLM produces full natural-English titles and 1–2 line summaries.

---

## 🗂 Project structure

```
korea-job-agent/
├── .github/workflows/daily-jobs.yml   # Daily 09:00 KST schedule + manual dispatch + seen-id commit
├── data/                              # seen_ids.json (tracked at runtime) · jobs.db (local) · dry_run/
├── docs/sample-output.html            # Rendered sample dry-run digest
├── src/
│   ├── config.py                      # Env-driven dataclass config + provider/lang resolution
│   ├── models.py                      # JobPosting model + stable uid/dedupe keys
│   ├── taxonomy.py                    # 3-category keywords, regions, visa signals, title glossary
│   ├── collectors/
│   │   ├── base.py                    # Collector interface + polite HTTP helpers
│   │   ├── wanted_api.py              # Wanted public JSON (verified live) + detail enrichment
│   │   ├── saramin_web.py             # Saramin search HTML (best-effort)
│   │   ├── jobkorea_web.py            # JobKorea search HTML (best-effort)
│   │   ├── saramin_api.py             # Official Saramin Open API (optional key)
│   │   └── work24_api.py              # Official Work24 Open API XML (optional key)
│   ├── agent.py                       # Rule engine + Gemini/Groq LLM client + agent pipeline
│   ├── storage.py                     # SeenStore (git-friendly JSON) + SQLite history
│   ├── telegram_publisher.py          # Uzbek/EN/KO HTML formatter, chunking, Bot API publisher
│   └── main.py                        # CLI: run_pipeline() orchestration
├── tests/test_pipeline.py             # 27 offline tests (pytest)
├── requirements.txt · pytest.ini
├── .env.example · .gitignore · .dockerignore · Dockerfile
└── README.md
```

---

## 🔒 Reliability & responsible use

- **No secrets in code or git** — everything comes from env vars / GitHub Secrets; `.env` is gitignored.
- **Dry-run by default is safe** — `--dry-run` prints the exact Telegram HTML and saves a preview without touching Telegram; seen IDs are only persisted on real runs (or with `--mark-seen`).
- **Partial Telegram failures** — only categories whose messages were delivered are marked as seen; failed categories are retried next run.
- **All collectors failed** → exit code 1, nothing published, nothing marked seen.
- **No false "empty" posts** — if there are no new matching jobs, nothing is sent to the channel.
- **UTF-16-safe chunking** — messages are measured in UTF-16 code units (how Telegram counts) with a safety margin below 4096; rate-limit (`429 retry_after`) is respected.
- **Job boards change** — HTML scrapers are best-effort by design; official APIs (Saramin, Work24) are preferred when keys are provided. Respect each site's terms and keep request volume low.

### Ideas / roadmap

- More categories (Design, Healthcare, Logistics-only) via `taxonomy.py` + `CATEGORY_ORDER`
- Weekly "top picks" recap message from `data/jobs.db` history
- Optional LinkedIn / Incruit / Jumpit collectors
- Per-category channel routing (e.g. separate topics) or `MAX_PER_DAY` per category

---

## 📄 License

MIT — use it, fork it, publish your own channel with it.
