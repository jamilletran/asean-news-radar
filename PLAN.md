# 🛰️ ASEAN Cross-Border News Radar

> An AI-powered regional intelligence platform for **The Business Times ASEAN Desk** that monitors local-language and English news portals across **Vietnam, Malaysia, Indonesia, the Philippines, and Thailand** (benchmarked against **Singapore / The Business Times**), translates stories into English, clusters related cross-border developments, checks prior BT coverage, and generates full-context editorial story pitches.

---

## 1. System Architecture

```mermaid
flowchart LR
    subgraph COLLECT["① Collect & Index"]
        RSS["31 RSS Feeds\n🇻🇳 🇲🇾 🇮🇩 🇵🇭 🇹🇭 + 🇸🇬\nBusiness + Politics/Policy"]
        MANUAL["Manage News Sources\n(Add / Enable / Pause)"]
        PARSE["Clean, Deduplicate &\n7-Category Pre-Tag"]
        TRANSLATE["Auto-Translate\n(Gemini 3.8 Flash + Fallback)"]
        EMBED["384-d Embeddings\n(all-MiniLM-L6-v2 + ChromaDB)"]
    end

    subgraph ANALYSE["② Score & Cluster"]
        SCORE["Cross-Border & BT\nRelevance Scoring"]
        CLUSTER["Multi-Country Clustering\n(Token Synonyms + 10-Cluster Groq Polish)"]
        BTCHECK["Tightened BT Coverage Check\n(Sim >= 0.50 + Subject Tokens)"]
    end

    subgraph SERVE["③ Auth, Landing & Newsroom Dashboard"]
        LAND["Public First Screen\n(BT-Styled Top 3 8+ Topics)"]
        AUTH["@sph.com.sg & Correspondent\n6-Digit Email OTP Login"]
        DASH["3-Tab Dashboard\n(Clusters, All Stories, Sources)"]
        PITCH["AI Pitch Composer\n(Groq / Gemini + Root Web Facts)"]
        USAGE["Usage & Bandwidth Monitor\n(Gemini / Groq / Vercel)"]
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
    DASH --> USAGE
```

---

## 2. Core Pipeline & Application Logic

### Layer 1: Multi-Market RSS Ingestion & Deduplication (`collect.py`, `feeds.json`)
- **Coverage Scope:** Monitors **31 RSS/Atom feeds** across five ASEAN focus markets — **Vietnam (`VN`: 7)**, **Indonesia (`ID`: 6)**, **Malaysia (`MY`: 5)**, **Philippines (`PH`: 5)**, **Thailand (`TH`: 5)** — plus **Singapore (`SG`: 3)** benchmark feeds including *The Business Times*.
- **Multilingual Topic Pre-Tagging:** Tags stories across **7 categories** (`Trade & Supply Chain`, `Banking & Finance`, `Investment & M&A`, `Corporate & Business`, `Energy & Commodities`, `Tech & Digital Economy`, `Regional & ASEAN Policy`) spanning English, Vietnamese, Malay, Indonesian, Thai, and Filipino keywords.
- **Deduplication & Traceability:** Normalizes HTML, generates deterministic 24-character SHA-256 `id` hashes, logs HTTP status codes in `feed_logs`, and stores canonical URLs and UTC timestamps in SQLite (`data/articles.db`).

### Layer 2: Multilingual Translation & Vector Indexing (`translate.py`, `embed.py`)
- **Translation (`translate.py`):** Uses **Gemini 3.8 Flash (`gemini-3.8-flash`)** at `temperature = 0.0` with XML `<articles_data>` separation and automatic Google Translate (`gtx`) fallback on `429`/`503` rate limits.
- **Embeddings (`embed.py`):** Encodes articles with `sentence-transformers` (`all-MiniLM-L6-v2`, 384-d unit-normalized vectors) into persistent **ChromaDB** (`asean_news_articles`, cosine space).

### Layer 3: Cross-Border Scoring, Clustering & BT Coverage Check (`score.py`)
- **Two-Tier Scoring:** Evaluates `cross_border_score` and `bt_relevance_score` (`0.0 – 10.0`) via Gemini 3.8 Flash with automatic fallback to the Hybrid Vector + Signal Scorer (capping domestic-only stories at `<= 2.0`).
- **Tightened Clustering:** Combines cosine similarity with `CLUSTER_TOKEN_SYNONYMS` and `extract_specific_subject_tokens()` so only genuinely related cross-border stories group together.
- **Root-Fact-First Cluster Overviews:** `polish_cluster_headers_with_gemini()` processes clusters in **10-cluster chunks** via Groq (`openai/gpt-oss-120b`) or Gemini Flash, producing multi-country umbrella headlines and **2–3 sentence `NEWS SUMMARY`-style overviews** (Sentence 1 = root news/fact, Sentences 2–3 = regional developments), with a factual `summary_en` fallback (never generic `"Parallel ... coverage"` boilerplate).
- **Tightened BT Archive Check:** Matches each cluster centroid against `SG` (*Business Times*) articles only when **cosine similarity `>= 0.50` AND specific subject tokens overlap** (or `>= 0.58`), preventing false positives on generic terms like *"ASEAN"* or *"firms"*.

