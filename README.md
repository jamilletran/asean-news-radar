# 🛰️ ASEAN Cross-Border News Radar — Architecture & Implementation Plan

> An AI-powered news radar that flags local stories across ASEAN that could matter in more than one country (cross-border angles), built for **The Business Times** editorial team.

---

## 1. The Big Picture

```mermaid
flowchart LR
    subgraph COLLECT["① Collect"]
        RSS["RSS Feeds\n🇻🇳 🇲🇾 🇮🇩 🇵🇭 + 🇸🇬 BT\nBusiness + Politics/Policy"]
        MANUAL["Manual Feed\nSubmission\n(editors/correspondents)"]
    end

    subgraph PROCESS["② Process"]
        PARSE["Parse & Deduplicate"]
        TRANSLATE["Auto-Translate\nto English"]
        EMBED["Generate\nEmbeddings"]
    end

    subgraph ANALYSE["③ Analyse"]
        CROSS["Cross-Border\nDetection"]
        RANK["Relevance Ranking\n(BT priorities)"]
        CLUSTER["Story\nClustering"]
    end

    subgraph ACT["④ Act"]
        DASH["Web Dashboard\n(Vercel)"]
        EMAIL["Email Composer\n(AI-generated)"]
        ALERT["Alerts &\nNotifications"]
    end

    RSS --> PARSE
    MANUAL --> PARSE
    PARSE --> TRANSLATE
    TRANSLATE --> EMBED
    EMBED --> CROSS
    CROSS --> RANK
    RANK --> CLUSTER
    CLUSTER --> DASH
    CLUSTER --> EMAIL
    CLUSTER --> ALERT
```

---

## 2. System Architecture — Four Layers

### Layer 1: Data Collection (Python + `feedparser`)
**What it does:** Periodically monitors 23 RSS feeds across **Vietnam (`VN`), Malaysia (`MY`), Indonesia (`ID`), and the Philippines (`PH`)**—covering **both Business/Economy and Politics/Policy/Diplomacy** (`Thế giới`, `Kinh tế vĩ mô`, `Politik`, `Nasional`, `Dasar`) so regional summit declarations and regulatory shifts are captured alongside corporate news—plus a benchmark feed for **The Business Times (`SG`)**.

**Tools from your class:**
- `feedparser` — parses RSS/Atom feeds into structured Python data
- `deduplication` — deterministic SHA-256 hash IDs to avoid reprocessing seen articles
- Persistent storage (`data/articles.db` SQLite + `feed_logs` table) — stores article history and tracks HTTP status codes (`200`, `403`, `404`, `429`)

**RSS Feeds Configured (5–6 per market, covering Business + Politics/Policy):**

| 🇻🇳 Vietnam (`vi`) | 🇲🇾 Malaysia (`ms` / `en`) | 🇮🇩 Indonesia (`id`) | 🇵🇭 Philippines (`en`) |
|---|---|---|---|
| VnExpress Kinh Doanh (Business) | Malaysiakini (Politics, Policy & Business) | ANTARA News Ekonomi & Kebijakan | Philippine Daily Inquirer (Business, Policy & ASEAN) |
| VnExpress Thế Giới & Thời Sự (Politics/Diplomacy) | Astro Awani Bisnes & Dasar ASEAN | ANTARA News Politik & ASEAN | BusinessWorld Online (Economy & Policy) |
| Tuổi Trẻ Kinh Doanh & Thời Sự | Berita Harian Bisnes & Nasional | CNBC Indonesia Market, Ekonomi & Kebijakan | Philippine News Agency PNA (National Policy & ASEAN) |
| Thanh Niên Kinh Tế & Chính Trị | Utusan Malaysia Ekonomi & Nasional | Republika Ekonomi & Nasional | Rappler (Business, Governance & Foreign Policy) |
| CafeF Kinh Tế Vĩ Mô & Thị Trường | The Edge Malaysia (Business, Markets & Policy) | Bisnis Indonesia (Ekonomi, Politik & Hilirisasi) | Philstar (Business & National Policy) |
| Dân Trí Kinh Doanh & Chính Sách | | Kontan Investasi & Kebijakan Nasional | |

**🇸🇬 The Business Times (BT Coverage Check):**

