"""
Daily 8:00 AM SGT Morning Briefing Email Alert
===============================================
Sends a morning editorial digest to all approved BT / SPH & correspondent emails
containing:
  1. 3 Latest Top Cross-Border Topics (newest Top Priority 8+ clusters)
  2. 3 Best Fit Topics for The Business Times (first-page ranking criteria)

Designed to run immediately after `pipeline.py` in `.github/workflows/morning_digest.yml`
at 00:00 UTC (08:00 SGT) daily.
"""

import argparse
import html
import os
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import List, Optional, Tuple

import requests

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

from app import load_radar_data

SGT_TZ = timezone(timedelta(hours=8))

SUBSCRIBERS_BY_TIME = {
    "08:00 SGT": ["jtran@sph.com.sg"],
    "11:00 SGT": [],
    "14:00 SGT": [],
    "17:00 SGT": [],
}


def resolve_active_slot(explicit_slot: Optional[str] = None) -> str:
    """Resolve the active SGT briefing slot (`08:00 SGT`, `11:00 SGT`, `14:00 SGT`, `17:00 SGT`)."""
    candidate = (explicit_slot or os.getenv("BRIEF_SLOT", "")).strip()
    if candidate in SUBSCRIBERS_BY_TIME:
        return candidate
    now_sgt = datetime.now(SGT_TZ)
    hour = now_sgt.hour
    if hour < 10:
        return "08:00 SGT"
    if hour < 13:
        return "11:00 SGT"
    if hour < 16:
        return "14:00 SGT"
    return "17:00 SGT"


def get_morning_recipients(slot: str) -> List[str]:
    override = os.getenv("MORNING_DIGEST_RECIPIENTS", "").strip()
    if override:
        return [e.strip() for e in override.split(",") if e.strip()]
    return list(SUBSCRIBERS_BY_TIME.get(slot, []))


def select_digest_topics(limit: int = 3) -> Tuple[List[dict], List[dict]]:
    """
    Return `(latest_top_clusters, best_fit_clusters)`:
      - `latest_top_clusters`: newest Top Priority (BT >= 8.0) clusters in reverse chronological order.
      - `best_fit_clusters`: first-page criteria (latest date YYYY-MM-DD, then highest combined_rank_score on BT >= 6.0).
    """
    data = load_radar_data(country_filter="ALL", category_filter="ALL", min_score=0.0, search_query="")
    all_clusters = data.get("clusters") or []

    top_8 = [c for c in all_clusters if float(c.get("avg_bt_relevance_score") or 0.0) >= 8.0]
    bt_6 = [c for c in all_clusters if float(c.get("avg_bt_relevance_score") or 0.0) >= 6.0]

    latest_pool = top_8 if len(top_8) >= limit else (bt_6 if len(bt_6) >= limit else all_clusters)
    latest_top = latest_pool[:limit]

    fit_pool = bt_6 if len(bt_6) >= limit else all_clusters
    best_fit = sorted(
        fit_pool,
        key=lambda c: (
            (c.get("latest_pub_date") or "")[:10],
            float(c.get("combined_rank_score") or 0.0),
            c.get("latest_pub_date") or "",
        ),
        reverse=True,
    )[:limit]

    return latest_top, best_fit


def _format_topic_text(idx: int, c: dict) -> str:
    markets = ", ".join(c.get("countries_list") or [])
    score = float(c.get("avg_bt_relevance_score") or 0.0)
    outlets = len(c.get("members") or [])
    overview = (c.get("why_cluster_matters") or "").strip()
    bt_check = (c.get("bt_prior_coverage") or "").strip()
    links = "\n".join(
        f"   - [{m.get('country')}] {m.get('source_name')}: {m.get('title_en') or m.get('title')} ({m.get('link')})"
        for m in (c.get("members") or [])[:3]
    )
    return (
        f"{idx}. {c.get('cluster_title')}\n"
        f"   Markets: {markets} | BT Fit: {score:.1f}/10 | {outlets} outlets\n"
        f"   Overview: {overview}\n"
        f"   BT Coverage: {bt_check}\n"
        f"{links}"
    )


def _format_topic_html(idx: int, c: dict) -> str:
    markets = html.escape(", ".join(c.get("countries_list") or []))
    score = float(c.get("avg_bt_relevance_score") or 0.0)
    outlets = len(c.get("members") or [])
    title = html.escape(c.get("cluster_title") or "Cross-Border Topic")
    overview = html.escape((c.get("why_cluster_matters") or "").strip())
    bt_check = html.escape((c.get("bt_prior_coverage") or "").strip())
    links_html = "".join(
        f"<li style='margin:3px 0;font-size:13px;'>"
        f"<strong>[{html.escape(m.get('country', ''))}] {html.escape(m.get('source_name', ''))}:</strong> "
        f"<a href='{html.escape(m.get('link', '#'))}' style='color:#007bad;text-decoration:underline;'>"
        f"{html.escape(m.get('title_en') or m.get('title') or '')}</a></li>"
        for m in (c.get("members") or [])[:3]
    )
    return (
        f"<div style='border:1px solid #e5eef5;border-left:4px solid #007bad;border-radius:6px;"
        f"padding:14px 16px;margin-bottom:12px;background:#ffffff;'>"
        f"<div style='font-size:12px;color:#64748b;margin-bottom:4px;'>"
        f"<strong>#{idx}</strong> &middot; {markets} &middot; "
        f"<span style='color:#007bad;font-weight:600;'>BT Fit: {score:.1f}/10</span> &middot; {outlets} outlets</div>"
        f"<div style='font-family:Georgia,serif;font-size:16px;font-weight:700;color:#1a1a1a;margin-bottom:6px;'>{title}</div>"
        f"<div style='font-size:13px;color:#334155;line-height:1.5;margin-bottom:6px;'>{overview}</div>"
        f"<div style='font-size:12px;color:#475569;margin-bottom:8px;'><strong>🇸🇬 BT Check:</strong> {bt_check}</div>"
        f"<ul style='margin:0;padding-left:18px;color:#334155;'>{links_html}</ul>"
        f"</div>"
    )


