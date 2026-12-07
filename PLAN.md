# 🛰️ ASEAN Cross-Border News Radar

> An AI-powered regional intelligence platform for **The Business Times ASEAN Desk** that monitors local-language and English news portals across **Vietnam, Malaysia, Indonesia, the Philippines, and Thailand** (benchmarked against **Singapore / The Business Times**), translates stories into English, clusters related cross-border developments, checks prior BT coverage, and generates full-context editorial story pitches.

---

## 1. System Architecture

```mermaid
flowchart LR
    subgraph COLLECT["① Collect & Index"]
        RSS["32 RSS Feeds\n🇻🇳 🇲🇾 🇮🇩 🇵🇭 🇹🇭 + 🇸🇬\nBusiness + Politics/Policy"]
        MANUAL["Manage News Sources\n(Market Filter + Add / Edit)"]
        PARSE["Clean, Deduplicate, Tag\n& Extract RSS Images"]
        TRANSLATE["Auto-Translate\n(Gemini Flash + Fallback)"]
        EMBED["384-d Embeddings\n(all-MiniLM-L6-v2 + ChromaDB)"]
    end

    subgraph ANALYSE["② Score & Cluster"]
        SCORE["Cross-Border & BT\nRelevance Scoring"]
        CLUSTER["7-Day Multi-Country Clustering\n(8-Cluster Chunks + Parallel & Contrast)"]
        BTCHECK["Tightened BT Coverage Check\n& Cluster Photo Resolution"]
    end

    subgraph SERVE["③ Landing, Dashboard & Tracking"]
        LAND["Public First Screen\n(Clickable Top 3 Topics + Deep Links)"]
        AUTH["@sph.com.sg OTP Auth\n(Optional Public Preview Mode)"]
        DASH["Responsive Desktop & Mobile PWA\n(2 Top Tabs + Inline Sources / 3 Mobile Tabs)"]
        PITCH["AI Pitch Composer\n(Groq / Gemini + Root Web Facts)"]
        TRACK["Email Brief Open/Click Tracking\n(Google Sheet + Saturday 8am Report)"]
    end

    RSS --> PARSE
    MANUAL --> PARSE
    PARSE --> TRANSLATE
    TRANSLATE --> EMBED
    EMBED --> SCORE
    SCORE --> CLUSTER
    CLUSTER --> BTCHECK
    BTCHECK --> LAND
    LAND --> AUTH
    AUTH --> DASH
    DASH --> PITCH
    DASH --> TRACK
```

---

## 2. Core Pipeline & Application Logic

### Layer 1: Multi-Market RSS Ingestion & Deduplication (`collect.py`, `feeds.json`)
- **Coverage Scope:** Monitors **32 RSS/Atom feeds** across five ASEAN focus markets (`VN`, `ID`, `MY`, `PH`, `TH`) plus **Singapore (`SG`)** benchmark feeds including *The Business Times*.
- **Multilingual Topic Pre-Tagging:** Tags stories across **7 categories** (`Trade & Supply Chain`, `Banking & Finance`, `Investment & M&A`, `Corporate & Business`, `Energy & Commodities`, `Tech & Digital Economy`, `Regional & ASEAN Policy`) spanning English, Vietnamese, Malay, Indonesian, Thai, and Filipino keywords.
- **Deduplication, Images & Traceability:** Normalizes HTML, generates deterministic 24-character SHA-256 `id` hashes, extracts RSS `image_url` (`media:content`, `media:thumbnail`, `enclosure`, `<img>`), logs HTTP status codes in `feed_logs`, and stores canonical URLs and UTC timestamps in SQLite (`data/articles.db`).

### Layer 2: Multilingual Translation & Vector Indexing (`translate.py`, `embed.py`)
- **Translation (`translate.py`):** Uses **Gemini Flash** at `temperature = 0.0` with XML `<articles_data>` separation and automatic Google Translate (`gtx`) fallback on `429`/`503` rate limits.
- **Embeddings (`embed.py`):** Encodes articles with `sentence-transformers` (`all-MiniLM-L6-v2`, 384-d unit-normalized vectors) into persistent **ChromaDB** (`asean_news_articles`, cosine space).

