"""
Weekly Saturday Morning Email Analytics Report
===============================================
Reads the past 7 days of email open & click events from the Google Sheet
Apps Script webhook (`EMAIL_TRACKING_WEBHOOK_URL`) — or local SQLite fallback —
and emails a summary report every Saturday at 08:00 SGT to `jtran@sph.com.sg`.
"""

import argparse
import html
import os
import smtplib
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Dict, List, Tuple

import requests

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

SGT_TZ = timezone(timedelta(hours=8))
DEFAULT_RECIPIENT = "jtran@sph.com.sg"


def _fetch_events(days: int = 7) -> Tuple[List[dict], str]:
    """Fetch recent email tracking events from Google Sheet webhook or local SQLite."""
    webhook_url = os.getenv("EMAIL_TRACKING_WEBHOOK_URL", "").strip()
    if webhook_url:
        try:
            resp = requests.get(webhook_url, params={"days": days}, timeout=20)
            resp.raise_for_status()
            data = resp.json() or {}
            events = data.get("events") or []
            return events, "Google Sheet"
        except Exception as exc:
            print(f"[!] Warning: failed to fetch from EMAIL_TRACKING_WEBHOOK_URL: {exc}")

    # Fallback to local SQLite if present
    base_dir = Path(__file__).resolve().parent
    db_candidates = [
        base_dir / "data" / "email_events.db",
        Path("/tmp/asean_email_events.db"),
    ]
    cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    for db_path in db_candidates:
        if db_path.exists():
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT created_at, event_type, email, slot, label, cluster_id, target_url "
                    "FROM email_events WHERE created_at >= ? ORDER BY id DESC",
                    (cutoff_iso,),
                ).fetchall()
                return [dict(r) for r in rows], f"SQLite ({db_path.name})"
            finally:
                conn.close()

    return [], "none"


def _friendly_label(ev: dict) -> str:
    label = (ev.get("label") or "").strip()
    if label.startswith("open_cluster:"):
        cid = label.split(":", 1)[1]
        return f"Open Topic & Draft Pitch ({cid})"
    if label == "cta_open_dashboard":
        return "Explore More — Open Radar & Draft Pitch (CTA)"
    return label or (ev.get("target_url") or "Unknown link")


def summarize_events(events: List[dict]) -> dict:
    """Aggregate opens, clicks, per-subscriber stats, top links, and slot totals."""
    total_opens = 0
    total_clicks = 0
    openers = set()
    clickers = set()
    by_sub: Dict[str, dict] = defaultdict(lambda: {"opens": 0, "clicks": 0, "last_activity": ""})
    by_link: Dict[Tuple[str, str], int] = defaultdict(int)
    by_slot: Dict[str, dict] = defaultdict(lambda: {"opens": 0, "clicks": 0})

    for ev in events:
        etype = (ev.get("event_type") or "").strip().lower()
        email = (ev.get("email") or "unknown").strip().lower()
        slot = (ev.get("slot") or "unknown").strip()
        ts = (ev.get("created_at") or "").strip()

        sub = by_sub[email]
        if ts > sub["last_activity"]:
            sub["last_activity"] = ts

        if etype == "open":
            total_opens += 1
            openers.add(email)
            sub["opens"] += 1
            by_slot[slot]["opens"] += 1
        elif etype == "click":
            total_clicks += 1
            clickers.add(email)
            sub["clicks"] += 1
            by_slot[slot]["clicks"] += 1
            by_link[(_friendly_label(ev), (ev.get("target_url") or "").strip())] += 1

    subscribers_sorted = sorted(
        [{"email": k, **v} for k, v in by_sub.items()],
        key=lambda r: (r["clicks"], r["opens"], r["last_activity"]),
        reverse=True,
    )
    links_sorted = sorted(
        [{"label": k[0], "target_url": k[1], "clicks": v} for k, v in by_link.items()],
        key=lambda r: r["clicks"],
        reverse=True,
    )[:20]
    slots_sorted = sorted(
        [{"slot": k, **v} for k, v in by_slot.items()],
        key=lambda r: (r["opens"] + r["clicks"]),
        reverse=True,
    )

    return {
        "total_opens": total_opens,
        "total_clicks": total_clicks,
        "unique_openers": len(openers),
        "unique_clickers": len(clickers),
        "subscribers": subscribers_sorted,
        "top_links": links_sorted,
        "by_slot": slots_sorted,
    }


