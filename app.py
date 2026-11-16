"""
Phase 4 & 5: ASEAN Cross-Border News Radar — Web Application & API Server
=========================================================================
Serves the interactive Newsroom Dashboard for The Business Times ASEAN Desk
and provides API endpoints for:
  - `/api/radar`               : Ranked cross-border stories, multi-country clusters, and stats
  - `/api/article/<article_id>`: On-Demand Full-Story Extractor & English Translator
  - `/api/pitch`               : Full-Context + Broader Live Web Search Email Pitch Composer
  - `/api/feeds`               : View or submit new RSS feeds (`POST`)
  - `/api/refresh`             : Trigger a background radar refresh (`collect -> translate -> embed -> score`)
"""

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

from flask import Flask, jsonify, render_template, request

from article_reader import (
    ensure_full_text_columns,
    fetch_raw_article_text,
    get_or_fetch_full_article,
    translate_full_text_to_english,
)
from collect import DB_PATH, add_feed_to_config, init_db, load_feeds
from pipeline import SNAPSHOT_FILE, export_dashboard_snapshot, run_full_pipeline
from pitch_generator import (
    CORRESPONDENT_DIRECTORY,
    build_fallback_pitch,
    build_topic_search_query,
    generate_editorial_pitch,
    generate_pitch_with_gemini,
    search_live_bt_coverage,
    search_live_web_context,
)
from score import init_cluster_table
from translate import get_gemini_api_key

app = Flask(__name__)


def load_radar_data(
    country_filter: str = "",
    category_filter: str = "",
    min_score: float = 0.0,
    search_query: str = "",
) -> Dict[str, Any]:
    """Load stories, clusters, and stats from SQLite (or fallback to `dashboard_snapshot.json` on Vercel)."""
    if DB_PATH.exists():
        conn = init_db(DB_PATH)
        ensure_full_text_columns(conn)
        init_cluster_table(conn)
        conn.row_factory = sqlite3.Row

        where_clauses = ["country IN ('VN', 'MY', 'ID', 'PH')", "cross_border_score IS NOT NULL"]
        params: List[Any] = []

        if country_filter and country_filter != "ALL":
            where_clauses.append("(country = ? OR affected_countries LIKE ?)")
            params.extend([country_filter, f'%"{country_filter}"%'])
        if category_filter and category_filter != "ALL":
            where_clauses.append("ai_topic_category = ?")
            params.append(category_filter)
        if min_score > 0:
            where_clauses.append("cross_border_score >= ?")
            params.append(min_score)
        if search_query:
            where_clauses.append(
                "(lower(title_en) LIKE ? OR lower(COALESCE(summary_en, '')) LIKE ? OR lower(title) LIKE ?)"
            )
            q_like = f"%{search_query.lower()}%"
            params.extend([q_like, q_like, q_like])

        where_sql = " AND ".join(where_clauses)
        articles_rows = conn.execute(
            f"""
            SELECT id, feed_id, source_name, country, language,
                   title, summary, title_en, summary_en,
                   CASE WHEN full_text_en IS NOT NULL AND full_text_en != '' THEN 1 ELSE 0 END AS has_full_text,
                   link, pub_date, collected_at, keyword_topics,
                   cross_border_score, bt_relevance_score,
                   ROUND((COALESCE(cross_border_score, 0) * 0.55 + COALESCE(bt_relevance_score, 0) * 0.45), 2) AS combined_rank,
                   affected_countries, ai_topic_category, why_it_matters, cluster_id
            FROM articles
            WHERE {where_sql}
            ORDER BY combined_rank DESC, pub_date DESC
            LIMIT 150
            """,
            params,
        ).fetchall()

        clusters_rows = conn.execute(
            "SELECT * FROM story_clusters ORDER BY combined_rank_score DESC"
        ).fetchall()

        # Attach full member article objects to each cluster
        all_clustered_ids = set()
        for c in clusters_rows:
            for mid in json.loads(c["article_ids"] or "[]"):
                all_clustered_ids.add(mid)

        member_map = {}
        if all_clustered_ids:
            placeholders = ",".join("?" for _ in all_clustered_ids)
            m_rows = conn.execute(
                f"""
                SELECT id, country, language, source_name, title, title_en, summary_en, link,
                       cross_border_score, bt_relevance_score, ai_topic_category, why_it_matters
                FROM articles
                WHERE id IN ({placeholders})
                """,
                list(all_clustered_ids),
            ).fetchall()
            member_map = {r["id"]: dict(r) for r in m_rows}

        clusters = []
        for c in clusters_rows:
            cd = dict(c)
            mids = json.loads(cd.get("article_ids") or "[]")
            cd["members"] = [member_map[m] for m in mids if m in member_map]
            try:
                cd["countries_list"] = json.loads(cd.get("countries_involved") or "[]")
            except Exception:
                cd["countries_list"] = []
            clusters.append(cd)

        stats_row = conn.execute(
            """
            SELECT
                COUNT(*) as total_articles,
                SUM(CASE WHEN country != 'SG' AND cross_border_score >= 6.5 THEN 1 ELSE 0 END) as high_priority_count,
                SUM(CASE WHEN country = 'VN' THEN 1 ELSE 0 END) as vn_count,
                SUM(CASE WHEN country = 'MY' THEN 1 ELSE 0 END) as my_count,
                SUM(CASE WHEN country = 'ID' THEN 1 ELSE 0 END) as id_count,
                SUM(CASE WHEN country = 'PH' THEN 1 ELSE 0 END) as ph_count,
                SUM(CASE WHEN country = 'SG' THEN 1 ELSE 0 END) as sg_count
            FROM articles
            """
        ).fetchone()
        conn.close()

        articles = []
        for r in articles_rows:
            ad = dict(r)
            try:
                ad["affected_list"] = json.loads(ad.get("affected_countries") or "[]")
            except Exception:
                ad["affected_list"] = [ad["country"]]
            articles.append(ad)

        return {
            "stats": dict(stats_row) if stats_row else {},
            "clusters": clusters,
            "articles": articles,
            "feeds": load_feeds(),
        }

    # Serverless read-only fallback using `data/dashboard_snapshot.json`
    if SNAPSHOT_FILE.exists():
        with open(SNAPSHOT_FILE, "r", encoding="utf-8") as f:
            snap = json.load(f)
        articles = snap.get("articles", [])
        article_by_id = {a["id"]: a for a in articles}
        for a in articles:
            try:
                a["affected_list"] = json.loads(a.get("affected_countries") or "[]")
            except Exception:
                a["affected_list"] = [a.get("country", "")]

        clusters = snap.get("clusters", [])
        for c in clusters:
            mids = json.loads(c.get("article_ids") or "[]")
            c["members"] = [article_by_id[m] for m in mids if m in article_by_id]
            try:
                c["countries_list"] = json.loads(c.get("countries_involved") or "[]")
            except Exception:
                c["countries_list"] = []

        return {
            "stats": snap.get("stats", {}),
            "clusters": clusters,
            "articles": articles,
            "feeds": snap.get("feeds", load_feeds()),
        }

    return {"stats": {}, "clusters": [], "articles": [], "feeds": load_feeds()}


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/radar", methods=["GET"])
def api_radar():
    country = request.args.get("country", "ALL").upper()
    category = request.args.get("category", "ALL")
    min_score = float(request.args.get("min_score", 0.0) or 0.0)
    search_q = request.args.get("q", "").strip()
    data = load_radar_data(
        country_filter=country,
        category_filter=category,
        min_score=min_score,
        search_query=search_q,
    )
    return jsonify(data)


