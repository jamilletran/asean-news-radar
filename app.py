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
import os
import re
import sqlite3
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

from flask import Flask, jsonify, redirect, render_template, request, session

from article_reader import (
    BROWSER_HEADERS,
    build_english_key_points,
    ensure_full_text_columns,
    extract_paragraphs_from_html,
    get_or_fetch_full_article,
)
from collect import (
    ASEAN_6_CODES,
    DATA_DIR,
    DB_PATH,
    LIGHTWEIGHT_SIGNALS,
    add_feed_to_config,
    clean_html_text,
    detect_mentioned_countries,
    fetch_single_feed,
    init_db,
    load_feeds,
    make_article_id,
    match_preliminary_topics,
    parse_pub_date,
    update_feed_in_config,
    validate_rss_url,
)
from pitch_generator import (
    CORRESPONDENT_DIRECTORY,
    build_concise_fallback_pitch,
    build_recommended_recipients,
    build_topic_search_query,
    fetch_root_news_fact_online,
    generate_editorial_pitch,
    generate_pitch_with_gemini,
    generate_pitch_with_openai,
    get_openai_api_key,
    search_live_bt_coverage,
    search_live_web_context,
    select_broadest_cluster_article,
)
from auth import (
    OTP_RESEND_COOLDOWN_SECONDS,
    create_otp_challenge,
    get_auth_secret,
    is_email_authorized,
    normalize_and_validate_email,
    send_email_message,
    send_otp_email,
    verify_otp_challenge,
    verify_unsubscribe_token,
)
from translate import get_gemini_api_key, translate_batch_gemini, translate_single_fallback
from usage_monitor import get_usage_report, record_usage_event, save_limits

SNAPSHOT_FILE = DATA_DIR / "dashboard_snapshot.json"
LIVE_TMP_SNAPSHOT = Path(tempfile.gettempdir()) / "asean_radar_live_snapshot.json"

BASE_DIR = Path(__file__).resolve().parent
app = Flask(__name__, template_folder=str(BASE_DIR / "templates"))
app.secret_key = get_auth_secret()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.getenv("VERCEL")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
)

AUTH_PUBLIC_PATHS = {
    "/login",
    "/api/auth/request-code",
    "/api/auth/verify-code",
    "/api/auth/logout",
    "/api/auth/status",
    "/api/morning-brief/unsubscribe",
    "/t/o",
    "/t/c",
    "/manifest.json",
    "/sw.js",
    "/favicon.ico",
}


def _get_authenticated_email() -> Optional[str]:
    if os.getenv("DISABLE_AUTH", "").strip() == "1":
        return "local-dev@sph.com.sg"
    email = (session.get("user_email") or "").strip().lower()
    if not is_email_authorized(email):
        return None
    return email


def _get_landing_top_clusters(limit: int = 3) -> List[dict]:
    """Return top N latest highest-ranking cross-border clusters (by latest date, then highest combined_rank_score)."""
    try:
        data = load_radar_data(country_filter="ALL", category_filter="ALL", min_score=0.0, search_query="")
        all_clusters = data.get("clusters") or []
        bt_filtered = [c for c in all_clusters if float(c.get("avg_bt_relevance_score") or 0.0) >= 6.0]
        pool = bt_filtered if len(bt_filtered) >= limit else all_clusters
        clusters = sorted(
            pool,
            key=lambda c: (
                (c.get("latest_pub_date") or "")[:10],
                float(c.get("combined_rank_score") or 0.0),
                c.get("latest_pub_date") or "",
            ),
            reverse=True,
        )
        out = []
        for c in clusters[:limit]:
            out.append({
                "cluster_id": c.get("cluster_id") or "",
                "title": c.get("cluster_title") or "Cross-Border ASEAN Story",
                "overview": (c.get("why_cluster_matters") or "").strip(),
                "bt_check": (c.get("bt_prior_coverage") or "").strip(),
                "markets": ", ".join(c.get("countries_list") or []),
                "sources": len(c.get("members") or []),
                "score": f"{float(c.get('avg_bt_relevance_score') or 8.0):.1f}",
            })
        return out
    except Exception:
        return []


# Temporary public access mode: set to False to restore @sph.com.sg email sign-in gate
TEMPORARY_PUBLIC_ACCESS = True


@app.before_request
def enforce_sph_login():
    """Show public landing screen on `/` until signed in, and require `@sph.com.sg` login for workspace & APIs."""
    if TEMPORARY_PUBLIC_ACCESS:
        return None
    path = request.path or "/"
    if path in AUTH_PUBLIC_PATHS or path.startswith("/static/"):
        return None
    if _get_authenticated_email():
        return None
    if path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Authentication required. Please sign in with your @sph.com.sg email."}), 401
    if path == "/":
        return render_template("landing.html", top_clusters=_get_landing_top_clusters(3), public_access=False)
    return render_template("login.html")


@app.after_request
def track_bandwidth_and_invocations(response):
    """Log HTTP egress bytes & route invocations for Vercel bandwidth/limit alerts."""
    try:
        path = request.path or "/"
        if not path.startswith("/api/usage") and path != "/favicon.ico":
            bytes_out = response.calculate_content_length()
            if bytes_out is None:
                bytes_out = len(response.get_data() or b"")
            record_usage_event(
                service="vercel",
                action=path,
                status_code=response.status_code,
                bytes_out=int(bytes_out or 0),
                db_path=DB_PATH,
            )
    except Exception:
        pass
    return response


_BASE_SNAPSHOT_CACHE: Dict[str, Any] = {"mtime": None, "data": None}
LIVE_TMP_DELTA = Path("/tmp/asean_radar_live_delta.json")


