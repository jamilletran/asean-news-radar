# Data Dictionary — ASEAN Cross-Border News Radar

> Documents all SQLite tables, columns, data types, and interpretation rules used by the ASEAN Cross-Border News Radar pipeline.

## Table 1: `articles` (SQLite: `data/articles.db`)

Stores deduplicated news items fetched from RSS/Atom feeds across Vietnam (`VN`), Malaysia (`MY`), Indonesia (`ID`), Philippines (`PH`), Thailand (`TH`), and Singapore / *The Business Times* (`SG`).

| Column | Type | Nullable | Description & Interpretation |
|---|---|---|---|
| `id` | `TEXT` (PK) | No | Deterministic 24-char SHA-256 hash generated from the normalized article `link` (or `title`). Prevents duplicate storage across runs. |
| `feed_id` | `TEXT` | No | Identifier linking back to `feeds.json` (e.g., `vn-nguoiquansat`, `th-bangkokpost-business`, `my-malaysiakini-ms`). |
| `source_name` | `TEXT` | No | Human-readable publisher/portal name (e.g., `VnExpress Kinh Doanh`, `Bangkok Post (Business & Policy)`). |
| `country` | `TEXT` | No | Two-letter ISO country code: `VN` (Vietnam), `MY` (Malaysia), `ID` (Indonesia), `PH` (Philippines), `TH` (Thailand), or `SG` (Singapore / regional benchmark). |
| `language` | `TEXT` | No | ISO 639-1 language code of original article: `vi` (Vietnamese), `ms` (Bahasa Malaysia), `id` (Bahasa Indonesia), `th` (Thai), or `en` (English). |
| `title` | `TEXT` | No | Original-language headline with HTML stripped and whitespace normalized. |
| `summary` | `TEXT` | Yes | Original-language RSS summary/snippet with HTML tags stripped. Empty string if feed only provides headlines. |
| `link` | `TEXT` (UNIQUE) | No | Canonical URL to the original published article for source verification. |
| `pub_date` | `TEXT` | Yes | Publication timestamp normalized to ISO 8601 UTC (`YYYY-MM-DDTHH:MM:SS+00:00`). |
| `collected_at` | `TEXT` | No | ISO 8601 UTC timestamp when the collector first ingested the article. |
| `keyword_topics` | `TEXT` (JSON) | Yes | JSON array of preliminary topic categories matched across `en`/`vi`/`ms`/`id`/`th`/`tl` (e.g., `["Corporate & Business", "Trade & Supply Chain"]`). |
| `title_en` | `TEXT` | Yes | English headline (populated immediately if `language == 'en'`, or filled by Phase 2 Gemini Flash / fallback translation). |
| `summary_en` | `TEXT` | Yes | English summary (populated immediately if `language == 'en'`, or filled by Phase 2 Gemini Flash / fallback translation). |
| `translated_at` | `TEXT` | Yes | ISO 8601 UTC timestamp when the article was translated. |
| `embedded` | `INTEGER` | Yes | `0` = not yet embedded in ChromaDB; `1` = vector embedding stored in ChromaDB (Phase 2). |
| `cross_border_score` | `REAL` | Yes | AI/hybrid editorial score (`0.0` to `10.0`) indicating cross-border ASEAN significance (Phase 3). |
| `bt_relevance_score` | `REAL` | Yes | AI/hybrid editorial score (`0.0` to `10.0`) indicating relevance to *The Business Times* readers (Phase 3). |
| `affected_countries` | `TEXT` (JSON) | Yes | JSON array of ASEAN-6 and global markets/cities detected in the story (e.g., `["VN", "SG", "JP"]`). |
| `ai_topic_category` | `TEXT` | Yes | Primary beat classification (`Trade & Supply Chain`, `Banking & Finance`, `Investment & M&A`, `Corporate & Business`, `Energy & Commodities`, `Tech & Digital Economy`, `Regional & ASEAN Policy`, or `Local / Domestic Only`). |
| `why_it_matters` | `TEXT` | Yes | One-sentence editorial explanation of the cross-border angle, or `"unknown"` when abstaining on purely domestic stories. |
| `cluster_id` | `TEXT` | Yes | Story cluster identifier linking semantically related articles across markets (Phase 3). |
| `full_text` | `TEXT` | Yes | Clean full-article body extracted on demand in the original language when a user clicks to read or pitch the story (Phase 4). |
| `full_text_en` | `TEXT` | Yes | Full English translation of the article body generated on demand and cached in SQLite (Phase 4). |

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