### Layer 4: Public Landing Page, Email OTP Auth & 3-Tab Dashboard (`auth.py`, `app.py`, `templates/`)
- **Public First Screen (`templates/landing.html`):** Styled after *The Business Times* (`Libre Caslon Text` + `Poppins`, `#1a1a1a` dark overlay over `static/bt-hero-bg.jpg`, `#0086bd` accents, `#fa9b22` pill CTA). Shows the **Top 3 stories** from the Cross-Border tab's **Top Priority (`BT Relevance >= 8.0`)** view in exact `(latest_pub_date, combined_rank_score)` order while staying within `<= 150` words and `<= 4` controls.
- **Email OTP Authentication (`auth.py`, `templates/login.html`):**
  - Restricts access to **`@sph.com.sg`** corporate emails plus approved regional correspondents (`roamwithbee@gmail.com`, `ranosa.rachel@gmail.com`).
  - Uses stateless HMAC-SHA256 OTP challenges inside Flask's signed HttpOnly session cookie, constant-time `hmac.compare_digest` verification, a 45s resend cooldown, and a 5-attempt lockout.
  - Sends 6-digit verification codes via **Gmail SMTP** (`SMTP_HOST`/`SMTP_PORT`/`SMTP_USER`/`SMTP_PASS`) or **Resend API** (`RESEND_API_KEY`).
- **Authenticated 3-Tab Workspace (`templates/index.html`):**
  - **Cross-Border Story Topics:** Filter by market, beat, priority (`6+`, `8+`, `All`), or keyword; view synced `Cluster Overview`, `Business Times Coverage Check`, and connected stories.
  - **All Regional Stories:** Filter individual ranked stories and open on-demand translated key points (`article_reader.py`).
  - **Manage News Sources:** Add, enable, or pause RSS feeds (`/api/feeds`).

### Layer 5: AI Pitch Composer & Telemetry (`pitch_generator.py`, `usage_monitor.py`)
- **Full-Context Pitch Synthesis:** Combines full translated cluster articles, `fetch_root_news_fact_online()`, live web context, and live `site:businesstimes.com.sg` search using Groq (`openai/gpt-oss-120b`) or Gemini (`gemini-3.8-flash`), enforcing `publisher_country` anti-hallucination guardrails.
- **Structured 5-Section Pitch Output:** `NEWS SUMMARY`, `CROSS-BORDER SIGNIFICANCE`, `SUGGESTED ASEAN ANGLES & MULTIMEDIA IDEAS FOR THE BUSINESS TIMES`, `BUSINESS TIMES COVERAGE CHECK`, and `RELATED STORIES & LINKS`, rendered in a single editable **Formatted Pitch Preview (With Embedded Story Links)**.
- **Live Overview Sync:** `/api/pitch` extracts `news_summary` (`_extract_news_summary`) and persists it to `story_clusters.why_cluster_matters` and the active snapshot (`_persist_cluster_overview`) so **Cluster Overview** stays identical to the pitch's **NEWS SUMMARY**.
- **Recommended Recipients (`build_recommended_recipients()`):** Always suggests `Editors (btglobal@sph.com.sg)`, adds `Full Team (btg-news-usrgrp@sph.com.sg)` when all 5 ASEAN markets (`VN, MY, ID, PH, TH`) are affected, and loops in matching country correspondents (`MY`, `ID`, `TH`, `VN`, `PH`).
- **Usage & Limit Monitoring (`usage_monitor.py`):** Tracks Gemini, Groq, OpenAI, and Vercel egress bandwidth/invocations via `/api/usage` and `/api/usage/limits`.

### Layer 6: Automated Pipeline & Serverless Snapshot (`pipeline.py`, `.github/workflows/radar_cron.yml`)
- **Scheduled Cron:** GitHub Actions runs `pipeline.py` every 2 hours (`17 */2 * * *`) plus manual `workflow_dispatch`, exporting uncapped `data/dashboard_snapshot.json` (excluding heavy `full_text`/`full_text_en` fields) and `data/sample_articles.csv` for fast serverless reads on Vercel.

---

## 3. Repository Structure

```text
asean-news-radar/
├── collect.py                         # RSS ingestion, cleaning, 7-category tagging & deduplication
├── translate.py                       # Gemini 3.8 Flash + GTX fallback translation pipeline
├── embed.py                           # 384-d SentenceTransformer embeddings & ChromaDB search
├── score.py                           # Scoring, tightened clustering, 10-chunk Groq polish & BT check
├── article_reader.py                  # On-demand full-article extraction & English key-points reader
├── pitch_generator.py                 # Groq/Gemini pitch composer, root-fact search & recipient routing
├── auth.py                            # Stateless HMAC 6-digit email OTP auth (@sph.com.sg + correspondents)
├── usage_monitor.py                   # API token & Vercel egress bandwidth telemetry + alerts
├── app.py                             # Flask web server, auth guard, landing & REST APIs (local + Vercel)
├── pipeline.py                        # End-to-end cron runner & uncapped snapshot exporter
├── static/
│   └── bt-hero-bg.jpg                 # Faded Business Times editorial background image
├── templates/
│   ├── landing.html                   # BT-styled public first screen (Top 3 8+ topics + Sign-in CTA)
│   ├── login.html                     # SPH / correspondent 6-digit email OTP login screen
│   └── index.html                     # Authenticated 3-tab newsroom dashboard
├── feeds.json                         # 31 configured RSS feeds across VN, ID, MY, PH, TH, SG
├── data/
│   ├── sample_articles.csv            # Reproducible 50-article sample (random_state=42)
│   └── dashboard_snapshot.json        # Uncapped serverless snapshot for Vercel
├── .github/workflows/radar_cron.yml   # Scheduled GitHub Actions workflow (every 2 hours)
├── DATA_DICTIONARY.md                 # Complete database schema documentation
├── PLAN.md                            # Architecture & pipeline logic documentation
├── vercel.json                        # Vercel serverless deployment configuration
├── requirements.txt                   # Python dependencies
└── .env.example                       # Environment variable template (AI + SMTP/Resend + Auth)
```
