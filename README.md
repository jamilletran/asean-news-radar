# 🛰️ ASEAN Cross-Border News Radar

> An AI-powered regional intelligence platform that monitors local-language news portals across **Vietnam, Malaysia, Indonesia, and the Philippines**, flags stories with cross-border business and policy significance, translates them into English, clusters related developments across markets, checks prior coverage by **The Business Times (Singapore)**, and generates full-context editorial story pitches.

---

## 1. System Architecture

```mermaid
flowchart LR
    subgraph COLLECT["① Collect"]
        RSS["23 RSS Feeds\n🇻🇳 🇲🇾 🇮🇩 🇵🇭 + 🇸🇬 BT\nBusiness + Politics/Policy"]
        MANUAL["Feed Manager UI\n(Editors & Correspondents)"]
    end

    subgraph PROCESS["② Process"]
        PARSE["Clean, Deduplicate &\nKeyword Pre-Tag"]
        TRANSLATE["Auto-Translate\nto English\n(Gemini 3.8 Flash)"]
        EMBED["384-d Vector Embeddings\n(sentence-transformers + ChromaDB)"]
    end

    subgraph ANALYSE["③ Analyse"]
        SCORE["Cross-Border & BT\nRelevance Scoring"]
        CLUSTER["Multi-Country\nStory Clustering"]
        BTCHECK["BT Prior Coverage\nBenchmark Check"]
    end

    subgraph ACT["④ Newsroom Interface"]
        DASH["Web Dashboard\n(Clusters & Ranked Feed)"]
        READER["On-Demand Full-Story\nExtractor & Translator"]
        PITCH["AI Email Pitch Composer\n(Full Stories + Live Web Search)"]
    end

    RSS --> PARSE
    MANUAL --> PARSE
    PARSE --> TRANSLATE
    TRANSLATE --> EMBED
    EMBED --> SCORE
    SCORE --> CLUSTER
    CLUSTER --> BTCHECK
    BTCHECK --> DASH
    DASH --> READER
    DASH --> PITCH
```

---

## 2. Core Pipeline Specifications

### Layer 1: Multi-Market RSS Ingestion & Deduplication (`collect.py`, `feeds.json`)
- **Coverage Scope:** Monitors **23 RSS/Atom feeds** across four ASEAN focus markets (**Vietnam `VN`**, **Malaysia `MY`**, **Indonesia `ID`**, **Philippines `PH`**) plus a benchmark feed for **The Business Times (`SG`)**.
- **Editorial Breadth:** Combines **Business/Finance** feeds with **Politics, Policy & Regional Diplomacy** feeds (`Thế giới`, `Kinh tế vĩ mô`, `Politik`, `Nasional`, `Dasar`) so regional summit declarations, trade policies, and regulatory shifts are captured alongside corporate stories.
- **Deduplication & Traceability:** Normalizes HTML and whitespace, generates a deterministic 24-character SHA-256 `id` per article URL/title, logs HTTP status codes (`200`, `403`, `404`, `429`) in `feed_logs`, and preserves canonical source URLs and UTC timestamps in SQLite (`data/articles.db`).

| 🇻🇳 Vietnam (`vi`) | 🇲🇾 Malaysia (`ms` / `en`) | 🇮🇩 Indonesia (`id`) | 🇵🇭 Philippines (`en`) | 🇸🇬 Benchmark (`en`) |
|---|---|---|---|---|
| VnExpress Kinh Doanh | Malaysiakini (Politics, Policy & Business) | ANTARA News Ekonomi & Kebijakan | Philippine Daily Inquirer (Business, Policy & ASEAN) | The Business Times (`site:businesstimes.com.sg` Google News RSS) |
| VnExpress Thế Giới & Thời Sự | Astro Awani Bisnes & Dasar ASEAN | ANTARA News Politik & ASEAN | BusinessWorld Online | |
| Tuổi Trẻ Kinh Doanh & Thời Sự | Berita Harian Bisnes & Nasional | CNBC Indonesia Market & Kebijakan | Philippine News Agency (PNA) | |
| Thanh Niên Kinh Tế & Chính Trị | Utusan Malaysia Ekonomi & Nasional | Republika Ekonomi & Nasional | Rappler (Business & Governance) | |
| CafeF Kinh Tế Vĩ Mô & Thị Trường | The Edge Malaysia | Bisnis Indonesia (Ekonomi, Politik & Hilirisasi) | Philstar (Business & Policy) | |
| Dân Trí Kinh Doanh & Chính Sách | | Kontan Investasi & Kebijakan Nasional | | |