def build_weekly_report_email(days: int = 7) -> Tuple[str, str, str]:
    now_sgt = datetime.now(SGT_TZ)
    end_label = now_sgt.strftime("%d %b %Y")
    start_label = (now_sgt - timedelta(days=days)).strftime("%d %b %Y")

    events, source_name = _fetch_events(days=days)
    stats = summarize_events(events)

    subject = f"ASEAN Radar Weekly Email Analytics ({start_label} – {end_label})"

    # Plain-text version
    text_lines = [
        f"ASEAN Cross-Border News Radar — Weekly Email Analytics ({start_label} to {end_label})",
        f"Data source: {source_name}",
        "",
        f"Total Opens: {stats['total_opens']} ({stats['unique_openers']} unique readers)",
        f"Total Clicks: {stats['total_clicks']} ({stats['unique_clickers']} unique clickers)",
        "",
        "BY SUBSCRIBER:",
    ]
    if stats["subscribers"]:
        for s in stats["subscribers"]:
            text_lines.append(f"  - {s['email']}: {s['opens']} opens, {s['clicks']} clicks (last: {s['last_activity'][:16]})")
    else:
        text_lines.append("  No opens or clicks recorded in the past 7 days.")

    text_lines.extend(["", "TOP CLICKED BUTTONS & LINKS:"])
    if stats["top_links"]:
        for i, lk in enumerate(stats["top_links"], 1):
            text_lines.append(f"  {i}. {lk['label']} — {lk['clicks']} clicks ({lk['target_url']})")
    else:
        text_lines.append("  No clicks recorded in the past 7 days.")

    text_body = "\n".join(text_lines)

    # HTML version
    sub_rows = "".join(
        f"<tr>"
        f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;font-size:13px;'>{html.escape(s['email'])}</td>"
        f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;font-size:13px;text-align:center;font-weight:600;'>{s['opens']}</td>"
        f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;font-size:13px;text-align:center;font-weight:600;color:#007bad;'>{s['clicks']}</td>"
        f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;font-size:12px;color:#64748b;'>{html.escape(s['last_activity'][:16].replace('T', ' '))}</td>"
        f"</tr>"
        for s in stats["subscribers"]
    ) or "<tr><td colspan='4' style='padding:12px;text-align:center;color:#64748b;font-size:13px;'>No opens or clicks recorded this week.</td></tr>"

    link_rows = "".join(
        f"<tr>"
        f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;font-size:13px;'>"
        f"<a href='{html.escape(lk['target_url'] or '#')}' style='color:#007bad;text-decoration:underline;'>{html.escape(lk['label'])}</a></td>"
        f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;font-size:13px;text-align:center;font-weight:700;'>{lk['clicks']}</td>"
        f"</tr>"
        for lk in stats["top_links"]
    ) or "<tr><td colspan='2' style='padding:12px;text-align:center;color:#64748b;font-size:13px;'>No link or button clicks recorded this week.</td></tr>"

    slot_pills = "".join(
        f"<span style='display:inline-block;background:#eef6fb;border:1px solid #cde4f2;border-radius:9999px;"
        f"padding:4px 12px;font-size:12px;margin:0 6px 6px 0;color:#0f2d52;'>"
        f"<strong>{html.escape(sl['slot'])}</strong>: {sl['opens']} opens &middot; {sl['clicks']} clicks</span>"
        for sl in stats["by_slot"]
    ) or "<span style='font-size:12px;color:#64748b;'>No slot activity yet.</span>"

    html_body = (
        f"<div style='font-family:Arial,sans-serif;max-width:680px;margin:0 auto;background:#f8fafc;padding:20px;color:#1e293b;'>"
        f"<div style='background:#1a1a1a;color:#ffffff;padding:18px 22px;border-bottom:3px solid #fa9b22;border-radius:8px 8px 0 0;'>"
        f"<div style='font-size:11px;letter-spacing:1px;text-transform:uppercase;color:#0086bd;font-weight:700;'>The Business Times &middot; ASEAN News Radar</div>"
        f"<h1 style='font-family:Georgia,serif;font-size:21px;margin:4px 0;'>Weekly Email Brief Analytics</h1>"
        f"<div style='font-size:13px;color:#cbd5e1;'>{html.escape(start_label)} &ndash; {html.escape(end_label)} (Last {days} Days) &middot; Source: {html.escape(source_name)}</div>"
        f"</div>"
        f"<div style='background:#ffffff;padding:18px 20px;border:1px solid #e2e8f0;border-top:none;border-radius:0 0 8px 8px;'>"
        f"<table style='width:100%;border-collapse:collapse;margin-bottom:16px;'><tr>"
        f"<td style='width:50%;padding:12px;background:#f1f5f9;border-radius:6px;text-align:center;'>"
        f"<div style='font-size:24px;font-weight:700;color:#0f2d52;'>{stats['total_opens']}</div>"
        f"<div style='font-size:12px;color:#475569;'>Total Opens ({stats['unique_openers']} unique readers)</div></td>"
        f"<td style='width:10px;'></td>"
        f"<td style='width:50%;padding:12px;background:#eff6ff;border-radius:6px;text-align:center;'>"
        f"<div style='font-size:24px;font-weight:700;color:#007bad;'>{stats['total_clicks']}</div>"
        f"<div style='font-size:12px;color:#475569;'>Total Clicks ({stats['unique_clickers']} unique clickers)</div></td>"
        f"</tr></table>"
        f"<div style='margin-bottom:16px;'><div style='font-size:13px;font-weight:700;color:#0f2d52;margin-bottom:6px;'>By Briefing Slot</div>{slot_pills}</div>"
        f"<h2 style='font-size:14px;color:#007bad;margin:16px 0 8px;'>Engagement by Reader</h2>"
        f"<table style='width:100%;border-collapse:collapse;margin-bottom:18px;'>"
        f"<thead><tr style='background:#f8fafc;text-align:left;'>"
        f"<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;font-size:12px;'>Email</th>"
        f"<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;font-size:12px;text-align:center;'>Opens</th>"
        f"<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;font-size:12px;text-align:center;'>Clicks</th>"
        f"<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;font-size:12px;'>Last Activity (UTC)</th>"
        f"</tr></thead><tbody>{sub_rows}</tbody></table>"
        f"<h2 style='font-size:14px;color:#007bad;margin:16px 0 8px;'>Top Clicked Buttons &amp; Story Links</h2>"
        f"<table style='width:100%;border-collapse:collapse;'>"
        f"<thead><tr style='background:#f8fafc;text-align:left;'>"
        f"<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;font-size:12px;'>Button / Story</th>"
        f"<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;font-size:12px;text-align:center;'>Clicks</th>"
        f"</tr></thead><tbody>{link_rows}</tbody></table>"
        f"</div></div>"
    )
    return subject, text_body, html_body


