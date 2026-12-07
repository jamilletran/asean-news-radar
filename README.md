# 🛰️ ASEAN Cross-Border News Radar

> An AI-powered regional intelligence platform that monitors **32 local-language and English news feeds** across **Vietnam (`VN`), Malaysia (`MY`), Indonesia (`ID`), Philippines (`PH`), and Thailand (`TH`)**, flags stories with cross-border business and policy significance, translates them into English, clusters related developments across markets, checks prior coverage by **The Business Times (`SG`)**, sends tracked email briefings, and generates full-context editorial story pitches.

---

## 1. System Architecture

```mermaid
flowchart LR
    subgraph COLLECT["① Collect"]
        RSS["32 RSS Feeds\n🇻🇳 🇲🇾 🇮🇩 🇵🇭 🇹🇭 + 🇸🇬 BT\nBusiness + Politics/Policy"]
        MANUAL["Manage News Sources\n(Market Filter + Add / Edit)"]
    end

    subgraph PROCESS["② Process"]
        PARSE["Clean, Deduplicate, Tag,\nDetect Markets & Extract RSS Images"]
        TRANSLATE["Auto-Translate to English\n(Gemini Flash + 429 Fallback)"]
        EMBED["384-d Vector Embeddings\n(all-MiniLM-L6-v2 + ChromaDB)"]
    end

    subgraph ANALYSE["③ Analyse"]
        SCORE["Cross-Border & BT\nRelevance Scoring (0–10)"]
        CLUSTER["7-Day Multi-Country Clustering\n(8-Cluster AI Polish + Parallel & Contrast)"]
        BTCHECK["BT Prior Coverage Check\n& Cluster Photo Resolution"]
    end

    subgraph ACT["④ Newsroom Interface, Briefs & Ops"]
        LAND["Public Landing Page\n(Clickable Top 3 Topics + Deep Links)"]
        DASH["Desktop & Mobile PWA Dashboard\n(2 Top Tabs + Inline Sources / 3 Mobile Tabs)"]
        READER["On-Demand Full-Story\nExtractor & Translator"]
        PITCH["AI Email Pitch Composer\n(Groq / Gemini + Live Web Search)"]
        BRIEF["Scheduled Email Briefs & Tracking\n(Google Sheet + Saturday Weekly Report)"]
    end

    RSS --> PARSE
    MANUAL --> PARSE
    PARSE --> TRANSLATE
    TRANSLATE --> EMBED
    EMBED --> SCORE
    SCORE --> CLUSTER
    CLUSTER --> BTCHECK
    BTCHECK --> LAND
    LAND --> DASH
    DASH --> READER
    DASH --> PITCH
    DASH --> BRIEF
```

---

## 2. Core Pipeline Specifications

### Layer 1: Multi-Market RSS Ingestion & City/Country Detection (`collect.py`, `feeds.json`)
- **Coverage Scope:** Monitors **32 RSS/Atom feeds** across five ASEAN focus markets (**Vietnam `VN`**, **Malaysia `MY`**, **Indonesia `ID`**, **Philippines `PH`**, **Thailand `TH`**) plus **Singapore (`SG`)** regional & *The Business Times* benchmark feeds.
- **Shared Country & City Hub Dictionary (`COUNTRY_MENTIONS`, `detect_mentioned_countries()`):** Word-boundary regex matching across **32 markets**:
  - **All ASEAN-6 Countries + 6+ Major Cities / Economic Hubs Each:**
    - `VN`: Hanoi, Ho Chi Minh / HCMC, Da Nang, Hai Phong, Can Tho, Nha Trang, Binh Duong, Vung Tau, Long Thanh
    - `MY`: Kuala Lumpur, Penang, George Town, Johor Bahru / Johor, Ipoh, Kuching, Kota Kinabalu, Shah Alam, Putrajaya
    - `ID`: Jakarta, Surabaya, Bandung, Medan, Semarang, Makassar, Batam, Bali, Denpasar, Nusantara
    - `PH`: Manila, Quezon City, Makati, Cebu, Davao, Iloilo, Clark, Cagayan de Oro
    - `TH`: Bangkok, Chiang Mai, Phuket, Pattaya, Chonburi, Rayong, Hat Yai, Khon Kaen
    - `SG`: Singapore, Changi, Jurong, Tuas, Marina Bay, Sentosa, Punggol, Woodlands (`MAS`, `SGX`, `Temasek`, `GIC`)
  - **26 Major Regional & Global Markets:** `CN` (incl. Hong Kong), `JP`, `KR`, `TW`, `IN`, `AU`, `NZ`, `US`, `CA`, `UK`, `EU`, `DE`, `FR`, `NL`, `CH`, `IT`, `ES`, `AE`, `SA`, `QA`, `IL`, `TR`, `RU`, `BR`, `MX`, `ZA`.