---

## Table 3: `story_clusters` (SQLite: `data/articles.db`)

Stores multi-country story clusters generated in Phase 3 (`score.py`) by combining ChromaDB vector cosine similarity across `VN`, `MY`, `ID`, `PH`, `TH`, and `SG` with *Business Times* (`SG`) prior coverage checks.

| Column | Type | Description |
|---|---|---|
| `cluster_id` | `TEXT` (PK) | Deterministic cluster identifier (e.g., `cluster-a1b2c3d4e5`). |
| `cluster_title` | `TEXT` | Synthesized umbrella headline prefixed with connected markets (e.g., `[ID • TH • VN] Global Gold Price Forecasts...`). |
| `topic_category` | `TEXT` | Primary business category of the cluster. |
| `countries_involved` | `TEXT` (JSON) | JSON array of countries with articles in this cluster (e.g., `["ID", "TH", "VN"]`). |
| `article_ids` | `TEXT` (JSON) | JSON array of `articles.id` members belonging to this cluster. |
| `article_count` | `INTEGER` | Number of cross-border articles grouped in the cluster. |
| `avg_cross_border_score` | `REAL` | Mean `cross_border_score` of member articles (`0.0` – `10.0`). |
| `avg_bt_relevance_score` | `REAL` | Mean `bt_relevance_score` of member articles (`0.0` – `10.0`). |
| `combined_rank_score` | `REAL` | Composite ranking score used to order clusters on the dashboard. |
| `max_pair_similarity` | `REAL` | Cosine similarity between the closest cross-country article pair in the cluster. |
| `why_cluster_matters` | `TEXT` | Editorial overview of why the cluster matters across borders. |
| `bt_prior_coverage` | `TEXT` | Closest matching *Business Times* (`SG`) article headline (or notice if uncovered). |
| `created_at` | `TEXT` | ISO 8601 UTC timestamp when the cluster was computed. |

---

## Table 4: `usage_events` (SQLite: `data/articles.db`, or `/tmp/asean_usage_metrics.json` on Vercel)

Tracks Gemini API consumption and Vercel HTTP egress/invocations for `usage_monitor.py` budget and limit alerts.

| Column | Type | Description |
|---|---|---|
| `id` | `INTEGER` (PK) | Auto-incrementing event ID. |
| `ts` | `TEXT` | ISO 8601 UTC timestamp of the API call or HTTP response. |
| `day` | `TEXT` | UTC date (`YYYY-MM-DD`) for daily request/token/invocation limits. |
| `month` | `TEXT` | UTC month (`YYYY-MM`) for monthly Vercel bandwidth limits. |
| `service` | `TEXT` | Service identifier: `"gemini"` or `"vercel"`. |
| `action` | `TEXT` | Operation or route (e.g., `translate`, `score`, `cluster_label`, `pitch`, `/api/radar`). |
| `status_code` | `INTEGER` | HTTP status code (`200`, `429`, etc.). |
| `tokens_in` | `INTEGER` | Gemini prompt tokens (`promptTokenCount`). |
| `tokens_out` | `INTEGER` | Gemini output tokens (`candidatesTokenCount`). |
| `total_tokens` | `INTEGER` | Total tokens (`totalTokenCount`). |
| `bytes_out` | `INTEGER` | HTTP response payload size in bytes (for Vercel egress tracking). |
| `note` | `TEXT` | Optional error/status summary (truncated to 240 chars). |