@app.route("/api/article/<article_id>", methods=["GET"])
def api_article_detail(article_id: str):
    """On-demand full-story extraction & translation when a user clicks an article."""
    if DB_PATH.exists():
        art = get_or_fetch_full_article(article_id, db_path=DB_PATH)
        if art:
            try:
                art["affected_list"] = json.loads(art.get("affected_countries") or "[]")
            except Exception:
                art["affected_list"] = [art["country"]]
            return jsonify({"ok": True, "article": art})

    # Fallback for serverless snapshot environment
    if SNAPSHOT_FILE.exists():
        with open(SNAPSHOT_FILE, "r", encoding="utf-8") as f:
            snap = json.load(f)
        for art in snap.get("articles", []):
            if art["id"] == article_id:
                if not art.get("full_text_en"):
                    full_orig = fetch_raw_article_text(
                        url=art["link"],
                        title_orig=art["title"],
                        title_en=art.get("title_en") or art["title"],
                        summary_orig=art.get("summary") or "",
                        country=art["country"],
                    )
                    full_en = translate_full_text_to_english(
                        full_text=full_orig,
                        language=art["language"],
                        title_en=art.get("title_en") or art["title"],
                    )
                    art["full_text"] = full_orig
                    art["full_text_en"] = full_en
                art["related_articles"] = [
                    other
                    for other in snap.get("articles", [])
                    if other["id"] != article_id
                    and (
                        (art.get("cluster_id") and other.get("cluster_id") == art.get("cluster_id"))
                        or (other.get("ai_topic_category") == art.get("ai_topic_category") and other["country"] != art["country"])
                    )
                ][:4]
                return jsonify({"ok": True, "article": art})

    return jsonify({"ok": False, "error": "Article not found"}), 404


