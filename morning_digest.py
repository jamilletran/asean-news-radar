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

from urllib.parse import urlencode

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

from app import load_radar_data
from auth import sign_unsubscribe_token

SGT_TZ = timezone(timedelta(hours=8))
UNSUBSCRIBED_FILE = Path(__file__).resolve().parent / "data" / "unsubscribed_slots.json"

SUBSCRIBERS_BY_TIME = {
    "08:00 SGT": [
        "jtran@sph.com.sg",
        "hwee@sph.com.sg",
        "anitag@sph.com.sg",
        "saeval@sph.com.sg",
        "lionellim@sph.com.sg",
        "rxgoh@sph.com.sg",
        "yrenald@sph.com.sg",
        "chuahbeekim@sph.com.sg",
        "rachelranosa@sph.com.sg",
        "jasmineis@sph.com.sg",
        "aileng@sph.com.sg",
    ],
    "11:00 SGT": ["jtran@sph.com.sg"],
    "14:00 SGT": ["jtran@sph.com.sg"],
    "17:00 SGT": ["jtran@sph.com.sg"],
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


def load_unsubscribed_for_slot(slot: str) -> set:
    if not UNSUBSCRIBED_FILE.exists():
        return set()
    try:
        import json

        data = json.loads(UNSUBSCRIBED_FILE.read_text(encoding="utf-8"))
        return {str(e).strip().lower() for e in (data.get(slot) or []) if str(e).strip()}
    except Exception:
        return set()


def get_morning_recipients(slot: str) -> List[str]:
    override = os.getenv("MORNING_DIGEST_RECIPIENTS", "").strip()
    base = (
        [e.strip() for e in override.split(",") if e.strip()]
        if override
        else list(SUBSCRIBERS_BY_TIME.get(slot, []))
    )
    unsub = load_unsubscribed_for_slot(slot)
    return [e for e in base if e.lower() not in unsub]


def make_unsubscribe_url(
    email: str,
    slot: str,
    dashboard_url: str = "https://asean-news-radar.vercel.app/",
) -> str:
    base = dashboard_url.rstrip("/")
    sig = sign_unsubscribe_token(email, slot)
    qs = urlencode({"email": email.strip().lower(), "slot": slot, "sig": sig})
    return f"{base}/api/morning-brief/unsubscribe?{qs}"


def make_track_open_url(
    email: str,
    slot: str,
    dashboard_url: str = "https://asean-news-radar.vercel.app/",
) -> str:
    base = dashboard_url.rstrip("/")
    norm = email.strip().lower()
    sig = sign_unsubscribe_token(norm, slot)
    qs = urlencode({"email": norm, "slot": slot, "sig": sig})
    return f"{base}/t/o?{qs}"


def make_track_click_url(
    target_url: str,
    email: str,
    slot: str,
    label: str = "",
    cluster_id: str = "",
    dashboard_url: str = "https://asean-news-radar.vercel.app/",
) -> str:
    if not email or not target_url.startswith(("http://", "https://")):
        return target_url
    base = dashboard_url.rstrip("/")
    norm = email.strip().lower()
    sig = sign_unsubscribe_token(norm, slot)
    qs = urlencode({
        "u": target_url,
        "email": norm,
        "slot": slot,
        "sig": sig,
        "label": label[:80],
        "cid": cluster_id[:64],
    })
    return f"{base}/t/c?{qs}"


def select_digest_topics(limit: int = 7, max_age_hours: int = 24, slot_label: str = "08:00 SGT") -> List[dict]:
    """
    - For `08:00 SGT`: return top `limit` (7) highest-scoring cross-border clusters from the past 24h (`BT >= 6.0`),
      backfilling from up to 72h if fewer than `limit` clusters fall inside the 24h window.
    - For `11:00 SGT`, `14:00 SGT`, `17:00 SGT`: return `limit` (7) latest intraday clusters with `BT >= 8.0`, newest first.
    """
    data = load_radar_data(country_filter="ALL", category_filter="ALL", min_score=0.0, search_query="")
    all_clusters = data.get("clusters") or []
    now_utc = datetime.now(timezone.utc)
    cutoff_utc = now_utc - timedelta(hours=max_age_hours)
    fallback_cutoff_utc = now_utc - timedelta(hours=max(max_age_hours, 72))
    is_morning = slot_label == "08:00 SGT"
    min_bt = 6.0 if is_morning else 8.0

    filtered: List[dict] = []
    backfill: List[dict] = []
    for c in all_clusters:
        if float(c.get("avg_bt_relevance_score") or 0.0) < min_bt:
            continue
        pub_raw = (c.get("latest_pub_date") or "").strip()
        if not pub_raw:
            continue
        try:
            pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=timezone.utc)
        except Exception:
            continue
        if pub_dt >= cutoff_utc:
            filtered.append(c)
        elif pub_dt >= fallback_cutoff_utc:
            backfill.append(c)

    if is_morning:
        sort_key = lambda c: (
            float(c.get("combined_rank_score") or 0.0),
            float(c.get("avg_bt_relevance_score") or 0.0),
            c.get("latest_pub_date") or "",
        )
        filtered.sort(key=sort_key, reverse=True)
        if len(filtered) < limit and backfill:
            backfill.sort(key=sort_key, reverse=True)
            seen = {c.get("cluster_id") for c in filtered}
            for c in backfill:
                if c.get("cluster_id") not in seen:
                    filtered.append(c)
                    seen.add(c.get("cluster_id"))
                if len(filtered) >= limit:
                    break
    else:
        # 11am / 2pm / 5pm SGT: latest breaking developments (BT >= 8.0), newest first
        filtered.sort(
            key=lambda c: (
                c.get("latest_pub_date") or "",
                float(c.get("combined_rank_score") or 0.0),
            ),
            reverse=True,
        )
    return filtered[:limit]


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