- **Deduplication & Traceability:** Normalizes HTML and whitespace, generates a deterministic 24-character SHA-256 `id` per article URL/title, logs HTTP status codes (`200`, `403`, `404`, `429`) in `feed_logs`, and preserves canonical source URLs and UTC timestamps in SQLite (`data/articles.db`).

| 🇻🇳 Vietnam (`vi`) | 🇲🇾 Malaysia (`ms` / `en`) | 🇮🇩 Indonesia (`id`) | 🇵🇭 Philippines (`en`) | 🇹🇭 Thailand (`en` / `th`) | 🇸🇬 Regional & Benchmark (`en`) |
|---|---|---|---|---|---|
| VnExpress Kinh Doanh | Malaysiakini (BM) | ANTARA News Ekonomi | Philippine Daily Inquirer | Bangkok Post (Business) | The Straits Times (Asia) |
| VnExpress Thế Giới | Astro Awani Bisnes | ANTARA News Politik | BusinessWorld Online | Prachachat Turakij | Nikkei Asia (ASEAN & Asia) |
| Tuổi Trẻ Kinh Doanh | Berita Harian Bisnes | CNBC Indonesia Market | Philippine News Agency | The Standard Thailand | The Business Times (Benchmark) |
| Thanh Niên Kinh Tế | Utusan Malaysia | Republika Ekonomi | Rappler | Thairath (National News) | |
| CafeF Vĩ Mô & TTCK | The Edge Malaysia | Bisnis Indonesia | Philstar | Matichon (Politics & Economy) | |
| Dân Trí Kinh Doanh | | Kontan Investasi | | | |
| Người Quan Sát | | | | | |

---

### Layer 2: Multilingual Translation & Vector Indexing (`translate.py`, `embed.py`)

#### A. Two-Tier Translation Engine (`translate.py`)
- **Primary Model:** **Gemini 3.8 Flash (`gemini-3.8-flash`)** accessed via HTTP `POST` (`x-goog-api-key` header, `temperature: 0.0`, `thinkingBudget: 0`, strict JSON output schema, and `<articles_data>` XML separation to prevent prompt injection).
- **Languages Supported:** Vietnamese (`vi`), Bahasa Malaysia (`ms`), Bahasa Indonesia (`id`), and Thai (`th`).
- **429 Circuit-Breaker & Resilient Fallback:** If Gemini returns `HTTP 429` (rate limit / quota reached), the circuit-breaker immediately switches all remaining batches in that run to Google Translate (`gtx`), avoiding repeated failed requests while ensuring 100% translation coverage.
- **Balanced Market Queue:** Uses `ROW_NUMBER() OVER (PARTITION BY country ...)` so every batch processes an equal share of non-English ASEAN markets.

#### B. Semantic Vector Store (`embed.py`)
- **Embedding Model:** `sentence-transformers` (`all-MiniLM-L6-v2`), producing **384-dimensional unit-normalized embeddings** (`normalize_embeddings=True`).
- **Vector Database:** Persistent **ChromaDB** collection (`asean_news_articles`, `hnsw:space = cosine`) stored in `data/chroma`.

---

### Layer 3: Cross-Border Editorial Scoring & Clustering (`score.py`)

#### A. Multilingual Signal Dictionary & High-Stakes Triggers
- **Preliminary Categories (`TOPIC_DICTIONARIES`):** `Trade & Supply Chain`, `Banking & Finance`, `Investment & M&A`, `Corporate & Business`, `Energy & Commodities`, `Tech & Digital Economy`, and `Regional & ASEAN Policy` across **English (`en`), Vietnamese (`vi`), Malay (`ms`), Indonesian (`id`), Thai (`th`), and Filipino (`tl`)**, with Unicode word-boundary matching for spaced scripts and direct substring matching for unspaced Thai text.
- **High-Stakes Triggers (`HIGH_STAKES_SIGNALS` & `LIGHTWEIGHT_SIGNALS` in `collect.py`):** Single shared dictionary of **62 editorial triggers** (with `LIGHTWEIGHT_SIGNALS` derived 1:1 for Vercel serverless live-fetch) covering critical minerals, mining, energy/power/fuel/LNG/green finance, rail & infrastructure, manufacturing/factories, capital markets/equity/M&A/lending/debt, GDP/economic growth, central bank rates, currency movements, index reviews (`FTSE Russell`, `MSCI`), and cross-border corporate expansion (`venture abroad`, `overseas expansion`, `expand abroad`, `regional expansion`, `cross-border`, `globalisation`, `internationalisation`, `global`, `international`).