### Layer 3: Cross-Border Scoring, Clustering & BT Coverage Check (`score.py`)
- **Two-Tier Scoring & Top-Weighted Cluster `BT Fit`:** Evaluates article-level `cross_border_score` and `bt_relevance_score` (`0.0 – 10.0`) via Gemini Flash with fallback to the Hybrid Vector + Signal Scorer (capping domestic-only stories at `<= 2.0`). Cluster `avg_bt_relevance_score` uses a top-weighted blend (`0.55 × mean + 0.45 × max`) plus a multi-country synergy boost (`+0.4` for 2+ ASEAN markets, `+0.7` for 3+ markets, capped at `9.8`) and optional AI `cluster_bt_score` uplift.
- **7-Day UTC Window & Tightened Clustering:** Combines cosine similarity (`>= 0.55`) with `CLUSTER_TOKEN_SYNONYMS`, `extract_specific_subject_tokens()`, and a **7-day UTC time window** (`_within_cluster_time_window`) so stale or unrelated stories from different weeks never mix.
- **Recency Priority & Single-Country Demotion:** Prioritizes newest articles when anchoring clusters (`CONFLICT / RECENCY RULE`), and demotes clusters mentioning `<= 1` ASEAN country with no regional/international implications (`avg_cb <= 4.2`, `avg_bt <= 4.5`).
- **Chunked AI Cluster Polish & Grounded Fallback:** `polish_cluster_headers_with_gemini()` processes **all** clusters in **8-cluster chunks** (`45s` timeout, up to 3 retries) via Groq (`openai/gpt-oss-120b`) or Gemini Flash at `temperature = 0.0`, enforcing root-news-first structure, **Cross-Border Parallel & Contrast** framing (covering both policy/regulation and business/sector expansion), **No Repetition**, `_ensure_complete_overview()`, and number verification (`ov_nums.issubset(source_nums)`). The fallback (`build_synthesized_cluster_header()`) aligns headline and Sentence 1 to the same article and filters duplicate/paraphrased sentences via `_is_duplicate_point()` (5-char stem overlap + `all-MiniLM-L6-v2` cosine similarity `>= 0.50`).
- **Cluster Photos & Tightened BT Archive Check:** `_resolve_cluster_image()` scans all member articles for RSS `image_url` or HTML-unescaped `og:image`/`twitter:image`. BT prior coverage matches the cluster centroid against `SG` articles only when **cosine similarity `>= 0.50` AND specific subject tokens overlap** (or `>= 0.58`).

### Layer 4: Public Landing, Auth & Responsive PWA Dashboard (`auth.py`, `app.py`, `templates/`)
- **Public First Screen (`templates/landing.html`):** Styled after *The Business Times* with tagline *"Spot stories that matter in more than one market and draft a regional follow-up pitch"*. Displays the **Top 3** latest highest-ranking topics; clicking any topic expands its overview, `BT Check`, and an **Open Topic & Draft Pitch →** deep-link (`/dashboard?cluster=<cluster_id>`).
- **Email OTP Authentication (`auth.py`, `templates/login.html`):** Supports stateless HMAC-SHA256 6-digit email OTP for `@sph.com.sg` and approved correspondents, with `TEMPORARY_PUBLIC_ACCESS` enabled for open `/dashboard` access.
- **Desktop & Mobile PWA Dashboard (`templates/index.html`, `/manifest.json`, `/sw.js`):**
  - **Stats Bar:** Displays monitored article totals, **Cross-Border Clusters** count, per-market counts, usage/limits status, and an inline **Manage News Sources** toggle button (desktop).
  - **Desktop vs. Mobile Navigation:** Desktop uses a sticky 2-tab bar (**Cross-Border Story Topics**, **All Regional Stories**) with **Manage News Sources** inline in the stats header; mobile (`<= 768px`) installs as a standalone iPhone/Android PWA with a fixed 3-tab bottom bar.
  - **Cross-Border Story Topics:** Filter by market, beat, priority (`6+`, `8+`, `All`), or keyword; left-aligned cluster thumbnails on desktop (top banner on mobile, hidden cleanly on load error); deep-links directly to `#cluster-<cluster_id>`; includes the **Email Brief Subscribe** bar (`08:00`, `11:00`, `14:00`, `17:00 SGT`).
  - **All Regional Stories:** Filters strictly by publication country for `VN`, `MY`, `ID`, `PH`, and `TH` (and `affected_countries` for `SG` *Connected to Singapore*); opens on-demand translated key points (`article_reader.py`).
  - **Manage News Sources:** Market-filterable feed table with inline edit/add (`/api/feeds`).
  - **Guided Quick Tour:** Highlights each active section with a fixed red focus ring (`#ef4444`), starting with Market Stats (Step 1) and Manage News Sources (Step 2).

### Layer 5: AI Pitch Composer & Telemetry (`pitch_generator.py`, `usage_monitor.py`)
- **Full-Context Pitch Synthesis:** Combines full translated cluster articles, `fetch_root_news_fact_online()`, live web context, and live `site:businesstimes.com.sg` search using Groq (`openai/gpt-oss-120b`) or Gemini (`gemini-3.8-flash`), enforcing `publisher_country` anti-hallucination guardrails.
- **Structured 5-Section Pitch Output:** `NEWS SUMMARY`, `CROSS-BORDER SIGNIFICANCE`, `SUGGESTED ASEAN ANGLES & MULTIMEDIA IDEAS FOR THE BUSINESS TIMES`, `BUSINESS TIMES COVERAGE CHECK`, and `RELATED STORIES & LINKS`, rendered in a single editable **Formatted Pitch Preview (With Embedded Story Links)**.
- **Live Overview Sync:** `/api/pitch` extracts `news_summary` (`_extract_news_summary`) and persists it to `story_clusters.why_cluster_matters` and the active snapshot (`_persist_cluster_overview`) so **Cluster Overview** stays identical to the pitch's **NEWS SUMMARY**.
- **Recommended Recipients (`build_recommended_recipients()`):** Always suggests `Editors (btglobal@sph.com.sg)`, adds `Full Team (btg-news-usrgrp@sph.com.sg)` when all 5 ASEAN markets (`VN, MY, ID, PH, TH`) are affected, and loops in matching country correspondents (`MY`, `ID`, `TH`, `VN`, `PH`).
- **Usage & Limit Monitoring (`usage_monitor.py`):** Tracks Gemini, Groq, OpenAI, and Vercel egress bandwidth/invocations via `/api/usage` and `/api/usage/limits`.