def _load_base_snapshot() -> Optional[dict]:
    if not SNAPSHOT_FILE.exists():
        return None
    try:
        mtime = SNAPSHOT_FILE.stat().st_mtime
        if _BASE_SNAPSHOT_CACHE["data"] is not None and _BASE_SNAPSHOT_CACHE["mtime"] == mtime:
            return _BASE_SNAPSHOT_CACHE["data"]
        with open(SNAPSHOT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        _BASE_SNAPSHOT_CACHE["mtime"] = mtime
        _BASE_SNAPSHOT_CACHE["data"] = data
        return data
    except Exception:
        return None


def get_active_snapshot() -> Optional[dict]:
    """
    Return the base `dashboard_snapshot.json` merged with any newer
    in-session live-fetched `/tmp/asean_radar_live_delta.json`.
    """
    base_snap = _load_base_snapshot()

    if LIVE_TMP_DELTA.exists():
        try:
            with open(LIVE_TMP_DELTA, "r", encoding="utf-8") as f:
                delta = json.load(f)
            base_ts = (base_snap or {}).get("generated_at", "")
            if delta.get("generated_at", "") >= base_ts:
                merged = dict(base_snap or {"stats": {}, "clusters": [], "articles": [], "bt_articles": [], "feeds": load_feeds()})
                d_arts = delta.get("articles") or []
                d_bt = delta.get("bt_articles") or []
                merged["articles"] = d_arts + (merged.get("articles") or [])
                merged["bt_articles"] = d_bt + (merged.get("bt_articles") or [])
                merged["generated_at"] = delta.get("generated_at", base_ts)
                stats = dict(merged.get("stats") or {})
                stats["total_articles"] = int(stats.get("total_articles") or 0) + len(d_arts) + len(d_bt)
                for a in d_arts:
                    c_key = f"{(a.get('country') or '').lower()}_count"
                    if c_key != "_count":
                        stats[c_key] = int(stats.get(c_key) or 0) + 1
                    if (a.get("cross_border_score") or 0) >= 6.5:
                        stats["high_priority_count"] = int(stats.get("high_priority_count") or 0) + 1
                stats["sg_count"] = int(stats.get("sg_count") or 0) + len(d_bt)
                merged["stats"] = stats
                return merged
        except Exception:
            pass

    return base_snap


SEARCH_SYNONYM_GROUPS = [
    {"trade", "export", "exports", "import", "imports", "tariff", "tariffs", "supply chain", "fta", "cepa", "customs"},
    {"artificial intelligence", "ai", "nvidia", "gpu", "semiconductor", "chip", "chips", "data center", "data centre"},
    {"mineral", "minerals", "critical minerals", "nickel", "nikel", "lithium", "rare earth", "bauxite", "mining", "hilirisasi"},
    {"bank", "banking", "finance", "interest rate", "opr", "bi rate", "credit", "bond", "bonds", "currency", "currencies", "ringgit", "rupiah"},
    {"energy", "oil", "crude", "fuel", "solar", "renewable", "lng", "coal", "power", "electricity", "ev"},
]


def expand_search_terms(search_query: str) -> List[str]:
    """Expand a user search query with domain synonyms for hybrid lexical/topic matching."""
    q_clean = (search_query or "").lower().strip()
    if not q_clean:
        return []
    terms = [q_clean]
    for group in SEARCH_SYNONYM_GROUPS:
        if q_clean in group or any(q_clean == g for g in group):
            for syn in group:
                if syn not in terms:
                    terms.append(syn)
    return terms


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
        conn.row_factory = sqlite3.Row

        where_clauses = ["feed_id != 'sg-businesstimes-coverage'", "cross_border_score IS NOT NULL"]
        params: List[Any] = []

        if country_filter and country_filter != "ALL":
            if country_filter == "SG":
                # "Connected to Singapore" matches SG publications or articles mentioning SG
                where_clauses.append("(country = ? OR affected_countries LIKE ?)")
                params.extend([country_filter, f'%"{country_filter}"%'])
            else:
                # Specific ASEAN market filter shows only stories from that country's publications
                where_clauses.append("country = ?")
                params.append(country_filter)
        if category_filter and category_filter != "ALL":
            where_clauses.append("ai_topic_category = ?")
            params.append(category_filter)
        if min_score > 0:
            where_clauses.append("cross_border_score >= ?")
            params.append(min_score)
        if search_query:
            expanded_terms = expand_search_terms(search_query)
            term_or_blocks = []
            for term in expanded_terms:
                # For short 2-letter token 'ai', match word boundary or category
                if term == "ai":
                    term_or_blocks.append(
                        "(lower(' ' || COALESCE(title_en, '') || ' ') LIKE '% ai %' "
                        "OR lower(COALESCE(ai_topic_category, '')) LIKE '%tech%')"
                    )
                else:
                    t_like = f"%{term}%"
                    term_or_blocks.append(
                        "(lower(COALESCE(title_en, '')) LIKE ? "
                        "OR lower(COALESCE(summary_en, '')) LIKE ? "
                        "OR lower(COALESCE(title, '')) LIKE ? "
                        "OR lower(COALESCE(ai_topic_category, '')) LIKE ? "
                        "OR lower(COALESCE(keyword_topics, '')) LIKE ? "
                        "OR lower(COALESCE(why_it_matters, '')) LIKE ? "
                        "OR lower(COALESCE(full_text_en, '')) LIKE ?)"
                    )
                    params.extend([t_like] * 7)
            if term_or_blocks:
                where_clauses.append("(" + " OR ".join(term_or_blocks) + ")")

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
            ORDER BY pub_date DESC, combined_rank DESC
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
                SELECT id, country, language, source_name, title, title_en, summary_en, link, pub_date,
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
            members = [member_map[m] for m in mids if m in member_map]
            # Sort member articles within the cluster newest-first
            members.sort(key=lambda m: (m.get("pub_date") or ""), reverse=True)
            cd["members"] = members
            cd["latest_pub_date"] = max((m.get("pub_date") or "" for m in members), default=cd.get("created_at") or "")
            try:
                cd["countries_list"] = json.loads(cd.get("countries_involved") or "[]")
            except Exception:
                cd["countries_list"] = []
            clusters.append(cd)

        # Sort clusters in reverse chronological order of latest news (newest first)
        clusters.sort(
            key=lambda x: (x.get("latest_pub_date") or "", float(x.get("combined_rank_score") or 0.0)),
            reverse=True,
        )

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
                SUM(CASE WHEN country = 'SG' THEN 1 ELSE 0 END) as sg_count,
                MAX(collected_at) as latest_collected_at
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

        stats_dict = dict(stats_row) if stats_row else {}
        generated_at = stats_dict.pop("latest_collected_at", None) or datetime.now(timezone.utc).isoformat()

        return {
            "generated_at": generated_at,
            "stats": stats_dict,
            "clusters": clusters,
            "articles": articles,
            "feeds": load_feeds(),
        }

    # Serverless read-only fallback using active snapshot (repo snapshot or /tmp live-fetched)
    snap = get_active_snapshot()
    if snap:
        all_articles = snap.get("articles", [])
        article_by_id = {a["id"]: a for a in all_articles}
        for a in all_articles:
            try:
                a["affected_list"] = json.loads(a.get("affected_countries") or "[]")
            except Exception:
                a["affected_list"] = [a.get("country", "")]

        # Apply the same filters on snapshot articles
        expanded_terms = expand_search_terms(search_query) if search_query else []
        articles = []
        for a in all_articles:
            if country_filter and country_filter != "ALL":
                if country_filter == "SG":
                    if a.get("country") != country_filter and country_filter not in (a.get("affected_list") or []):
                        continue
                elif a.get("country") != country_filter:
                    continue
            if category_filter and category_filter != "ALL":
                if a.get("ai_topic_category") != category_filter:
                    continue
            if min_score > 0 and float(a.get("cross_border_score") or 0.0) < min_score:
                continue
            if expanded_terms:
                blob = " ".join(
                    [
                        str(a.get("title_en") or ""),
                        str(a.get("summary_en") or ""),
                        str(a.get("title") or ""),
                        str(a.get("ai_topic_category") or ""),
                        str(a.get("keyword_topics") or ""),
                        str(a.get("why_it_matters") or ""),
                        str(a.get("full_text_en") or ""),
                    ]
                ).lower()
                if not any(t in blob for t in expanded_terms):
                    continue
            articles.append(a)

        # Sort articles in reverse chronological order (latest first)
        articles.sort(
            key=lambda a: (a.get("pub_date") or "", float(a.get("combined_rank") or 0.0)),
            reverse=True,
        )

        clusters = []
        for c in snap.get("clusters", []):
            mids = json.loads(c.get("article_ids") or "[]")
            members = [article_by_id[m] for m in mids if m in article_by_id]
            if len(members) < 2:
                continue
            members.sort(key=lambda m: (m.get("pub_date") or ""), reverse=True)
            c["members"] = members
            c["latest_pub_date"] = max((m.get("pub_date") or "" for m in members), default=c.get("created_at") or "")
            try:
                c["countries_list"] = json.loads(c.get("countries_involved") or "[]")
            except Exception:
                c["countries_list"] = []
            clusters.append(c)

        clusters.sort(
            key=lambda x: (x.get("latest_pub_date") or "", float(x.get("combined_rank_score") or 0.0)),
            reverse=True,
        )

        return {
            "generated_at": snap.get("generated_at") or datetime.now(timezone.utc).isoformat(),
            "stats": snap.get("stats", {}),
            "clusters": clusters,
            "articles": articles,
            "feeds": snap.get("feeds", load_feeds()),
        }

    return {"generated_at": datetime.now(timezone.utc).isoformat(), "stats": {}, "clusters": [], "articles": [], "feeds": load_feeds()}


@app.route("/login", methods=["GET"])
def login_page():
    if _get_authenticated_email():
        return redirect("/")
    return render_template("login.html")


@app.route("/api/auth/status", methods=["GET"])
def api_auth_status():
    email = _get_authenticated_email()
    return jsonify({"ok": True, "authenticated": bool(email), "email": email})


@app.route("/api/auth/request-code", methods=["POST"])
def api_auth_request_code():
    payload = request.get_json(force=True, silent=True) or {}
    email, err = normalize_and_validate_email(payload.get("email", ""))
    if err or not email:
        return jsonify({"ok": False, "error": err or "Invalid email."}), 400

    existing = session.get("otp_challenge")
    if isinstance(existing, dict) and existing.get("email") == email:
        elapsed = int(time.time()) - int(existing.get("sent_at") or 0)
        if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
            wait_s = OTP_RESEND_COOLDOWN_SECONDS - elapsed
            return jsonify({"ok": False, "error": f"Please wait {wait_s}s before requesting another code."}), 429

    code, challenge = create_otp_challenge(email)
    sent, send_err = send_otp_email(email, code)
    if not sent:
        return jsonify({"ok": False, "error": send_err or "Failed to send verification email."}), 503

    session["otp_challenge"] = challenge
    return jsonify({"ok": True, "email": email})


@app.route("/api/auth/verify-code", methods=["POST"])
def api_auth_verify_code():
    payload = request.get_json(force=True, silent=True) or {}
    typed_code = str(payload.get("code", ""))
    challenge = session.get("otp_challenge")
    ok, msg, updated = verify_otp_challenge(challenge, typed_code)
    if not ok:
        if updated is None:
            session.pop("otp_challenge", None)
        else:
            session["otp_challenge"] = updated
        return jsonify({"ok": False, "error": msg}), 401

    verified_email = (challenge or {}).get("email", "")
    session.pop("otp_challenge", None)
    session["user_email"] = verified_email
    session.permanent = True
    return jsonify({"ok": True, "email": verified_email})


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/morning-brief/subscribe", methods=["POST"])
def api_subscribe_morning_brief():
    """Submit an email request to subscribe to a scheduled SGT Email Brief."""
    payload = request.get_json(force=True, silent=True) or {}
    email, err = normalize_and_validate_email(payload.get("email", ""))
    if err or not email:
        return jsonify({"ok": False, "error": err or "Please enter an approved @sph.com.sg or correspondent email."}), 400

    allowed_times = {"08:00 SGT", "11:00 SGT", "14:00 SGT", "17:00 SGT"}
    send_time = str(payload.get("send_time", "08:00 SGT")).strip()
    if send_time not in allowed_times:
        send_time = "08:00 SGT"

    admin_email = os.getenv("DIGEST_ADMIN_EMAIL", "jtran@sph.com.sg").strip()
    requester_note = _get_authenticated_email() or email
    subject = f"Email Brief Subscription Request ({send_time}): {email}"
    text_body = (
        f"Hi Jamille,\n\n"
        f"{email} (signed in as {requester_note}) requested to subscribe to the ASEAN Cross-Border News Radar "
        f"Email Brief at {send_time}.\n\n"
        f"Reply/confirm to add {email} under '{send_time}' in SUBSCRIBERS_BY_TIME."
    )
    sent, send_err = send_email_message(admin_email, subject, text_body)
    if not sent:
        return jsonify({"ok": False, "error": send_err or "Could not submit subscription request."}), 503
    return jsonify({"ok": True, "email": email, "send_time": send_time, "message": f"Request sent for {email} ({send_time})!"})


@app.route("/api/morning-brief/unsubscribe", methods=["GET"])
def api_unsubscribe_morning_brief():
    """One-click signed unsubscribe for a specific SGT briefing time slot."""
    email = (request.args.get("email") or "").strip().lower()
    slot = (request.args.get("slot") or "").strip()
    sig = (request.args.get("sig") or "").strip()

    if not verify_unsubscribe_token(email, slot, sig):
        return (
            "<div style='font-family:Arial,sans-serif;max-width:480px;margin:60px auto;padding:24px;"
            "border:1px solid #e2e8f0;border-radius:8px;text-align:center;'>"
            "<h2 style='color:#b91c1c;'>Invalid or Expired Unsubscribe Link</h2>"
            "<p style='color:#475569;'>Please use the latest unsubscribe link from your briefing email.</p>"
            "</div>",
            400,
        )

    unsub_path = DATA_DIR / "unsubscribed_slots.json"
    try:
        unsub_data = json.loads(unsub_path.read_text(encoding="utf-8")) if unsub_path.exists() else {}
        slot_list = list(unsub_data.get(slot) or [])
        if email not in slot_list:
            slot_list.append(email)
        unsub_data[slot] = slot_list
        unsub_path.write_text(json.dumps(unsub_data, indent=2), encoding="utf-8")
    except Exception:
        pass

    admin_email = os.getenv("DIGEST_ADMIN_EMAIL", "jtran@sph.com.sg").strip()
    send_email_message(
        admin_email,
        f"Email Brief Unsubscribe ({slot}): {email}",
        f"Hi Jamille,\n\n{email} clicked Unsubscribe for the {slot} ASEAN News Radar brief.\nPlease remove {email} from '{slot}' in SUBSCRIBERS_BY_TIME.",
    )

    return (
        "<div style='font-family:Arial,sans-serif;max-width:480px;margin:60px auto;padding:28px;"
        "border:1px solid #e5eef5;border-top:4px solid #fa9b22;border-radius:8px;text-align:center;'>"
        "<h2 style='color:#1a1a1a;margin-bottom:8px;'>Unsubscribed</h2>"
        f"<p style='color:#334155;line-height:1.5;'><strong>{email}</strong> has been unsubscribed from the "
        f"<strong>{slot}</strong> ASEAN Cross-Border News Radar brief.</p>"
        "<p style='margin-top:18px;'><a href='/' style='color:#007bad;font-weight:600;text-decoration:none;'>"
        "Return to ASEAN Cross-Border News Radar &rarr;</a></p>"
        "</div>",
        200,
    )


_TRACKING_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00"
    b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)