def build_digest_email(
    slot_label: str = "08:00 SGT",
    dashboard_url: str = "https://asean-news-radar.vercel.app/",
) -> Tuple[str, str, str]:
    now_sgt = datetime.now(SGT_TZ)
    date_label = now_sgt.strftime("%d %b %Y")
    latest_top, best_fit = select_digest_topics(limit=3)

    subject = f"BT ASEAN News Radar Brief ({date_label} · {slot_label})"

    text_body = (
        f"Good day team,\n\n"
        f"Here is your {date_label} ({slot_label}) ASEAN Cross-Border News Radar briefing.\n\n"
        f"====================================================\n"
        f"1. THREE LATEST TOP CROSS-BORDER TOPICS (TOP PRIORITY 8+)\n"
        f"====================================================\n\n"
        + ("\n\n".join(_format_topic_text(i + 1, c) for i, c in enumerate(latest_top)) or "No topics found.")
        + "\n\n====================================================\n"
        f"2. THREE BEST FIT TOPICS FOR THE BUSINESS TIMES\n"
        f"====================================================\n\n"
        + ("\n\n".join(_format_topic_text(i + 1, c) for i, c in enumerate(best_fit)) or "No topics found.")
        + f"\n\nOpen full dashboard & AI Pitch Composer: {dashboard_url}\n"
    )

    latest_html = "".join(_format_topic_html(i + 1, c) for i, c in enumerate(latest_top))
    fit_html = "".join(_format_topic_html(i + 1, c) for i, c in enumerate(best_fit))
    html_body = (
        f"<div style='font-family:Arial,sans-serif;max-width:680px;margin:0 auto;background:#f8fafc;padding:20px;color:#1e293b;'>"
        f"<div style='background:#1a1a1a;color:#ffffff;padding:18px 22px;border-bottom:3px solid #fa9b22;border-radius:8px 8px 0 0;'>"
        f"<div style='font-size:11px;letter-spacing:1px;text-transform:uppercase;color:#0086bd;font-weight:700;'>The Business Times &middot; ASEAN Regional Desk</div>"
        f"<h1 style='font-family:Georgia,serif;font-size:22px;margin:4px 0 4px;'>ASEAN Cross-Border News Radar</h1>"
        f"<div style='font-size:13px;color:#cbd5e1;'>Briefing &middot; {html.escape(date_label)} &middot; {html.escape(slot_label)}</div>"
        f"</div>"
        f"<div style='padding:18px 4px;'>"
        f"<h2 style='font-size:15px;color:#007bad;margin:0 0 10px;'>1. Three Latest Top Cross-Border Topics (Top Priority 8+)</h2>"
        f"{latest_html}"
        f"<h2 style='font-size:15px;color:#007bad;margin:18px 0 10px;'>2. Three Best Fit Topics for The Business Times</h2>"
        f"{fit_html}"
        f"<div style='text-align:center;margin-top:20px;'>"
        f"<a href='{html.escape(dashboard_url)}' style='display:inline-block;background:#fa9b22;color:#1a1a1a;font-weight:700;"
        f"text-decoration:none;padding:11px 24px;border-radius:9999px;font-size:14px;'>Open Radar &amp; Draft Pitch &rarr;</a>"
        f"</div></div></div>"
    )
    return subject, text_body, html_body


def send_morning_digest(dry_run: bool = False, slot: Optional[str] = None) -> bool:
    active_slot = resolve_active_slot(slot)
    recipients = get_morning_recipients(active_slot)
    if not recipients:
        print(f"[i] No approved subscribers for {active_slot}; skipping email delivery.")
        return True
    subject, text_body, html_body = build_digest_email(slot_label=active_slot)
    if dry_run:
        print(f"[DRY-RUN] Subject: {subject}")
        print(f"[DRY-RUN] Recipients ({len(recipients)}): {', '.join(recipients)}")
        print(text_body[:1200])
        return True

    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    if resend_key:
        from_email = os.getenv("RESEND_FROM_EMAIL", "ASEAN News Radar <onboarding@resend.dev>").strip()
        resp = requests.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {resend_key}", "Content-Type": "application/json"},
            json={"from": from_email, "to": recipients, "subject": subject, "text": text_body, "html": html_body},
            timeout=20,
        )
        resp.raise_for_status()
        print(f"[+] Sent morning digest via Resend to {len(recipients)} recipients.")
        return True

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    if not smtp_host:
        raise RuntimeError("Neither SMTP_HOST nor RESEND_API_KEY is configured for morning digest delivery.")

    smtp_port = int(os.getenv("SMTP_PORT", "587") or "587")
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()
    smtp_from = os.getenv("SMTP_FROM", smtp_user or "noreply@sph.com.sg").strip()

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_from
    msg["To"] = ", ".join(recipients)
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20) as server:
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
            server.starttls()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)

    print(f"[+] Sent morning digest via SMTP to {len(recipients)} recipients.")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Send scheduled ASEAN News Radar Brief (8am, 11am, 2pm, 5pm SGT)")
    parser.add_argument("--dry-run", action="store_true", help="Print the email digest without sending")
    parser.add_argument("--slot", type=str, default="", help="Explicit slot override (e.g. '08:00 SGT')")
    args = parser.parse_args()
    send_morning_digest(dry_run=args.dry_run, slot=args.slot or None)