@app.route("/api/pitch", methods=["POST"])
def api_generate_pitch():
    """
    Generate a cross-border email pitch combining:
      1. Full translated article text(s)
      2. Database related stories & BT prior coverage check
      3. Live broader internet search on the topic
    """
    payload = request.get_json(force=True, silent=True) or {}
    article_id = payload.get("article_id")
    cluster_id = payload.get("cluster_id")

    try:
        if DB_PATH.exists():
            pitch = generate_editorial_pitch(article_id=article_id, cluster_id=cluster_id, db_path=DB_PATH)
            return jsonify({"ok": True, "pitch": pitch})

        # Snapshot fallback for serverless hosting
        if SNAPSHOT_FILE.exists():
            with open(SNAPSHOT_FILE, "r", encoding="utf-8") as f:
                snap = json.load(f)
            articles_map = {a["id"]: a for a in snap.get("articles", [])}
            member_ids = []
            if cluster_id:
                for c in snap.get("clusters", []):
                    if c["cluster_id"] == cluster_id:
                        member_ids = json.loads(c.get("article_ids") or "[]")
                        break
            if article_id and article_id not in member_ids:
                member_ids.insert(0, article_id)
            full_arts = []
            for mid in member_ids[:3]:
                if mid in articles_map:
                    a = dict(articles_map[mid])
                    if not a.get("full_text_en"):
                        raw = fetch_raw_article_text(a["link"], a["title"], a.get("title_en") or a["title"], a.get("summary") or "", a["country"])
                        a["full_text_en"] = translate_full_text_to_english(raw, a["language"], a.get("title_en") or a["title"])
                    full_arts.append(a)
            if full_arts:
                lead = full_arts[0]
                rel = full_arts[1:]
                affected = json.loads(lead.get("affected_countries") or f'["{lead["country"]}"]')
                if "SG" not in affected:
                    affected.append("SG")
                recipients = [CORRESPONDENT_DIRECTORY.get(c, f"{c} Desk") for c in affected if c in CORRESPONDENT_DIRECTORY]
                sq = build_topic_search_query(lead.get("title_en") or lead["title"], lead.get("ai_topic_category") or "")
                web_res = search_live_web_context(sq, max_results=6)
                bt_res = search_live_bt_coverage(sq, max_results=4)
                api_key = get_gemini_api_key()
                pitch = None
                if api_key:
                    pitch = generate_pitch_with_gemini(lead, rel, web_res, bt_res, affected, recipients, api_key)
                if not pitch:
                    pitch = build_fallback_pitch(lead, rel, web_res, bt_res, affected, recipients)
                pitch["recipients"] = recipients
                pitch["affected_countries"] = affected
                pitch["search_query_used"] = sq
                pitch["live_web_sources"] = web_res
                pitch["bt_prior_sources"] = bt_res
                pitch["lead_article"] = {"id": lead["id"], "country": lead["country"], "source_name": lead["source_name"], "title_en": lead.get("title_en"), "link": lead["link"]}
                pitch["related_articles_used"] = [{"id": r["id"], "country": r["country"], "source_name": r["source_name"], "title_en": r.get("title_en"), "link": r["link"]} for r in rel]
                return jsonify({"ok": True, "pitch": pitch})

        return jsonify({"ok": False, "error": "Unable to locate article or cluster"}), 404
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/feeds", methods=["GET", "POST"])
def api_feeds():
    if request.method == "GET":
        return jsonify({"ok": True, "feeds": load_feeds()})

    payload = request.get_json(force=True, silent=True) or {}
    name = (payload.get("name") or "").strip()
    url = (payload.get("url") or "").strip()
    country = (payload.get("country") or "VN").strip().upper()
    language = (payload.get("language") or "en").strip().lower()
    category = (payload.get("category") or "Business & Policy").strip()

    if not name or not url:
        return jsonify({"ok": False, "error": "Both Feed Name and RSS URL are required."}), 400

    added = add_feed_to_config(name=name, url=url, country=country, language=language, category=category)
    return jsonify({"ok": True, "feed": added, "feeds": load_feeds()})


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    """Run incremental RSS collection, translation, embedding, and scoring."""
    try:
        summary = run_full_pipeline(limit_per_feed=15)
        return jsonify({"ok": True, "summary": summary})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


if __name__ == "__main__":
    if DB_PATH.exists() and not SNAPSHOT_FILE.exists():
        export_dashboard_snapshot()
    print("\n" + "=" * 72)
    print("  ASEAN Cross-Border News Radar — The Business Times Editorial Desk")
    print("  Open in your browser: http://127.0.0.1:5000")
    print("=" * 72 + "\n")
    app.run(host="127.0.0.1", port=5000, debug=False)