def _format_topic_html(
    idx: int,
    c: dict,
    recipient_email: str = "",
    slot_label: str = "08:00 SGT",
    dashboard_url: str = "https://asean-news-radar.vercel.app/",
) -> str:
    markets = html.escape(", ".join(c.get("countries_list") or []))
    score = float(c.get("avg_bt_relevance_score") or 0.0)
    outlets = len(c.get("members") or [])
    title = html.escape(c.get("cluster_title") or "Cross-Border Topic")
    overview = html.escape((c.get("why_cluster_matters") or "").strip())
    bt_check = html.escape((c.get("bt_prior_coverage") or "").strip())
    cid = c.get("cluster_id") or ""
    topic_dash_url = f"{dashboard_url.rstrip('/')}/dashboard"
    if cid:
        topic_dash_url = f"{topic_dash_url}?{urlencode({'cluster': cid})}#cluster-{cid}"
    tracked_topic_url = (
        make_track_click_url(
            topic_dash_url,
            recipient_email,
            slot_label,
            label=f"open_cluster:{cid}",
            cluster_id=cid,
            dashboard_url=dashboard_url,
        )
        if recipient_email
        else topic_dash_url
    )
    links_html = "".join(
        f"<li style='margin:3px 0;font-size:13px;'>"
        f"<strong>[{html.escape(m.get('country', ''))}] {html.escape(m.get('source_name', ''))}:</strong> "
        + "<a href='" + html.escape(make_track_click_url(
            m.get('link', '#'), recipient_email, slot_label,
            label=f"{m.get('country', '')}:{m.get('source_name', '')}",
            cluster_id=cid, dashboard_url=dashboard_url
        )) + "' style='color:#007bad;text-decoration:underline;'>"
        + html.escape(m.get('title_en') or m.get('title') or '') + "</a></li>"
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
        f"<ul style='margin:0 0 10px;padding-left:18px;color:#334155;'>{links_html}</ul>"
        f"<div><a href='{html.escape(tracked_topic_url)}' style='display:inline-block;background:#fa9b22;color:#1a1a1a;"
        f"font-weight:700;text-decoration:none;padding:6px 14px;border-radius:9999px;font-size:12px;'>"
        f"&#9993;&#65039; Open Topic &amp; Draft Pitch &rarr;</a></div>"
        f"</div>"
    )