def _email_events_db_path() -> Path:
    if os.getenv("VERCEL"):
        return Path("/tmp/asean_email_events.db")
    return Path(__file__).resolve().parent / "data" / "email_events.db"


def _record_email_event(
    event_type: str,
    email: str,
    slot: str,
    label: str = "",
    cluster_id: str = "",
    target_url: str = "",
) -> None:
    ts = datetime.now(timezone.utc).isoformat()
    db_path = _email_events_db_path()
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                event_type TEXT NOT NULL,
                email TEXT NOT NULL,
                slot TEXT NOT NULL,
                label TEXT,
                cluster_id TEXT,
                target_url TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO email_events (created_at, event_type, email, slot, label, cluster_id, target_url) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ts, event_type, email, slot, label, cluster_id, target_url),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass
    webhook_url = os.getenv("EMAIL_TRACKING_WEBHOOK_URL", "").strip()
    if webhook_url:
        try:
            requests.post(
                webhook_url,
                json={
                    "created_at": ts,
                    "event_type": event_type,
                    "email": email,
                    "slot": slot,
                    "label": label,
                    "cluster_id": cluster_id,
                    "target_url": target_url,
                },
                timeout=2,
            )
        except Exception:
            pass


@app.route("/t/o", methods=["GET"])
def track_email_open():
    email = (request.args.get("email") or "").strip().lower()
    slot = (request.args.get("slot") or "").strip()
    sig = (request.args.get("sig") or "").strip()
    if email and slot and verify_unsubscribe_token(email, slot, sig):
        _record_email_event("open", email, slot)
    resp = app.response_class(_TRACKING_GIF, mimetype="image/gif")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


