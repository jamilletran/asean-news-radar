"""
Master Pipeline: ASEAN Cross-Border News Radar
==============================================
Chains all four stages in a single command (for manual refresh or GitHub Actions cron):
  1. Phase 1 (`collect.py`): Fetch 23 RSS feeds across VN, MY, ID, PH, SG & deduplicate.
  2. Phase 2A (`translate.py`): Translate any newly collected non-English articles.
  3. Phase 2B (`embed.py`): Generate 384-d normalized vectors in ChromaDB.
  4. Phase 3 (`score.py`): Score cross-border & BT relevance + build multi-country clusters.
  5. Export (`data/sample_articles.csv` & `data/dashboard_snapshot.json`) for fast Vercel serving.
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from article_reader import ensure_full_text_columns
from collect import (
    DATA_DIR,
    DB_PATH,
    collect_all_feeds,
    export_reproducible_sample,
    init_db,
    load_feeds,
)
from embed import embed_translated_articles
from score import build_cross_border_clusters, init_cluster_table, run_diagnostics, score_articles
from translate import translate_untranslated_articles

SNAPSHOT_FILE = DATA_DIR / "dashboard_snapshot.json"


def export_dashboard_snapshot(db_path: Path = DB_PATH, out_file: Path = SNAPSHOT_FILE) -> Path:
    """Export top stories, clusters, and feed metadata to a JSON snapshot for serverless deployment."""
    conn = init_db(db_path)
    ensure_full_text_columns(conn)
    init_cluster_table(conn)
    conn.row_factory = sqlite3.Row

    articles_rows = conn.execute(
        """
        SELECT id, feed_id, source_name, country, language,
               title, summary, title_en, summary_en, full_text, full_text_en,
               link, pub_date, collected_at, keyword_topics,
               cross_border_score, bt_relevance_score,
               ROUND((COALESCE(cross_border_score, 0) * 0.55 + COALESCE(bt_relevance_score, 0) * 0.45), 2) AS combined_rank,
               affected_countries, ai_topic_category, why_it_matters, cluster_id
        FROM articles
        WHERE feed_id != 'sg-businesstimes-coverage'
          AND cross_border_score IS NOT NULL
        ORDER BY pub_date DESC, combined_rank DESC
        LIMIT 1500
        """
    ).fetchall()

    bt_rows = conn.execute(
        """
        SELECT id, source_name, title_en, link, pub_date
        FROM articles
        WHERE feed_id = 'sg-businesstimes-coverage'
        ORDER BY pub_date DESC
        LIMIT 30
        """
    ).fetchall()

    clusters_rows = conn.execute(
        """
        SELECT * FROM story_clusters
        ORDER BY combined_rank_score DESC
        """
    ).fetchall()

    # Ensure every single article belonging to any cluster is included in the snapshot
    clustered_ids = set()
    for c in clusters_rows:
        for mid in json.loads(c["article_ids"] or "[]"):
            clustered_ids.add(mid)

    existing_ids = {r["id"] for r in articles_rows}
    missing_cluster_ids = list(clustered_ids - existing_ids)
    extra_cluster_rows = []
    if missing_cluster_ids:
        placeholders = ",".join("?" for _ in missing_cluster_ids)
        extra_cluster_rows = conn.execute(
            f"""
            SELECT id, feed_id, source_name, country, language,
                   title, summary, title_en, summary_en, full_text, full_text_en,
                   link, pub_date, collected_at, keyword_topics,
                   cross_border_score, bt_relevance_score,
                   ROUND((COALESCE(cross_border_score, 0) * 0.55 + COALESCE(bt_relevance_score, 0) * 0.45), 2) AS combined_rank,
                   affected_countries, ai_topic_category, why_it_matters, cluster_id
            FROM articles
            WHERE id IN ({placeholders})
            """,
            missing_cluster_ids,
        ).fetchall()

    all_exported_articles = [dict(r) for r in articles_rows] + [dict(r) for r in extra_cluster_rows]

    stats_row = conn.execute(
        """
        SELECT
            COUNT(*) as total_articles,
            SUM(CASE WHEN country != 'SG' AND cross_border_score >= 6.5 THEN 1 ELSE 0 END) as high_priority_count,
            SUM(CASE WHEN country = 'VN' THEN 1 ELSE 0 END) as vn_count,
            SUM(CASE WHEN country = 'MY' THEN 1 ELSE 0 END) as my_count,
            SUM(CASE WHEN country = 'ID' THEN 1 ELSE 0 END) as id_count,
            SUM(CASE WHEN country = 'PH' THEN 1 ELSE 0 END) as ph_count,
            SUM(CASE WHEN country = 'TH' THEN 1 ELSE 0 END) as th_count,
            SUM(CASE WHEN country = 'SG' THEN 1 ELSE 0 END) as sg_count
        FROM articles
        """
    ).fetchone()

    conn.close()

    snapshot = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stats": dict(stats_row) if stats_row else {},
        "clusters": [dict(r) for r in clusters_rows],
        "articles": all_exported_articles,
        "bt_articles": [dict(r) for r in bt_rows],
        "feeds": load_feeds(),
    }
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, indent=2, ensure_ascii=False)
    print(f"[✓] Exported dashboard snapshot ({len(articles_rows)} stories, {len(clusters_rows)} clusters) to {out_file.name}")
    return out_file


def seed_db_from_snapshot(db_path: Path = DB_PATH, snapshot_file: Path = SNAPSHOT_FILE) -> int:
    """
    When running in a fresh CI environment (like GitHub Actions) where `articles.db`
    does not yet exist on disk, seed SQLite from `dashboard_snapshot.json` so
    historical articles accumulate across scheduled runs instead of resetting to 0.
    """
    if db_path.exists() or not snapshot_file.exists():
        return 0
    with open(snapshot_file, "r", encoding="utf-8") as f:
        snap = json.load(f)

    conn = init_db(db_path)
    ensure_full_text_columns(conn)
    init_cluster_table(conn)

    seeded = 0
    for a in snap.get("articles", []):
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO articles (
                id, feed_id, source_name, country, language,
                title, summary, title_en, summary_en, full_text, full_text_en,
                link, pub_date, collected_at, keyword_topics,
                cross_border_score, bt_relevance_score,
                affected_countries, ai_topic_category, why_it_matters, cluster_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                a.get("id"),
                a.get("feed_id") or "snapshot",
                a.get("source_name") or "",
                a.get("country") or "SG",
                a.get("language") or "en",
                a.get("title") or a.get("title_en") or "",
                a.get("summary") or "",
                a.get("title_en") or "",
                a.get("summary_en") or "",
                a.get("full_text"),
                a.get("full_text_en"),
                a.get("link") or "",
                a.get("pub_date") or "",
                a.get("collected_at") or datetime.now(timezone.utc).isoformat(),
                a.get("keyword_topics") or "[]",
                a.get("cross_border_score"),
                a.get("bt_relevance_score"),
                a.get("affected_countries"),
                a.get("ai_topic_category"),
                a.get("why_it_matters"),
                a.get("cluster_id"),
            ),
        )
        if cur.rowcount > 0:
            seeded += 1

    for bt in snap.get("bt_articles", []):
        conn.execute(
            """
            INSERT OR IGNORE INTO articles (
                id, feed_id, source_name, country, language,
                title, title_en, link, pub_date, collected_at
            ) VALUES (?, 'sg-businesstimes-coverage', ?, 'SG', 'en', ?, ?, ?, ?, ?)
            """,
            (
                bt.get("id"),
                bt.get("source_name") or "The Business Times (Prior Coverage Check)",
                bt.get("title_en") or "",
                bt.get("title_en") or "",
                bt.get("link") or "",
                bt.get("pub_date") or "",
                bt.get("pub_date") or datetime.now(timezone.utc).isoformat(),
            ),
        )

    conn.commit()
    conn.close()
    print(f"[*] Seeded {seeded} historical articles from {snapshot_file.name} into {db_path.name}.")
    return seeded


def run_full_pipeline(limit_per_feed: int = 20) -> dict:
    """Execute the full collect -> translate -> embed -> score -> snapshot pipeline."""
    seed_db_from_snapshot()
    collect_stats = collect_all_feeds(limit_per_feed=limit_per_feed)
    translated = translate_untranslated_articles(limit=300)
    embedded = embed_translated_articles()
    scored = score_articles(limit=700)
    clusters = build_cross_border_clusters()
    run_diagnostics()
    export_reproducible_sample(sample_size=50)
    export_dashboard_snapshot()
    return {
        "collect": collect_stats,
        "translated": translated,
        "embedded": embedded,
        "scored": scored,
        "clusters_count": len(clusters),
    }


if __name__ == "__main__":
    run_full_pipeline()