def build_digest_email(
    slot_label: str = "08:00 SGT",
    dashboard_url: str = "https://asean-news-radar.vercel.app/",
    recipient_email: str = "",
) -> Tuple[str, str, str]:
    now_sgt = datetime.now(SGT_TZ)
    date_label = now_sgt.strftime("%d %b %Y")
    top_clusters = select_digest_topics(limit=7, max_age_hours=24, slot_label=slot_label)
    section_title = (
        "Latest Top Cross-Border Topics (Top Priority 6+)"
        if slot_label == "08:00 SGT"
        else "Latest Intraday Cross-Border Updates (Top Priority 8+)"
    )

    subject = f"BT ASEAN News Radar Brief ({date_label} · {slot_label})"
    unsub_url = make_unsubscribe_url(recipient_email, slot_label, dashboard_url) if recipient_email else ""
    unsub_text = f"\nUnsubscribe from {slot_label} brief: {unsub_url}\n" if unsub_url else ""
    unsub_html = (
        f"<p style='text-align:center;font-size:11px;color:#64748b;margin-top:16px;'>"
        f"Prefer not to receive the <strong>{html.escape(slot_label)}</strong> brief? "
        f"<a href='{html.escape(unsub_url)}' style='color:#007bad;text-decoration:underline;'>Unsubscribe from {html.escape(slot_label)}</a>"
        f"</p>"
        if unsub_url
        else ""
    )

    text_body = (
        f"Good day team,\n\n"
        f"Here is your {date_label} ({slot_label}) ASEAN Cross-Border News Radar briefing (last 24 hours).\n\n"
        f"====================================================\n"
        f"{section_title.upper()}\n"
        f"====================================================\n\n"
        + (
            "\n\n".join(_format_topic_text(i + 1, c) for i, c in enumerate(top_clusters))
            or "No new Top Priority 6+ cross-border topics in the last 24 hours."
        )
        + f"\n\nExplore More — Open Radar & Draft Pitch: {dashboard_url}\n"
        + unsub_text
    )

    topics_html = (
        "".join(
            _format_topic_html(
                i + 1,
                c,
                recipient_email=recipient_email,
                slot_label=slot_label,
                dashboard_url=dashboard_url,
            )
            for i, c in enumerate(top_clusters)
        )
        or "<p style='font-size:13px;color:#475569;'>No new Top Priority 6+ cross-border topics in the last 24 hours.</p>"
    )
    cta_target = dashboard_url.rstrip("/") + "/dashboard"
    tracked_cta_url = (
        make_track_click_url(cta_target, recipient_email, slot_label, label="cta_open_dashboard", dashboard_url=dashboard_url)
        if recipient_email
        else cta_target
    )
    open_pixel_html = (
        f"<img src='{html.escape(make_track_open_url(recipient_email, slot_label, dashboard_url))}' "
        f"width='1' height='1' alt='' style='display:block;width:1px;height:1px;border:0;' />"
        if recipient_email
        else ""
    )
    html_body = (
        f"<div style='font-family:Arial,sans-serif;max-width:680px;margin:0 auto;background:#f8fafc;padding:20px;color:#1e293b;'>"
        f"<div style='background:#1a1a1a;color:#ffffff;padding:18px 22px;border-bottom:3px solid #fa9b22;border-radius:8px 8px 0 0;'>"
        f"<div style='font-size:11px;letter-spacing:1px;text-transform:uppercase;color:#0086bd;font-weight:700;'>The Business Times &middot; ASEAN Regional Desk</div>"
        f"<h1 style='font-family:Georgia,serif;font-size:22px;margin:4px 0 4px;'>ASEAN Cross-Border News Radar</h1>"
        f"<div style='font-size:13px;color:#cbd5e1;'>Briefing &middot; {html.escape(date_label)} &middot; {html.escape(slot_label)} (Last 24 Hours)</div>"
        f"</div>"
        f"<div style='padding:18px 4px;'>"
        f"<h2 style='font-size:15px;color:#007bad;margin:0 0 12px;'>{html.escape(section_title)}</h2>"
        f"{topics_html}"
        f"<div style='text-align:center;margin-top:20px;'>"
        f"<a href='{html.escape(tracked_cta_url)}' style='display:inline-block;background:#fa9b22;color:#1a1a1a;font-weight:700;"
        f"text-decoration:none;padding:11px 24px;border-radius:9999px;font-size:14px;'>Explore More &mdash; Open Radar &amp; Draft Pitch &rarr;</a>"
        f"</div>{unsub_html}{open_pixel_html}</div></div>"
    )
    return subject, text_body, html_body


def send_morning_digest(dry_run: bool = False, slot: Optional[str] = None) -> bool:
    active_slot = resolve_active_slot(slot)
    recipients = get_morning_recipients(active_slot)
    if not recipients:
        print(f"[i] No approved subscribers for {active_slot}; skipping email delivery.")
        return True
    if dry_run:
        subject, text_body, _ = build_digest_email(slot_label=active_slot, recipient_email=recipients[0])
        print(f"[DRY-RUN] Subject: {subject}")
        print(f"[DRY-RUN] Recipients ({len(recipients)}): {', '.join(recipients)}")
        print(text_body[:1400])
        return True

    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    if resend_key:
        from_email = os.getenv("RESEND_FROM_EMAIL", "ASEAN News Radar <onboarding@resend.dev>").strip()
        for recipient in recipients:
            subject, text_body, html_body = build_digest_email(slot_label=active_slot, recipient_email=recipient)
            resp = requests.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {resend_key}", "Content-Type": "application/json"},
                json={"from": from_email, "to": [recipient], "subject": subject, "text": text_body, "html": html_body},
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

    def _send_all(server):
        for recipient in recipients:
            subject, text_body, html_body = build_digest_email(slot_label=active_slot, recipient_email=recipient)
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = smtp_from
            msg["To"] = recipient
            msg.set_content(text_body)
            msg.add_alternative(html_body, subtype="html")
            server.send_message(msg)

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20) as server:
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            _send_all(server)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
            server.starttls()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            _send_all(server)

    print(f"[+] Sent morning digest via SMTP to {len(recipients)} recipients.")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Send scheduled ASEAN News Radar Brief (8am, 11am, 2pm, 5pm SGT)")
    parser.add_argument("--dry-run", action="store_true", help="Print the email digest without sending")
    parser.add_argument("--slot", type=str, default="", help="Explicit slot override (e.g. '08:00 SGT')")
    args = parser.parse_args()
    send_morning_digest(dry_run=args.dry_run, slot=args.slot or None)