@app.route("/t/c", methods=["GET"])
def track_email_click():
    target_url = (request.args.get("u") or "").strip()
    email = (request.args.get("email") or "").strip().lower()
    slot = (request.args.get("slot") or "").strip()
    sig = (request.args.get("sig") or "").strip()
    label = (request.args.get("label") or "").strip()
    cid = (request.args.get("cid") or "").strip()
    if not target_url.startswith(("http://", "https://")):
        target_url = "/dashboard"
    if email and slot and verify_unsubscribe_token(email, slot, sig):
        _record_email_event("click", email, slot, label=label, cluster_id=cid, target_url=target_url)
    return redirect(target_url, code=302)


@app.route("/api/email-analytics", methods=["GET"])
def api_email_analytics():
    days = max(1, min(90, int(request.args.get("days", 7) or 7)))
    webhook_url = os.getenv("EMAIL_TRACKING_WEBHOOK_URL", "").strip()
    if webhook_url:
        try:
            r = requests.get(webhook_url, params={"days": days}, timeout=10)
            r.raise_for_status()
            events = (r.json() or {}).get("events") or []
            from weekly_analytics import summarize_events
            summary = summarize_events(events)
            return jsonify({
                "ok": True,
                "source": "google_sheet",
                "by_subscriber": summary["subscribers"],
                "top_links": summary["top_links"],
                "recent": list(reversed(events[-50:])),
            })
        except Exception:
            pass

    db_path = _email_events_db_path()
    if not db_path.exists():
        return jsonify({"ok": True, "by_subscriber": [], "top_links": [], "recent": []})
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        by_sub = [
            dict(r)
            for r in conn.execute(
                """
                SELECT email,
                       SUM(CASE WHEN event_type='open' THEN 1 ELSE 0 END) AS opens,
                       SUM(CASE WHEN event_type='click' THEN 1 ELSE 0 END) AS clicks,
                       MAX(created_at) AS last_activity
                FROM email_events
                GROUP BY email
                ORDER BY clicks DESC, opens DESC
                """
            ).fetchall()
        ]
        top_links = [
            dict(r)
            for r in conn.execute(
                """
                SELECT label, target_url, cluster_id, COUNT(*) AS clicks
                FROM email_events
                WHERE event_type='click'
                GROUP BY label, target_url, cluster_id
                ORDER BY clicks DESC
                LIMIT 25
                """
            ).fetchall()
        ]
        recent = [
            dict(r)
            for r in conn.execute(
                "SELECT created_at, event_type, email, slot, label, cluster_id, target_url "
                "FROM email_events ORDER BY id DESC LIMIT 50"
            ).fetchall()
        ]
        return jsonify({"ok": True, "by_subscriber": by_sub, "top_links": top_links, "recent": recent})
    except Exception:
        return jsonify({"ok": True, "by_subscriber": [], "top_links": [], "recent": []})
    finally:
        conn.close()