BT does not publish a public RSS feed (it's paywalled under SPH Media). To check whether a topic has already been covered by BT, use a **Google News RSS proxy**:

```
https://news.google.com/rss/search?q=site:businesstimes.com.sg
```

This feed returns recent BT articles indexed by Google. When the app detects a cross-border story, it can search this feed for matching keywords to answer: *"Has BT already covered this?"* The result is shown in the story detail view and included in the AI-generated email pitch.

You can also create **topic-specific BT feeds** for priority beats:
```
https://news.google.com/rss/search?q=site:businesstimes.com.sg+palm+oil
https://news.google.com/rss/search?q=site:businesstimes.com.sg+ASEAN+banking
https://news.google.com/rss/search?q=site:businesstimes.com.sg+Vietnam+investment
```

> [!NOTE]
> Some feeds may be in local languages (Vietnamese, Bahasa Malaysia, Bahasa Indonesia). That's the point — Layer 2 translates them. English-language portals from each country can also be included as a quality baseline.

### Layer 2: Processing Pipeline (Translation + Embeddings)

```mermaid
flowchart TD
    A["Raw article\n(Vietnamese/Malay/Indonesian)"] --> B["Extract: title, summary,\nlink, date, source"]
    B --> C{"Language\ndetection"}
    C -->|Non-English| D["Auto-translate to English\n(Gemini API / OpenRouter)"]
    C -->|English| E["Keep as-is"]
    D --> F["Generate embedding\n(sentence-transformers)"]
    E --> F
    F --> G["Store in vector DB\n(ChromaDB)"]
    G --> H["Store metadata in\nSQLite/JSON"]
```

**Translation approach — One Model or Multiple?**

For Vietnamese, Bahasa Malaysia, and Bahasa Indonesia → English, **one model handles all three well.** You do not need separate models per language.

| Model | Vietnamese | Malay | Indonesian | Cost | Speed | Recommendation |
|---|---|---|---|---|---|---|
| **Gemini 3.8 Flash (`gemini-3.8-flash`)** | ✅ Excellent | ✅ Excellent | ✅ Excellent | **Free tier: 15 RPM** | Very fast (`thinkingBudget=0`) | **⭐ Primary model** |
| Gemini Pro | ✅ Exceptional | ✅ Exceptional | ✅ Exceptional | ~$0.075/1M tokens | Fast | Upgrade if needed |
| Qwen 3 (via OpenRouter) | ✅ Strong | ✅ Strong | ✅ Strong | Very cheap / free open-source | Fast | Best open-weight alternative |
| Google Translate API (`gtx` fallback) | ✅ Good | ✅ Good | ✅ Good | **Free** | Instant | **Automatic fallback during rate limits** |

> [!TIP]
> **Use Gemini Flash as your single translation model.** Google's models lead Southeast Asian language benchmarks because of heavy investment in regional training data. Gemini Flash handles all three languages natively, is fast, and the free tier (15 requests per minute) is more than enough for your MVP volume of ~150-300 articles/day. You call the same API endpoint for all three languages — just send the text and ask for English translation. No need to even detect the language; Gemini figures it out automatically.

**Why not multiple free models?** Managing three separate models (one per language) adds complexity with no quality gain. Gemini Flash already outperforms dedicated per-language models for these three languages. Keep it simple — one model, one API key, one code path.

**Fallback strategy:** If Gemini's free tier runs out or is temporarily unavailable, fall back to Google Translate API (free tier) for basic translation. The quality is slightly lower but perfectly usable for headline + summary translation.

**Implementation:**
- Your class taught API calls via `requests.post()` — same pattern here
- Translate title + summary only (not full article — keeps costs low)
- Store both original and translated text
- One prompt handles all languages: `"Translate the following news headline and summary into English. Preserve proper nouns, company names, and place names."`

**Embeddings approach (from your Week 8 class):**
- Use `sentence-transformers` with `all-MiniLM-L6-v2` (384 dimensions) or a multilingual model like `paraphrase-multilingual-MiniLM-L12-v2`
- Store embeddings in **ChromaDB** with metadata (source, country, date, topic)
- This enables semantic similarity search across languages

### Layer 3: Analysis Engine (Cross-Border Detection + Ranking)

This is the **brain** of your app. Three AI tasks happen here:

#### Task A: Cross-Border Detection
**Question:** "Could this local story matter in more than one ASEAN country?"

**Method — Hybrid approach (from your class):**
1. **Keyword matching** — multilingual topic dictionaries (`\w` Unicode word-boundary regex) for cross-border signals across English, Vietnamese, Bahasa Malaysia, and Bahasa Indonesia:
   ```python
   cross_border_signals = {
       "Trade & Supply Chain": ["tariff", "export", "import", "FTA", "RCEP", "supply chain", "xuất khẩu", "ekspor"],
       "Investment & M&A": ["FDI", "foreign investment", "acquisition", "joint venture", "IPO", "vốn FDI", "investasi asing"],
       "Banking & Finance": ["central bank", "interest rate", "local currencies", "bond", "lãi suất", "suku bunga", "kadar faedah"],
       "Energy & Critical Minerals": [
           "critical minerals", "minerals", "mineral", "nickel", "nikel", "lithium", "litium",
           "rare earth", "bauxite", "cobalt", "copper", "smelter", "downstream", "value chain",
           "palm oil", "LNG", "khoáng sản", "đất hiếm", "mineral kritis", "hilirisasi", "nadir bumi"
       ],
       "Regional & ASEAN Policy": ["ASEAN", "summit", "declaration", "bilateral", "MOU", "policy", "chính sách", "kebijakan", "dasar"],
       "Tech & Digital Economy": ["data center", "semiconductor", "GPU", "AI", "DEFA", "digital economy", "e-commerce"],
   }
   ```
2. **Semantic similarity** — use embeddings to find articles from *different countries* that discuss similar topics (cosine similarity > 0.75)
3. **LLM scoring** — send article to an AI model with a structured prompt:

   ```
   Role: You are a senior regional editor at The Business Times (Singapore).
   Task: Read this translated news item and determine if it has cross-border 
         relevance for Southeast Asian business readers.
   Input: {title, summary, source_country}
   Output (strict JSON):
   {
     "cross_border_score": 0-10,
     "affected_countries": ["VN", "MY", "ID", "SG", ...],
     "topic_category": "one of [Trade, Banking, Energy, ...]",
     "why_it_matters": "one sentence",
     "bt_relevance": 0-10
   }
   Rules: Use only the provided text. If unclear, score conservatively.
          A wrong guess is worse than "unknown".
   ```

> [!IMPORTANT]
> This prompt follows the **six-part structure** from your Week 5 class: Role, Task, Input, Output, Rules, and Examples. Temperature should be set to **0** for consistent, non-creative scoring.

#### Task B: BT Relevance Ranking
Score each story against The Business Times editorial priorities:
- **High-stakes business impact** (markets, trade, regulation)
- **Singapore connection** (ASEAN trade partners, Singapore-listed companies)
- **Reader interest** (consumer trends, tech disruption, geopolitics)
- **Exclusivity potential** (story not yet widely covered in English)

#### Task C: Story Clustering
Use **cosine similarity** on embeddings to group related articles across countries into "story clusters" — e.g., 3 articles from VN, MY, ID all discussing palm oil export restrictions become one cluster.

### Layer 4: Interface & Actions (Vercel + Next.js)

**Web Dashboard (hosted on Vercel):**

```mermaid
flowchart TD
    subgraph DASHBOARD["Web Dashboard"]
        FEED["📰 Live Feed\nRanked stories with\ncross-border scores"]
        DETAIL["📋 Story Detail\nOriginal + translation\nRelated articles across markets"]
        COMPOSE["✉️ Email Composer\nAI-generated pitch\nto editors in other markets"]
        ADMIN["⚙️ Admin Panel\nAdd/remove RSS feeds\nManage user accounts"]
    end
```

**Key user actions:**
1. **Browse** ranked cross-border stories
2. **Click into** a story → see original text, translation, related stories from other markets, **prior BT coverage** (auto-checked via Google News RSS for businesstimes.com.sg)
3. **One-click email** → AI generates a pitch email:
   - Story angle suggestion
   - Recent related developments
   - What BT has already covered on this topic
   - Which markets/correspondents to loop in
4. **Submit new RSS feed** → add to monitoring list via admin panel
5. **Flag/dismiss** stories → feedback loop for future ranking

---

## 3. Tech Stack Summary

| Component | Tool | Why (mapped to your class) |
|---|---|---|
| RSS collection | Python + `feedparser` | Weeks 5 & 7 — parsing feeds |
| Data storage | SQLite + ChromaDB | Week 8 — vector DB for embeddings |
| Translation | **Gemini Flash** (single model for all 3 languages) via `requests.post()` | Week 5 — API calls. Leads SEA language benchmarks |
| Embeddings | `sentence-transformers` | Week 8 — semantic similarity |
| Cross-border scoring | Gemini / OpenRouter API | Week 5 — structured prompts, JSON output |
| Email generation | Gemini API | Same API pattern |
| Backend / API | Python (Flask or FastAPI) | Serves data to frontend |
| Frontend | Next.js (React) | Vercel-friendly, from Week 6 |
| Hosting | **Vercel** (frontend) + GitHub Actions (backend cron) | Week 6 & 7 |
| Version control | **GitHub** | Week 7 |
| Code editor | **VS Code** | Week 8 |
| Coding assistant | **Antigravity / AI agent** | Week 6 — AI coding assistants |

---

## 4. Step-by-Step Build Order (MVP)

> [!TIP]
> Your class emphasised: *"Build a reliable data-collection system before adding sophisticated AI analysis"* and *"The first working version does not need to be complex."* Follow this order.

### Phase 1: Data Collection Script ⏱️ ~2 days
**Goal:** A Python script that collects and stores articles from RSS feeds.

```
📁 asean-news-radar/
├── collect.py          # RSS fetcher + deduplicator
├── feeds.json          # List of RSS feed URLs by country
├── data/
│   └── articles.db     # SQLite database of collected articles
├── .env                # API keys (NEVER commit this)
├── requirements.txt    # feedparser, requests, python-dotenv
└── README.md
```

**What to build:**
1. Create `feeds.json` with 3–5 RSS URLs per country
2. Write `collect.py` using `feedparser` to fetch and parse feeds
3. Store articles in SQLite: `id, title, summary, link, pub_date, source, country, language, seen_at`
4. Add deduplication (skip articles with same `link` or `title`)
5. Test: run it, verify you get 50-100 articles

### Phase 2: Translation + Embeddings ⏱️ ~2 days
**Goal:** Translate non-English articles and create searchable embeddings.

**What to build:**
1. Add `translate.py` — loop through untranslated articles, call Gemini API
2. Store translations: `title_en, summary_en` columns
3. Add `embed.py` — generate embeddings using `sentence-transformers`
4. Store embeddings in ChromaDB with article metadata
5. Test: query ChromaDB for "banking crisis" and verify relevant articles surface

### Phase 3: Cross-Border Scoring ⏱️ ~2 days
**Goal:** AI scores each article for cross-border relevance and BT fit.

**What to build:**
1. Add `score.py` — send translated articles to Gemini API with the structured prompt
2. Parse JSON response: `cross_border_score`, `affected_countries`, `bt_relevance`
3. Store scores in SQLite
4. Add similarity-based clustering: find article pairs across countries with cosine similarity > 0.75
5. Test: manually review top-10 scored articles — do they make editorial sense?

> [!WARNING]
> As your class noted: *"Attempting continuous scoring without correct scoring incurs costs without yielding necessary data."* Get the scoring right on a sample of ~50 articles before running it on everything. Use `random_state=42` for reproducible sampling.

### Phase 4: Web Dashboard (Vercel) ⏱️ ~3-4 days
**Goal:** A simple web interface showing ranked stories.

**What to build:**
1. Create a **Next.js** app (or simple HTML + JS if you prefer)
2. Build a Python **FastAPI** backend that serves ranked articles as JSON
3. Frontend pages:
   - **Feed view** — table of articles sorted by `cross_border_score × bt_relevance`
   - **Story detail** — original + translation + related articles from other markets
   - **Admin** — form to add/remove RSS feeds
4. Deploy frontend to **Vercel**, backend to Vercel Serverless Functions or a free tier service
5. Push everything to **GitHub**

### Phase 5: Email Composer + Automation ⏱️ ~2 days
**Goal:** One-click AI-generated editorial emails + scheduled collection.

**What to build:**
1. "Suggest Story" button → calls Gemini API with prompt:
   ```
   Based on this cross-border story cluster, draft a short email to 
   the BT correspondent in {country}. Include: story angle, recent 
   developments, what BT has covered, and why this matters now.
   ```
2. Email preview → user can edit before sending
3. Set up **GitHub Actions** workflow to run `collect.py` + `score.py` every 1–4 hours
4. Optional: email/Slack notification when a story scores above threshold

---

## 5. Workflow Diagram — How It All Fits Together

```mermaid
sequenceDiagram
    participant GH as GitHub Actions<br/>(every 1-4 hours)
    participant PY as Python Backend
    participant AI as Gemini API
    participant DB as SQLite + ChromaDB
    participant WEB as Vercel Dashboard
    participant ED as Editor/Correspondent

    GH->>PY: Trigger collect.py
    PY->>PY: Fetch RSS feeds (feedparser)
    PY->>DB: Store new articles
    PY->>AI: Translate non-English articles
    AI-->>PY: English translations
    PY->>PY: Generate embeddings
    PY->>DB: Store translations + embeddings
    PY->>AI: Score cross-border relevance
    AI-->>PY: JSON scores
    PY->>DB: Store scores + clusters
    
    ED->>WEB: Open dashboard
    WEB->>DB: Fetch ranked stories
    DB-->>WEB: Top stories + clusters
    WEB-->>ED: Display ranked feed
    
    ED->>WEB: Click "Suggest Story"
    WEB->>AI: Generate email draft
    AI-->>WEB: Email with angles + context
    WEB-->>ED: Preview & send email
    
    ED->>WEB: Submit new RSS feed
    WEB->>DB: Add to feeds.json
```

---

## 6. Cost Estimates (MVP)

| Item | Cost | Notes |
|---|---|---|
| RSS collection | **Free** | `feedparser` + Python |
| Gemini Flash API (translation + scoring) | **Free tier** (15 RPM) or ~\$5-20/month | Single model handles Vietnamese, Malay, Indonesian. Free tier sufficient for MVP |
| ChromaDB | **Free** | Runs locally or on server |
| Vercel hosting | **Free tier** | Hobby plan covers small projects |
| GitHub | **Free** | Public or private repos |
| `sentence-transformers` | **Free** | Open-source, runs locally |
| **Total MVP** | **\$0 – \$20/month** | |

> [!TIP]
> Your class noted: *"Collecting articles through RSS does not inherently require an AI API. Costs increase when you introduce paid services, AI model calls."* The expensive part is the Gemini API calls for translation and scoring. Control costs by: (1) only translating titles + summaries, not full articles; (2) scoring in batches every few hours, not in real-time; (3) using Gemini's free tier during development.

---

## 7. Immediate Next Steps — What to Do Right Now

1. **Set up your development environment:**
   - Install VS Code + Python
   - Create a GitHub account (if you don't have one)
   - Get a Gemini API key from [Google AI Studio](https://aistudio.google.com/)
   - Install Git CLI

2. **Create the project:**
   ```bash
   mkdir asean-news-radar
   cd asean-news-radar
   git init
   ```

3. **Start with Phase 1** — the RSS collector script. This is your foundation.

4. **Use this AI agent (Antigravity)** as your coding assistant to help write each script.

---

## 8. Key Lessons from Your Class That Apply Here

| Class Lesson | How It Applies |
|---|---|
| *"Start with reliable data extraction"* | Phase 1 first — get RSS working before AI |
| *"Use existing Python libraries"* | `feedparser`, `pandas`, `sentence-transformers`, `chromadb` |
| *"Require traceable evidence"* | Store source URLs, dates, original language text |
| *"Validate before automating at scale"* | Test scoring on 50 articles before running on all |
| *"Build narrative intelligence, not just aggregation"* | Story clustering + cross-border detection is the differentiator |
| *"Keep API keys in .env files"* | Never hardcode credentials |
| *"Temperature = 0 for consistent scoring"* | Reproducible cross-border scores |
| *"Six-part prompt structure"* | Role, Task, Input, Output, Rules, Examples |
| *"A wrong guess is worse than unknown"* | Conservative scoring — don't over-flag stories |

---

> **Ready to start building?** Tell me which phase you'd like to tackle first and I'll write the code with you. I recommend starting with **Phase 1: the RSS collection script** — it's the foundation everything else builds on.
