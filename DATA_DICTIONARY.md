# Data Dictionary — ASEAN Cross-Border News Radar

> Created following JournalismAI Week 5 best practices: documenting dataset columns, data types, and interpretation rules to prevent ambiguity and data corruption.

## Table 1: `articles` (SQLite: `data/articles.db`)

Stores deduplicated news items fetched from RSS/Atom feeds across Vietnam (`VN`), Malaysia (`MY`), Indonesia (`ID`), and The Business Times (`SG`).

| Column | Type | Nullable | Description & Interpretation |
|---|---|---|---|
| `id` | `TEXT` (PK) | No | Deterministic 24-char SHA-256 hash generated from the normalized article `link` (or `title`). Prevents duplicate storage across runs. |
| `feed_id` | `TEXT` | No | Identifier linking back to `feeds.json` (e.g., `vn-vnexpress-kinhdoanh`, `my-malaysiakini-ms`). |
| `source_name` | `TEXT` | No | Human-readable publisher/portal name (e.g., `VnExpress Kinh Doanh`, `ANTARA News Ekonomi`). |
| `country` | `TEXT` | No | Two-letter ISO country code: `VN` (Vietnam), `MY` (Malaysia), `ID` (Indonesia), or `SG` (Singapore / BT benchmark). |
| `language` | `TEXT` | No | ISO 639-1 language code of original article: `vi` (Vietnamese), `ms` (Bahasa Malaysia), `id` (Bahasa Indonesia), or `en` (English). |
| `title` | `TEXT` | No | Original-language headline with HTML stripped and whitespace normalized. |
| `summary` | `TEXT` | Yes | Original-language RSS summary/snippet with HTML tags stripped. Empty string if feed only provides headlines. |
| `link` | `TEXT` (UNIQUE) | No | Canonical URL to the original published article for source verification. |
| `pub_date` | `TEXT` | Yes | Publication timestamp normalized to ISO 8601 UTC (`YYYY-MM-DDTHH:MM:SS+00:00`). |
| `collected_at` | `TEXT` | No | ISO 8601 UTC timestamp when the collector first ingested the article. |
| `keyword_topics` | `TEXT` (JSON) | Yes | JSON array of preliminary topic categories matched via multilingual keyword dictionaries (e.g., `["Trade & Supply Chain", "Banking & Finance"]`). |
| `title_en` | `TEXT` | Yes | English headline (populated immediately if `language == 'en'`, or filled by Phase 2 Gemini Flash translation). |
| `summary_en` | `TEXT` | Yes | English summary (populated immediately if `language == 'en'`, or filled by Phase 2 Gemini Flash translation). |
| `translated_at` | `TEXT` | Yes | ISO 8601 UTC timestamp when Gemini Flash translated the article. |
| `embedded` | `INTEGER` | Yes | `0` = not yet embedded in ChromaDB; `1` = vector embedding stored in ChromaDB (Phase 2). |
| `cross_border_score` | `REAL` | Yes | AI editorial score (`0.0` to `10.0`) indicating cross-border ASEAN significance (Phase 3). |
| `bt_relevance_score` | `REAL` | Yes | AI editorial score (`0.0` to `10.0`) indicating relevance to *The Business Times* readers (Phase 3). |
| `affected_countries` | `TEXT` (JSON) | Yes | JSON array of countries connected to the story (e.g., `["VN", "SG", "MY"]`). |
| `ai_topic_category` | `TEXT` | Yes | Primary topic category assigned by the LLM during Phase 3 scoring. |
| `why_it_matters` | `TEXT` | Yes | One-sentence editorial explanation of the cross-border angle (Phase 3). |
| `cluster_id` | `TEXT` | Yes | Story cluster identifier linking semantically related articles across markets (Phase 3). |

---

## Table 2: `feed_logs` (SQLite: `data/articles.db`)

Tracks every RSS fetch attempt for diagnostics, rate-limit monitoring (`429`), and broken feed detection (`404`).

| Column | Type | Description |
|---|---|---|
| `id` | `INTEGER` (PK) | Auto-incrementing log ID. |
| `feed_id` | `TEXT` | Feed identifier from `feeds.json`. |
| `checked_at` | `TEXT` | ISO 8601 UTC timestamp of the fetch attempt. |
| `http_status` | `INTEGER` | HTTP status code returned (`200` = OK, `404` = Not Found, `429` = Rate Limited, `0` = Network error). |
| `entries_found` | `INTEGER` | Number of RSS entries parsed from the feed response. |
| `new_articles_saved` | `INTEGER` | Number of unseen articles inserted into `articles`. |
| `error_message` | `TEXT` | Error details if the fetch failed (`NULL` when successful). |