---

### Layer 2: Multilingual Translation & Vector Indexing (`translate.py`, `embed.py`)

#### A. Two-Tier Translation Engine (`translate.py`)
- **Primary Model:** **Gemini 3.8 Flash (`gemini-3.8-flash`)** accessed via HTTP `POST` (`x-goog-api-key` header, `temperature: 0.0`, `thinkingBudget: 0`, strict JSON output schema, and `<articles_data>` XML separation to prevent prompt injection).
- **Why a Single Frontier Model:** Gemini 3.8 Flash natively handles Vietnamese (`vi`), Bahasa Malaysia (`ms`), and Bahasa Indonesia (`id`) in a single pipeline while preserving proper nouns, ministries, corporate names, and financial figures.
- **Resilient Fallback:** Automatically falls back to Google Translate (`gtx`) if the primary API encounters rate limits (`429`) or temporary traffic spikes (`503`), ensuring 100% translation coverage.
- **Balanced Market Queue:** Uses `ROW_NUMBER() OVER (PARTITION BY country ...)` so every batch processes an equal share of `VN`, `MY`, `ID`, and `PH` stories.

#### B. Semantic Vector Store (`embed.py`)
- **Embedding Model:** `sentence-transformers` (`all-MiniLM-L6-v2`), producing **384-dimensional unit-normalized embeddings** (`normalize_embeddings=True`).
- **Vector Database:** Persistent **ChromaDB** collection (`asean_news_articles`, `hnsw:space = cosine`) stored in `data/chroma`.
- **Cross-Border Similarity Search:** Computes cosine similarity via matrix multiplication across markets to pair related stories from different countries even when headlines use different phrasing.

---

### Layer 3: Cross-Border Editorial Scoring & Clustering (`score.py`)

#### A. Multilingual Signal Dictionary
Articles are pre-tagged using Unicode word-boundary regex (`(?<!\w)...(?!\w)`) across six editorial categories:
```python
TOPIC_DICTIONARIES = {
    "Trade & Supply Chain": ["tariff", "export", "import", "FTA", "RCEP", "supply chain", "xuất khẩu", "ekspor"],
    "Banking & Finance": ["central bank", "interest rate", "local currencies", "bond", "lãi suất", "suku bunga", "kadar faedah"],
    "Investment & M&A": ["FDI", "foreign investment", "acquisition", "joint venture", "IPO", "MSCI", "FTSE Russell"],
    "Energy & Commodities": [
        "critical minerals", "minerals", "mineral", "nickel", "nikel", "lithium", "litium",
        "rare earth", "bauxite", "cobalt", "copper", "smelter", "downstream", "value chain",
        "palm oil", "LNG", "crude oil", "khoáng sản", "đất hiếm", "mineral kritis", "hilirisasi", "nadir bumi"
    ],
    "Tech & Digital Economy": ["data center", "semiconductor", "GPU", "Nvidia", "AI", "DEFA", "digital economy", "e-commerce"],
    "Regional & ASEAN Policy": ["ASEAN", "summit", "declaration", "bilateral", "MOU", "policy", "chính sách", "kebijakan", "dasar"],
}
```

#### B. Two-Tier Editorial Scoring Engine
Each article is evaluated on two `0.0 – 10.0` scales (`cross_border_score` and `bt_relevance_score`) plus `affected_countries`, `ai_topic_category`, and a one-sentence `why_it_matters`:
1. **Tier 1 — Gemini 3.8 Flash Structured Prompt:** Uses a six-part editorial prompt (Role, Task, Input with ChromaDB cross-border neighbors, Strict JSON Output Schema, Grounding/Abstention Rules, and Positive/Negative Examples) at `temperature = 0.0`.
2. **Tier 2 — Hybrid Vector + Signal Scorer (Automatic Fallback):** Combines ChromaDB cross-country cosine similarity, multi-country entity detection, and high-stakes financial/policy triggers. Applies an **Explicit Abstention Rule** that caps purely domestic stories at `<= 2.0` (`"Local / Domestic Only"` / `"unknown"`).

#### C. Multi-Country Story Clustering & BT Coverage Check
- Groups semantically aligned articles across two or more ASEAN markets (`cosine similarity >= 0.42`) into `story_clusters`.
- Computes each cluster's centroid vector and compares it against *The Business Times* (`SG`) embeddings to flag whether BT has already covered the angle or if it represents a fresh regional scoop.