#### B. Two-Tier Editorial Scoring Engine
Each article is evaluated on two `0.0 – 10.0` scales (`cross_border_score` and `bt_relevance_score`) plus `affected_countries`, `ai_topic_category` (validated against `ALLOWED_CATEGORIES`), and a one-sentence `why_it_matters`:
1. **Tier 1 — Gemini 3.8 Flash Structured Prompt:** Uses a six-part editorial prompt with ChromaDB cross-border neighbors and strict JSON output at `temperature = 0.0`. Includes an **early `429` circuit-breaker** that switches remaining batches directly to Tier 2 on rate-limit errors.
2. **Tier 2 — Hybrid Vector + Signal Scorer (Automatic Fallback):** Combines ChromaDB cross-country cosine similarity, `detect_mentioned_countries()` multi-country/city detection, and high-stakes triggers:
   - **Multi-Country / Multi-City Boost:** Stories mentioning **2+ distinct countries or major cities** receive automatic relevance floors (`cross_border_score >= 6.4–7.4+`, `bt_relevance_score >= 6.2–7.2+`, higher when 2+ ASEAN-6 markets or `SG` are involved).
   - **Explicit Abstention Rule:** Purely domestic stories with no cross-border, keyword, or high-stakes signals are capped at `<= 2.0` (`"Local / Domestic Only"` / `"unknown"`).

#### C. Tightened Multi-Country Story Clustering, Cluster Photos & BT Coverage Check
- **Hybrid Pair & Cluster Verification (`build_cross_border_clusters()`):**
  - `extract_specific_subject_tokens()` normalizes multi-word phrases (`data centre`, `interest rate`, `undersea cable`, `supply chain`, etc.) and business/policy synonyms (`CLUSTER_TOKEN_SYNONYMS` across Tech/AI, Trade/Curbs, Banking/FX, M&A/Markets, and Energy/Infrastructure) while filtering broad terms via `GENERIC_CLUSTER_STOPWORDS`.
  - Initial cross-country pairs require **a 7-day UTC time window** (`_within_cluster_time_window`), `cosine similarity >= 0.55`, and `>= 2` shared specific subject tokens (or `>= 0.60` with `1` shared token, or `>= 0.78` near-identical translation); additional articles must satisfy `min_sim_to_pair >= 0.48` and `max_sim_to_pair >= 0.55` (`>= 0.54` for single-token matches).
  - **Top-Weighted Cluster `BT Fit`:** Uses `0.55 × mean_bt + 0.45 × max_bt` plus a multi-country synergy boost (`+0.4` for 2+ ASEAN markets, `+0.7` for 3+ markets, capped at `9.8`) and optional AI `cluster_bt_score` uplift.
- **Umbrella Cluster Headlines, Photos & BT Check:**
  - `polish_cluster_headers_with_gemini()` processes **all** clusters in **8-cluster chunks** (`45s` timeout, up to 3 retries) via Groq or Gemini Flash, enforcing root-news-first structure, **Cross-Border Parallel & Contrast** framing (across both policy/regulation and corporate/sector activity), **No Repetition**, `_ensure_complete_overview()`, and number verification (`ov_nums.issubset(source_nums)`).
  - The fallback (`build_synthesized_cluster_header()`) aligns headline and Sentence 1 to the same article and deduplicates subsequent points via `_is_duplicate_point()` (5-char stem overlap + `all-MiniLM-L6-v2` cosine similarity `>= 0.50`).
  - `_resolve_cluster_image()` scans all member articles for RSS `image_url` or HTML-unescaped `og:image`/`twitter:image`, and compares each cluster centroid against *The Business Times* (`SG`) embeddings (`>= 0.50` with subject-token overlap, or `>= 0.58`).

---

### Layer 4: Newsroom Web Dashboard, Serverless Live-Fetch & Budget Monitor (`app.py`, `article_reader.py`, `pitch_generator.py`, `usage_monitor.py`)