def send_weekly_report(dry_run: bool = False, days: int = 7) -> bool:
    recipient = os.getenv("WEEKLY_ANALYTICS_RECIPIENT", DEFAULT_RECIPIENT).strip() or DEFAULT_RECIPIENT
    subject, text_body, html_body = build_weekly_report_email(days=days)

    if dry_run:
        print(f"[DRY-RUN] To: {recipient}")
        print(f"[DRY-RUN] Subject: {subject}")
        print(text_body)
        return True

    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    if resend_key:
        from_email = os.getenv("RESEND_FROM_EMAIL", "ASEAN News Radar <onboarding@resend.dev>").strip()
        resp = requests.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {resend_key}", "Content-Type": "application/json"},
            json={"from": from_email, "to": [recipient], "subject": subject, "text": text_body, "html": html_body},
            timeout=20,
        )
        resp.raise_for_status()
        print(f"[+] Sent weekly analytics report via Resend to {recipient}.")
        return True

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    if not smtp_host:
        raise RuntimeError("Neither RESEND_API_KEY nor SMTP_HOST is configured for weekly analytics delivery.")
    smtp_port = int(os.getenv("SMTP_PORT", "587") or "587")
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()
    smtp_from = os.getenv("SMTP_FROM", smtp_user or "noreply@sph.com.sg").strip()

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_from
    msg["To"] = recipient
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
    print(f"[+] Sent weekly analytics report via SMTP to {recipient}.")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Send weekly Saturday morning email analytics report.")
    parser.add_argument("--dry-run", action="store_true", help="Print summary without sending email.")
    parser.add_argument("--days", type=int, default=7, help="Number of days to summarize (default: 7).")
    args = parser.parse_args()
    send_weekly_report(dry_run=args.dry_run, days=args.days)