---

### Layer 4: Newsroom Web Dashboard, Full-Story Reader & Pitch Composer (`app.py`, `article_reader.py`, `pitch_generator.py`)

```mermaid
sequenceDiagram
    participant ED as Editor / Correspondent
    participant WEB as Web Dashboard (Flask / Vercel)
    participant READ as article_reader.py
    participant PITCH as pitch_generator.py
    participant DB as SQLite + ChromaDB
    participant EXT as Source Portals & Live Web Search
    participant AI as Gemini 3.8 Flash

    ED->>WEB: Click headline / "Read Full Story"
    WEB->>READ: GET /api/article/<id>
    READ->>EXT: Fetch original webpage & extract clean paragraphs
    READ->>AI: Translate full article body to English
    READ->>DB: Cache full_text & full_text_en
    READ-->>WEB: Full English story + original text + related stories

    ED->>WEB: Click "Generate Cross-Border Pitch Email"
    WEB->>PITCH: POST /api/pitch (article_id or cluster_id)
    PITCH->>READ: Load full translated texts of lead + connected stories
    PITCH->>EXT: Run live internet search + live site:businesstimes.com.sg check
    PITCH->>AI: Synthesize full stories + web context + BT coverage gap
    AI-->>WEB: Structured pitch email (Subject, Recipients, Body, Sources)
```

1. **On-Demand Full-Story Reader (`article_reader.py`):**
   - Rather than scraping all 600+ full articles upfront, full-text extraction happens **on demand** when an editor clicks a shortlisted story or generates a pitch.
   - Extracts clean article paragraphs, translates the full text into English via Gemini 3.8 Flash, and caches `full_text` and `full_text_en` in SQLite.
2. **Full-Context + Live Web Search Email Pitch Composer (`pitch_generator.py`):**
   - Synthesizes **(a)** the full translated text of the lead story and connected cross-border articles, **(b)** live internet search results on the topic for wider regional and industry background, and **(c)** prior *Business Times* coverage into a ready-to-send pitch email addressed to the relevant regional bureaux (`Hanoi/HCMC`, `Kuala Lumpur`, `Jakarta`, `Manila`, `Singapore Desk`).
3. **Feed Manager & Automated Cron (`pipeline.py`, `.github/workflows/radar_cron.yml`):**
   - Editors can add new RSS feeds directly via the dashboard UI or trigger an immediate refresh.
   - GitHub Actions runs `pipeline.py` on a 4-hour schedule (`0 */4 * * *`) and updates `data/sample_articles.csv` (`random_state=42`) and `data/dashboard_snapshot.json`.

---

## 3. Repository Structure

```text
asean-news-radar/
├── collect.py                         # Phase 1: Multi-market RSS ingestion, cleaning & deduplication
├── translate.py                       # Phase 2A: Gemini 3.8 Flash + fallback translation pipeline
├── embed.py                           # Phase 2B: 384-d SentenceTransformer embeddings & ChromaDB search
├── score.py                           # Phase 3: Cross-border scoring, clustering & diagnostics
├── article_reader.py                  # Phase 4A: On-demand full-article extraction & translation
├── pitch_generator.py                 # Phase 5A: Full-story + live web search email pitch composer
├── app.py                             # Phase 4 & 5: Flask web server & REST API (local + Vercel)
├── pipeline.py                        # Master end-to-end automation script & snapshot exporter
├── templates/
│   └── index.html                     # Newsroom web dashboard UI
├── feeds.json                         # Configured RSS feeds across VN, MY, ID, PH, SG
├── data/
│   ├── sample_articles.csv            # Reproducible 50-article sample (random_state=42)
│   └── dashboard_snapshot.json        # Precomputed snapshot for serverless deployment
├── .github/workflows/radar_cron.yml   # Scheduled GitHub Actions workflow (every 4 hours)
├── DATA_DICTIONARY.md                 # Complete database schema documentation
├── vercel.json                        # Vercel serverless deployment configuration
├── requirements.txt                   # Python dependencies
└── .env.example                       # Environment variable template
```

---

## 4. Quick Start & Commands

### 1. Setup
```bash
pip install -r requirements.txt
cp .env.example .env
# Add your GEMINI_API_KEY to .env
```

### 2. Run the Data & AI Pipeline
```bash
# Run individual stages:
python collect.py                      # Fetch RSS feeds across VN, MY, ID, PH, SG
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