```mermaid
sequenceDiagram
    participant ED as Editor / Correspondent
    participant WEB as Web Dashboard (Flask / Vercel)
    participant READ as article_reader.py
    participant PITCH as pitch_generator.py
    participant MON as usage_monitor.py
    participant EXT as Source Portals & Live Web Search
    participant AI as Gemini 3.8 Flash

    ED->>WEB: Load Dashboard ("Cross-Border Story Topics" default tab)
    WEB->>MON: Log egress bytes & check Gemini/Vercel limits
    ED->>WEB: Click "Check for Latest Stories"
    WEB->>EXT: 4-sec parallel RSS live-fetch on Vercel (/tmp snapshot)
    ED->>WEB: Click "Draft Pitch Email from Topic" (any 6+ story or cluster)
    WEB->>PITCH: POST /api/pitch (article_id and/or cluster_id)
    PITCH->>READ: Load full translated texts
    PITCH->>EXT: Live web search + site:businesstimes.com.sg check
    PITCH->>AI: Synthesize <=200-word pitch (with fallback if 429)
    AI->>MON: Record usageMetadata tokens & HTTP status
    PITCH-->>WEB: Structured pitch email (Subject, Recipients, Body, Sources)
```

1. **Public Landing & Responsive PWA Dashboard (`templates/landing.html`, `templates/index.html`, `app.py`):**
   - **Landing Page (`/`):** BT-styled public first screen with clickable **Top 3 Cross-Border Topics Today** expanding inline overviews, `BT Check`, and `/dashboard?cluster=<cluster_id>` deep links.
   - **Desktop vs. Mobile PWA (`/dashboard`, `/manifest.json`, `/sw.js`):** Desktop uses a sticky 2-tab bar (**🌏 Cross-Border Story Topics** + **📰 All Regional Stories**) with **Cross-Border Clusters** in the stats bar, an inline market-filterable **⚙️ Manage News Sources** panel next to *Articles Monitored by Market*, and left-aligned cluster photos. Mobile (`<= 768px`) runs as an installable iPhone/Android home-screen PWA with a fixed 3-tab bottom bar.
   - **All Regional Stories:** Filters strictly by publication country for `VN`, `MY`, `ID`, `PH`, and `TH` (and `affected_countries` for `SG` *Connected to Singapore*), with **✉️ Draft Pitch** on every `6+` story.
   - **Guided Quick Tour:** Highlights each active section with a fixed red focus ring (`#ef4444`), starting with Market Stats (Step 1) and Manage News Sources (Step 2).
2. **Editorial Pitch Composer (`pitch_generator.py`):**
   - Enriches clusters or standalone `6+` stories with thematic cross-country retrieval (`fetch_thematic_country_articles()`) and live web/`site:businesstimes.com.sg` searches.
   - Outputs a non-redundant 1–2 sentence `NEWS SUMMARY`, ASEAN-wide business/investor significance, story-specific angles (Feature, 1-line Special Project Blueprint, Short Video, and Social Carousel), and `[Country-Publication] [Headline](URL)` links with rich-HTML clipboard copy.
3. **Scheduled Email Briefs & Open/Click Tracking (`morning_digest.py`, `weekly_analytics.py`, `google_sheet_webhook.gs`):**
   - Sends SGT topic briefings (`08:00`, `11:00`, `14:00`, `17:00 SGT`) with per-topic **`Open Topic & Draft Pitch →`** buttons, HMAC-verified open pixels (`/t/o`), and click redirects (`/t/c`) logged to Google Sheets (`EMAIL_TRACKING_WEBHOOK_URL`) and `/api/email-analytics`.
   - `weekly_analytics.yml` runs every Saturday at **08:00 AM SGT** (`0 0 * * 6` UTC) to email the weekly engagement report to `jtran@sph.com.sg`.
4. **4-Second Serverless Live-Fetch (`fast_serverless_refresh()` in `app.py`):**
   - On Vercel's read-only filesystem, clicking **Check for Latest Stories** (`POST /api/refresh`) concurrently fetches all 32 feeds (`ThreadPoolExecutor`), translates & scores new items via `score_article_lightweight()`, and saves the live snapshot to `/tmp`, updating the **Latest update: X ago** timestamp.
5. **Budget & Usage Limit Alerts (`usage_monitor.py`):**
   - Tracks Gemini API requests, `usageMetadata` tokens, and `HTTP 429` rate-limit events across `translate.py`, `score.py`, and `pitch_generator.py`, plus HTTP egress bandwidth and invocations via `@app.after_request` in `app.py`.
   - Exposes `GET /api/usage` and `POST /api/usage/limits`, surfacing live meters, a top alert banner, editable thresholds in the **📊 Limits** modal, and optional `ALERT_WEBHOOK_URL` notifications.