### Layer 6: Automated Briefings, Email Tracking & Weekly Analytics (`pipeline.py`, `morning_digest.py`, `weekly_analytics.py`, `.github/workflows/`)
- **Scheduled Briefings (`morning_digest.yml`, `radar_cron.yml`):** Supports scheduled pipeline refreshes and SGT briefing slots (`08:00`, `11:00`, `14:00`, `17:00 SGT`), exporting `data/dashboard_snapshot.json` and `data/sample_articles.csv` before delivery.
- **24-Hour Brief Format & Deep Links:** Sends top `BT Relevance >= 6.0` clusters from the last 24 hours with a per-topic **`Open Topic & Draft Pitch →`** button (`/dashboard?cluster=<cluster_id>`), a main CTA, and a signed one-click **Unsubscribe** link per slot (`/api/morning-brief/unsubscribe`).
- **Open & Click Tracking (`app.py`, `google_sheet_webhook.gs`):** Embeds an HMAC-verified 1×1 open pixel (`/t/o`) and tracked click redirects (`/t/c`), persisting events to Google Sheets (`EMAIL_TRACKING_WEBHOOK_URL`) and exposing live stats at `/api/email-analytics`.
- **Saturday Weekly Analytics (`weekly_analytics.py`, `weekly_analytics.yml`):** Runs every Saturday at **08:00 AM SGT** (`0 0 * * 6` UTC) to email an engagement summary (total opens, unique readers, per-subscriber breakdown, slot totals, and top clicked buttons/links) to `jtran@sph.com.sg`.

---

## 3. Repository Structure

```text
asean-news-radar/
├── collect.py                         # RSS ingestion, cleaning, 7-category tagging, image extraction & dedup
├── translate.py                       # Gemini Flash + GTX fallback translation pipeline
├── embed.py                           # 384-d SentenceTransformer embeddings & ChromaDB search
├── score.py                           # Scoring, 7-day clustering, 8-chunk AI polish, dedup, photos & BT check
├── article_reader.py                  # On-demand full-article extraction & English key-points reader
├── pitch_generator.py                 # Groq/Gemini pitch composer, root-fact search & recipient routing
├── auth.py                            # Stateless HMAC 6-digit email OTP & signed unsubscribe/tracking tokens
├── morning_digest.py                  # Scheduled 24h SGT email brief + tracked topic pitch buttons
├── weekly_analytics.py                # Saturday 8am SGT weekly open/click analytics email report
├── google_sheet_webhook.gs            # Google Apps Script Web App for persistent email event logging
├── usage_monitor.py                   # API token & Vercel egress bandwidth telemetry + alerts
├── app.py                             # Flask server, auth, PWA manifest/SW, tracking & REST APIs
├── pipeline.py                        # End-to-end cron runner & uncapped snapshot exporter
├── static/
│   ├── bt-hero-bg.jpg                 # Faded Business Times editorial background image
│   ├── icon-192.png                   # PWA home-screen icon (192x192)
│   └── icon-512.png                   # PWA splash/install icon (512x512)
├── templates/
│   ├── landing.html                   # BT-styled public landing screen (clickable Top 3 topics + CTA)
│   ├── login.html                     # SPH / correspondent 6-digit email OTP login screen
│   └── index.html                     # Responsive desktop & mobile PWA dashboard + red-ring Quick Tour
├── feeds.json                         # 32 configured RSS feeds across VN, ID, MY, PH, TH, SG
├── data/
│   ├── sample_articles.csv            # Reproducible 50-article sample (random_state=42)
│   └── dashboard_snapshot.json        # Uncapped serverless snapshot for Vercel
├── .github/workflows/
│   ├── morning_digest.yml             # Scheduled / manual pipeline + SGT email brief
│   ├── radar_cron.yml                 # Scheduled / manual pipeline refresh
│   └── weekly_analytics.yml           # Saturday 8am SGT weekly email analytics workflow
├── DATA_DICTIONARY.md                 # Complete database schema documentation
├── PLAN.md                            # Architecture & pipeline logic documentation
├── vercel.json                        # Vercel serverless deployment configuration
├── requirements.txt                   # Python dependencies
└── .env.example                       # Environment variable template (AI + SMTP/Resend + Auth + Tracking)
```