@app.route("/manifest.json", methods=["GET"])
def pwa_manifest():
    return jsonify({
        "name": "ASEAN Cross-Border News Radar",
        "short_name": "ASEAN Radar",
        "start_url": "/dashboard",
        "display": "standalone",
        "background_color": "#0F2D52",
        "theme_color": "#0F2D52",
        "icons": [
            {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    })


@app.route("/sw.js", methods=["GET"])
def pwa_sw():
    js = (
        "self.addEventListener('install', e => self.skipWaiting());\n"
        "self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));\n"
        "self.addEventListener('fetch', () => {});\n"
    )
    return app.response_class(js, mimetype="application/javascript")


@app.route("/")
def index():
    if TEMPORARY_PUBLIC_ACCESS and not _get_authenticated_email():
        return render_template("landing.html", top_clusters=_get_landing_top_clusters(3), public_access=True)
    return render_template("index.html", user_email=_get_authenticated_email() or "")


@app.route("/dashboard")
def dashboard():
    return render_template("index.html", user_email=_get_authenticated_email() or "")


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
    snap = get_active_snapshot()
    if snap:
        for art in snap.get("articles", []):
            if art["id"] == article_id:
                if not art.get("full_text_en") or not art["full_text_en"].startswith("•"):
                    art["full_text_en"] = build_english_key_points(art)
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


def _extract_news_summary(email_body: str) -> str:
    """Extract the plain-text NEWS SUMMARY section from a generated pitch email."""
    if not email_body:
        return ""
    m = re.search(
        r"(?:^|\n)\s*(?:\*\*)?NEWS SUMMARY(?:\*\*)?\s*\n+([\s\S]*?)(?=\n\s*(?:\*\*)?(?:PROPOSED REGIONAL|WHY THIS MATTERS|CROSS-BORDER|SUGGESTED|SOURCES|KEY SOURCES|---\s*$)|\Z)",
        email_body,
        flags=re.IGNORECASE,
    )
    if not m:
        return ""
    raw = m.group(1).strip()
    # Strip markdown links [text](url) -> text and bold/italic markers
    clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", raw)
    clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean


def _persist_cluster_overview(cluster_id: Optional[str], overview: str) -> None:
    """Persist the pitch's NEWS SUMMARY as the cluster's `why_cluster_matters` in DB and active snapshot."""
    if not cluster_id or not overview:
        return
    if DB_PATH.exists():
        try:
            conn = sqlite3.connect(DB_PATH)
            conn.execute(
                "UPDATE story_clusters SET why_cluster_matters = ? WHERE cluster_id = ?",
                (overview, cluster_id),
            )
            conn.commit()
            conn.close()
        except Exception:
            pass
    for snap_path in (SNAPSHOT_FILE, LIVE_TMP_SNAPSHOT):
        if snap_path.exists():
            try:
                with open(snap_path, "r", encoding="utf-8") as f:
                    snap = json.load(f)
                changed = False
                for c in snap.get("clusters", []):
                    if c.get("cluster_id") == cluster_id:
                        c["why_cluster_matters"] = overview
                        changed = True
                if changed:
                    with open(snap_path, "w", encoding="utf-8") as f:
                        json.dump(snap, f, ensure_ascii=False)
            except Exception:
                pass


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
            pitch["news_summary"] = _extract_news_summary(pitch.get("email_body", ""))
            _persist_cluster_overview(cluster_id, pitch["news_summary"])
            return jsonify({"ok": True, "pitch": pitch})

        # Snapshot fallback for serverless hosting
        snap = get_active_snapshot()
        if snap:
            articles_map = {a["id"]: a for a in snap.get("articles", [])}
            member_ids = []
            if cluster_id:
                for c in snap.get("clusters", []):
                    if c["cluster_id"] == cluster_id:
                        member_ids = json.loads(c.get("article_ids") or "[]")
                        break
            if article_id and article_id not in member_ids:
                member_ids.insert(0, article_id)
            def _enrich_serverless_article(a: dict) -> dict:
                if not a.get("full_text") and a.get("link") and "news.google.com" not in a["link"]:
                    try:
                        import requests as _req
                        r = _req.get(a["link"], headers=BROWSER_HEADERS, timeout=3.0)
                        if r.status_code == 200 and r.text:
                            paras = extract_paragraphs_from_html(r.text)
                            if paras:
                                a["full_text"] = "\n\n".join(paras[:10])
                    except Exception:
                        pass
                if not a.get("full_text_en") or not a["full_text_en"].startswith("•"):
                    a["full_text_en"] = build_english_key_points(a)
                return a

            raw_arts = [dict(articles_map[mid]) for mid in member_ids[:6] if mid in articles_map]
            full_arts = []
            if raw_arts:
                with ThreadPoolExecutor(max_workers=6) as _pool:
                    full_arts = list(_pool.map(_enrich_serverless_article, raw_arts))
            if full_arts:
                lead = full_arts[0]
                rel = full_arts[1:]
                affected = json.loads(lead.get("affected_countries") or f'["{lead["country"]}"]')
                if "SG" not in affected:
                    affected.append("SG")
                recipients = build_recommended_recipients(affected)
                broad_lead = select_broadest_cluster_article(full_arts)
                sq = build_topic_search_query(broad_lead.get("title_en") or broad_lead["title"], broad_lead.get("ai_topic_category") or "")
                web_res = search_live_web_context(sq, max_results=5)
                bt_res = search_live_bt_coverage(sq, max_results=3)
                root_facts = fetch_root_news_fact_online(sq, max_items=6)
                openai_key = get_openai_api_key()
                api_key = os.getenv("GEMINI_PITCH_API_KEY", "").strip() or get_gemini_api_key()
                pitch = None
                if openai_key:
                    pitch = generate_pitch_with_openai(full_arts, web_res, bt_res, affected, openai_key, root_online_facts=root_facts)
                if not pitch and api_key:
                    pitch = generate_pitch_with_gemini(full_arts, web_res, bt_res, affected, api_key, root_online_facts=root_facts)
                if not pitch:
                    pitch = build_concise_fallback_pitch(full_arts, web_res, bt_res, affected, root_online_facts=root_facts)
                pitch["recipients"] = recipients
                pitch["affected_countries"] = affected
                pitch["search_query_used"] = sq
                pitch["live_web_sources"] = web_res
                pitch["bt_prior_sources"] = bt_res
                pitch["lead_article"] = {"id": lead["id"], "country": lead["country"], "source_name": lead["source_name"], "title_en": lead.get("title_en"), "link": lead["link"]}
                pitch["related_articles_used"] = [{"id": r["id"], "country": r["country"], "source_name": r["source_name"], "title_en": r.get("title_en"), "link": r["link"]} for r in rel]
                pitch["news_summary"] = _extract_news_summary(pitch.get("email_body", ""))
                _persist_cluster_overview(cluster_id, pitch["news_summary"])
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
        return jsonify({"ok": False, "error": "Both Outlet Name and RSS Feed Link are required."}), 400

    is_valid, msg, count = validate_rss_url(url)
    if not is_valid:
        return jsonify({"ok": False, "error": f"RSS Validation Failed: {msg}"}), 400

    try:
        added = add_feed_to_config(name=name, url=url, country=country, language=language, category=category)
        feeds_list = load_feeds()
    except OSError:
        # On read-only serverless hosting (Vercel), return validated feed object for email submission
        added = {
            "id": f"{country.lower()}-suggested",
            "name": name,
            "url": url,
            "country": country,
            "language": language,
            "category": category,
            "enabled": True,
        }
        feeds_list = load_feeds() + [added]
    return jsonify({"ok": True, "feed": added, "validation_msg": msg, "feeds": feeds_list})


@app.route("/api/feeds/<feed_id>", methods=["PUT"])
def api_update_feed(feed_id: str):
    """Edit an existing RSS feed after validating the RSS URL."""
    payload = request.get_json(force=True, silent=True) or {}
    name = (payload.get("name") or "").strip()
    url = (payload.get("url") or "").strip()
    country = (payload.get("country") or "VN").strip().upper()
    language = (payload.get("language") or "en").strip().lower()
    category = (payload.get("category") or "Business & Policy").strip()

    if not name or not url:
        return jsonify({"ok": False, "error": "Outlet Name and RSS Feed Link cannot be empty."}), 400

    is_valid, msg, _ = validate_rss_url(url)
    if not is_valid:
        return jsonify({"ok": False, "error": f"RSS Validation Failed: {msg}"}), 400

    try:
        updated = update_feed_in_config(
            feed_id=feed_id,
            name=name,
            url=url,
            country=country,
            language=language,
            category=category,
        )
        feeds_list = load_feeds()
    except OSError:
        updated = {
            "id": feed_id,
            "name": name,
            "url": url,
            "country": country,
            "language": language,
            "category": category,
            "enabled": True,
        }
        feeds_list = [updated if f.get("id") == feed_id else f for f in load_feeds()]

    if not updated:
        return jsonify({"ok": False, "error": f"Feed ID '{feed_id}' not found."}), 404

    return jsonify({"ok": True, "feed": updated, "validation_msg": msg, "feeds": feeds_list})


def score_article_lightweight(art: dict) -> dict:
    """Fast pure-Python cross-border & BT relevance scorer for 4-second Vercel live-fetch."""
    text = f"{art.get('title_en', '')} {art.get('summary_en', '')}".lower()
    try:
        kw_topics = json.loads(art.get("keyword_topics") or "[]")
    except Exception:
        kw_topics = []

    affected = detect_mentioned_countries(text, origin_country=art["country"])

    boost = sum(val for sig, val in LIGHTWEIGHT_SIGNALS.items() if sig in text)
    asean_affected = [c for c in affected if c in ASEAN_6_CODES]
    cb_score = min(9.8, round(1.8 + (1.4 if kw_topics else 0.0) + max(0, len(affected) - 1) * 2.4 + (0.6 if len(asean_affected) >= 2 else 0.0) + boost * 0.65, 1))
    bt_score = min(9.8, round(2.0 + (1.5 if kw_topics else 0.0) + (1.5 if "SG" in affected else 0.0) + max(0, len(affected) - 1) * 2.0 + (0.5 if len(asean_affected) >= 2 else 0.0) + boost * 0.65, 1))
    if len(affected) >= 2:
        cb_score = max(cb_score, 7.4 if len(affected) >= 3 else (6.8 if len(asean_affected) >= 2 else 6.4))
        bt_score = max(bt_score, 7.2 if len(affected) >= 3 else (6.6 if ("SG" in affected or len(asean_affected) >= 2) else 6.2))

    if not kw_topics and boost == 0.0 and len(affected) == 1:
        cb_score = min(cb_score, 2.0)
        bt_score = min(bt_score, 2.2)
        cat = "Local / Domestic Only"
        why = "unknown"
    else:
        cat = kw_topics[0] if kw_topics else "Regional & ASEAN Policy"
        why = f"{cat} development in {art['country']} with cross-border relevance across {', '.join(affected)}."

    art["cross_border_score"] = cb_score
    art["bt_relevance_score"] = bt_score
    art["combined_rank"] = round(cb_score * 0.55 + bt_score * 0.45, 2)
    art["affected_countries"] = json.dumps(affected)
    art["ai_topic_category"] = cat
    art["why_it_matters"] = why
    return art


def fast_serverless_refresh(offset: int = 0, limit: int = 8) -> dict:
    """
    Fast parallel live-fetch for Vercel (batched so each call stays well under 10s):
      1. Fetches `feeds[offset : offset + limit]` concurrently (2.5s per-feed timeout, 5.5s pool budget).
      2. Deduplicates against the active snapshot + `/tmp` delta.
      3. Translates & scores brand-new articles and saves updated delta to `/tmp`.
    """
    t_start = time.time()
    snap = get_active_snapshot() or {"stats": {}, "clusters": [], "articles": [], "bt_articles": [], "feeds": load_feeds()}
    existing_ids = {a["id"] for a in snap.get("articles", [])} | {b["id"] for b in snap.get("bt_articles", [])}
    existing_links = {a["link"] for a in snap.get("articles", [])} | {b["link"] for b in snap.get("bt_articles", [])}

    all_feeds = load_feeds()
    total_feeds = len(all_feeds)
    feeds = all_feeds[offset : offset + limit] if limit > 0 else all_feeds
    now_iso = datetime.now(timezone.utc).isoformat()
    new_asean_raw: List[dict] = []
    new_bt_raw: List[dict] = []
    feeds_ok = 0

    def _fetch_one(fcfg: dict):
        return fcfg, fetch_single_feed(fcfg, timeout=2.5, allow_mirror=False)

    pool = ThreadPoolExecutor(max_workers=min(8, max(1, len(feeds))))
    futures = [pool.submit(_fetch_one, f) for f in feeds]
    try:
        for fut in as_completed(futures, timeout=6.8):
            if time.time() - t_start > 7.2:
                break
            try:
                fcfg, (parsed, status, err) = fut.result()
                if err or parsed is None:
                    continue
                feeds_ok += 1
                for entry in parsed.entries[:10]:
                    title = clean_html_text(entry.get("title", ""))
                    link = (entry.get("link") or "").strip()
                    if not title or not link or link in existing_links:
                        continue
                    aid = make_article_id(link, title)
                    if aid in existing_ids:
                        continue
                    existing_ids.add(aid)
                    existing_links.add(link)

                    raw_sum = entry.get("summary") or entry.get("description") or ""
                    summary = clean_html_text(raw_sum)
                    if summary == title:
                        summary = ""
                    pub_date = parse_pub_date(entry)
                    lang = fcfg["language"]

                    item = {
                        "id": aid,
                        "feed_id": fcfg["id"],
                        "source_name": fcfg["name"],
                        "country": fcfg["country"],
                        "language": lang,
                        "title": title,
                        "summary": summary,
                        "title_en": title if lang == "en" else "",
                        "summary_en": summary if lang == "en" else "",
                        "link": link,
                        "pub_date": pub_date,
                        "collected_at": now_iso,
                        "keyword_topics": json.dumps(match_preliminary_topics(title, summary), ensure_ascii=False),
                    }
                    if fcfg["id"] == "sg-businesstimes-coverage":
                        new_bt_raw.append(item)
                    else:
                        new_asean_raw.append(item)
            except Exception:
                continue
    except Exception:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # Translate newly discovered non-English articles (cap at 8 to stay well within Vercel's 10s limit)
    non_en = [a for a in new_asean_raw if a["language"] != "en"][:8]
    if non_en:
        api_key = get_gemini_api_key()
        translated_map = {}
        if api_key and (time.time() - t_start) < 5.5:
            try:
                translated_map = translate_batch_gemini(non_en, api_key)
            except Exception:
                translated_map = {}
        missing_tr = [a for a in non_en if not (translated_map.get(a["id"]) or {}).get("title_en")]
        for a in non_en:
            tr = translated_map.get(a["id"])
            if tr and tr.get("title_en"):
                a["title_en"] = tr["title_en"]
                a["summary_en"] = tr.get("summary_en", "")
        if missing_tr and (time.time() - t_start) < 7.5:
            def _tr_one(art: dict):
                try:
                    return art["id"], translate_single_fallback(art["title"], art["language"])
                except Exception:
                    return art["id"], art["title"]
            tr_pool = ThreadPoolExecutor(max_workers=8)
            try:
                for fut in as_completed([tr_pool.submit(_tr_one, a) for a in missing_tr], timeout=2.5):
                    try:
                        aid_t, title_t = fut.result()
                        for a in missing_tr:
                            if a["id"] == aid_t:
                                a["title_en"] = title_t
                    except Exception:
                        pass
            except Exception:
                pass
            finally:
                tr_pool.shutdown(wait=False, cancel_futures=True)

    # Score newly discovered articles
    scored_new = []
    for a in new_asean_raw:
        if not a.get("title_en"):
            a["title_en"] = a["title"]
        scored_new.append(score_article_lightweight(a))

    # Persist lightweight delta (~KB instead of rewriting 24MB snapshot) to /tmp
    existing_delta_arts = []
    existing_delta_bt = []
    if LIVE_TMP_DELTA.exists():
        try:
            with open(LIVE_TMP_DELTA, "r", encoding="utf-8") as f:
                prev_d = json.load(f)
            base_ts = (_load_base_snapshot() or {}).get("generated_at", "")
            if prev_d.get("generated_at", "") >= base_ts:
                existing_delta_arts = prev_d.get("articles") or []
                existing_delta_bt = prev_d.get("bt_articles") or []
        except Exception:
            pass

    delta_payload = {
        "generated_at": now_iso,
        "articles": scored_new + existing_delta_arts,
        "bt_articles": new_bt_raw + existing_delta_bt,
    }
    try:
        with open(LIVE_TMP_DELTA, "w", encoding="utf-8") as f:
            json.dump(delta_payload, f, ensure_ascii=False)
    except Exception:
        pass

    return {
        "feeds_checked": feeds_ok,
        "batch_size": len(feeds),
        "total_feeds": total_feeds,
        "new_articles": len(scored_new) + len(new_bt_raw),
        "elapsed_seconds": round(time.time() - t_start, 2),
        "generated_at": now_iso,
    }


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    """Run incremental RSS collection (batched live-fetch on Vercel; optional full pipeline locally)."""
    try:
        if not DB_PATH.exists() or request.args.get("offset") is not None:
            offset = max(0, int(request.args.get("offset", 0) or 0))
            limit = max(1, min(32, int(request.args.get("limit", 8) or 8)))
            summary = fast_serverless_refresh(offset=offset, limit=limit)
            return jsonify({"ok": True, "summary": summary})
        from pipeline import run_full_pipeline

        summary = run_full_pipeline(limit_per_feed=15)
        return jsonify({"ok": True, "summary": summary})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/usage", methods=["GET"])
def api_usage():
    """Return Gemini API & Vercel bandwidth usage metrics and active budget/limit alerts."""
    try:
        report = get_usage_report(db_path=DB_PATH, trigger_webhook=True)
        return jsonify({"ok": True, **report})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/usage/limits", methods=["POST"])
def api_update_usage_limits():
    """Update configurable budget/limit alert thresholds."""
    payload = request.get_json(force=True, silent=True) or {}
    try:
        save_limits(payload)
        report = get_usage_report(db_path=DB_PATH, trigger_webhook=False)
        return jsonify({"ok": True, **report})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


if __name__ == "__main__":
    if DB_PATH.exists() and not SNAPSHOT_FILE.exists():
        from pipeline import export_dashboard_snapshot

        export_dashboard_snapshot()
    print("\n" + "=" * 72)
    print("  ASEAN Cross-Border News Radar — The Business Times Editorial Desk")
    print("  Open in your browser: http://127.0.0.1:5000")
    print("=" * 72 + "\n")
    app.run(host="127.0.0.1", port=5000, debug=False)