6. **Automated Pipeline & Snapshot Persistence (`pipeline.py`, `.github/workflows/`):**
   - GitHub Actions runs `pipeline.py` on schedule/dispatch with `pip` and HuggingFace `~/.cache/huggingface` caching.
   - `seed_db_from_snapshot()` seeds SQLite from `data/dashboard_snapshot.json` on fresh CI runners so articles accumulate across runs, then `export_dashboard_snapshot()` exports all scored stories (excluding `full_text` to keep the snapshot lightweight for Vercel) + clusters + `data/sample_articles.csv` (`random_state=42`).

---

## 3. Repository Structure

```text
asean-news-radar/
├── collect.py                         # Phase 1: 32-feed RSS ingestion, 7-beat tagger, image extraction & signals
├── translate.py                       # Phase 2A: Gemini Flash + 429 circuit-breaker fallback translation (vi/ms/id/th)
├── embed.py                           # Phase 2B: 384-d SentenceTransformer embeddings & ChromaDB search
├── score.py                           # Phase 3: Scoring, 7-day clustering, 8-chunk AI polish, dedup, photos & BT check
├── article_reader.py                  # Phase 4A: On-demand full-article extraction & translation
├── pitch_generator.py                 # Phase 5A: Full-story + live web search email pitch composer
├── auth.py                            # Stateless HMAC 6-digit email OTP & signed unsubscribe/tracking tokens
├── morning_digest.py                  # Scheduled SGT email brief + tracked per-topic pitch buttons
├── weekly_analytics.py                # Saturday 8am SGT weekly open/click analytics email report
├── google_sheet_webhook.gs            # Google Apps Script Web App for persistent email event logging
├── usage_monitor.py                   # Gemini API quota & Vercel bandwidth/invocation alert monitor
├── app.py                             # Flask server, 4-second Vercel live-fetch, PWA & tracking REST APIs
├── pipeline.py                        # Master automation script, CI snapshot seeding & snapshot exporter
├── static/
│   ├── bt-hero-bg.jpg                 # Business Times editorial landing background
│   ├── icon-192.png                   # PWA home-screen icon (192x192)
│   └── icon-512.png                   # PWA splash/install icon (512x512)
├── templates/
│   ├── landing.html                   # BT-styled public landing screen (clickable Top 3 topics + CTA)
│   ├── login.html                     # SPH / correspondent 6-digit email OTP login screen
│   └── index.html                     # Responsive desktop & mobile PWA dashboard + red-ring Quick Tour
├── feeds.json                         # 32 configured RSS feeds across VN, MY, ID, PH, TH, SG
├── data/
│   ├── sample_articles.csv            # Reproducible 50-article sample (random_state=42)
│   └── dashboard_snapshot.json        # Lightweight precomputed snapshot for serverless deployment
├── .github/workflows/
│   ├── morning_digest.yml             # Scheduled / manual pipeline + SGT email brief
│   ├── radar_cron.yml                 # Scheduled / manual pipeline refresh
│   └── weekly_analytics.yml           # Saturday 8am SGT weekly email analytics workflow
├── DATA_DICTIONARY.md                 # Complete database schema documentation
├── PLAN.md                            # Architecture & pipeline logic documentation
├── vercel.json                        # Vercel serverless deployment configuration
├── requirements.txt                   # Full local Python dependencies
├── requirements-pipeline.txt          # GitHub Actions pipeline dependencies
├── requirements-vercel.txt            # Lightweight Vercel serverless dependencies
└── .env.example                       # Environment variable template
```

---

## 4. Quick Start & Commands

### 1. Setup
```bash
pip install -r requirements.txt
cp .env.example .env
# Add your GEMINI_API_KEY (and optional ALERT_WEBHOOK_URL) to .env
```

### 2. Run the Data & AI Pipeline
```bash
# Run individual stages:
python collect.py                      # Fetch RSS feeds across VN, MY, ID, PH, TH, SG
python translate.py --limit 100        # Translate non-English stories into English
python embed.py --cross-border         # Embed into ChromaDB & list cross-border pairs
python score.py --diagnostics          # Score stories, build clusters & run validation checks

# Or run the entire pipeline in one command:
python pipeline.py
```

### 3. Launch the Web Dashboard
```bash
python app.py
# Open http://127.0.0.1:5000 in your browser
```
