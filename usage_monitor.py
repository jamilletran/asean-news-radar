"""
Budget & Usage Limit Monitor — Gemini API & Vercel Bandwidth Alerts
===================================================================
Tracks real-time Gemini API requests, token consumption (from Gemini
`usageMetadata`), 429 rate-limit / quota events, and HTTP egress bandwidth
(for Vercel Hobby 100 GB/month Fast Data Transfer & serverless invocations).

Works seamlessly in both environments:
- Local / GitHub Actions: persists events in SQLite (`data/articles.db` -> `usage_events`)
  and custom limits in `data/usage_limits.json`.
- Serverless (Vercel): falls back to `/tmp/asean_usage_metrics.json` and `/tmp/usage_limits.json`
  since the deployment filesystem is read-only.

Optional webhook notifications:
  Set `ALERT_WEBHOOK_URL` in `.env` (Slack, Discord, or generic JSON webhook) to
  receive automatic notifications when a warning or critical threshold is crossed.
"""

import json
import os
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "articles.db"
SNAPSHOT_FILE = BASE_DIR / "data" / "dashboard_snapshot.json"
LOCAL_LIMITS_FILE = BASE_DIR / "data" / "usage_limits.json"
TMP_METRICS_FILE = Path(tempfile.gettempdir()) / "asean_usage_metrics.json"
TMP_LIMITS_FILE = Path(tempfile.gettempdir()) / "asean_usage_limits.json"

_LOCK = threading.Lock()
_LAST_WEBHOOK_SENT: Dict[str, float] = {}
WEBHOOK_COOLDOWN_SECONDS = 1800  # 30 minutes per alert ID


def default_limits() -> Dict[str, Any]:
    return {
        "gemini_daily_requests_limit": int(os.getenv("GEMINI_DAILY_REQ_LIMIT", "1500")),
        "gemini_daily_tokens_limit": int(os.getenv("GEMINI_DAILY_TOKEN_LIMIT", "1000000")),
        "gemini_warn_pct": float(os.getenv("GEMINI_WARN_PCT", "80")),
        "vercel_monthly_bandwidth_gb": float(os.getenv("VERCEL_BANDWIDTH_GB_LIMIT", "100")),
        "vercel_daily_invocations_limit": int(os.getenv("VERCEL_DAILY_INVOCATIONS_LIMIT", "5000")),
        "vercel_warn_pct": float(os.getenv("VERCEL_WARN_PCT", "75")),
    }


def load_limits() -> Dict[str, Any]:
    limits = default_limits()
    for path in (TMP_LIMITS_FILE, LOCAL_LIMITS_FILE):
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                for k, v in saved.items():
                    if k in limits and v is not None:
                        limits[k] = type(limits[k])(v)
                break
            except Exception:
                continue
    return limits


def save_limits(new_limits: Dict[str, Any]) -> Dict[str, Any]:
    current = load_limits()
    for k in list(current.keys()):
        if k in new_limits and new_limits[k] is not None:
            val = type(current[k])(new_limits[k])
            if val > 0:
                current[k] = val

    target = LOCAL_LIMITS_FILE if (BASE_DIR / "data").exists() and os.access(BASE_DIR / "data", os.W_OK) else TMP_LIMITS_FILE
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=2)
    except OSError:
        with open(TMP_LIMITS_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=2)
    return current


def _ensure_usage_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS usage_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            day TEXT NOT NULL,
            month TEXT NOT NULL,
            service TEXT NOT NULL,
            action TEXT NOT NULL,
            status_code INTEGER DEFAULT 200,
            tokens_in INTEGER DEFAULT 0,
            tokens_out INTEGER DEFAULT 0,
            total_tokens INTEGER DEFAULT 0,
            bytes_out INTEGER DEFAULT 0,
            note TEXT DEFAULT ''
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_day ON usage_events (day, service)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_month ON usage_events (month, service)")
    conn.commit()


def _use_sqlite(db_path: Path = DB_PATH) -> bool:
    if not db_path.parent.exists():
        return False
    return os.access(db_path.parent, os.W_OK)


def _record_event_sqlite(event: dict, db_path: Path = DB_PATH) -> None:
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        _ensure_usage_table(conn)
        conn.execute(
            """
            INSERT INTO usage_events (ts, day, month, service, action, status_code, tokens_in, tokens_out, total_tokens, bytes_out, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event["ts"],
                event["day"],
                event["month"],
                event["service"],
                event["action"],
                int(event.get("status_code") or 200),
                int(event.get("tokens_in") or 0),
                int(event.get("tokens_out") or 0),
                int(event.get("total_tokens") or 0),
                int(event.get("bytes_out") or 0),
                str(event.get("note") or "")[:240],
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _record_event_tmp(event: dict) -> None:
    with _LOCK:
        data: Dict[str, Any] = {"events": []}
        if TMP_METRICS_FILE.exists():
            try:
                with open(TMP_METRICS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {"events": []}
        events = data.get("events", [])
        events.append(event)
        # Keep `/tmp` log bounded to recent 2500 events
        if len(events) > 2500:
            events = events[-2500:]
        data["events"] = events
        with open(TMP_METRICS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)


def record_usage_event(
    service: str,
    action: str,
    status_code: int = 200,
    tokens_in: int = 0,
    tokens_out: int = 0,
    total_tokens: int = 0,
    bytes_out: int = 0,
    note: str = "",
    db_path: Path = DB_PATH,
) -> None:
    """Persist a single usage event to SQLite (or `/tmp` on serverless)."""
    now = datetime.now(timezone.utc)
    event = {
        "ts": now.isoformat(),
        "day": now.strftime("%Y-%m-%d"),
        "month": now.strftime("%Y-%m"),
        "service": service,
        "action": action,
        "status_code": int(status_code or 200),
        "tokens_in": int(tokens_in or 0),
        "tokens_out": int(tokens_out or 0),
        "total_tokens": int(total_tokens or (tokens_in + tokens_out)),
        "bytes_out": int(bytes_out or 0),
        "note": note,
    }
    try:
        if _use_sqlite(db_path):
            _record_event_sqlite(event, db_path=db_path)
        else:
            _record_event_tmp(event)
    except Exception:
        try:
            _record_event_tmp(event)
        except Exception:
            pass


def record_gemini_response(
    action: str,
    resp: Optional[requests.Response] = None,
    error: Optional[Exception] = None,
    db_path: Path = DB_PATH,
) -> None:
    """Extract Gemini `usageMetadata` and status code and log the usage event."""
    status_code = 0
    tokens_in = 0
    tokens_out = 0
    total_tokens = 0
    note = ""

    if resp is not None:
        status_code = int(resp.status_code)
        try:
            payload = resp.json()
            meta = payload.get("usageMetadata") or {}
            tokens_in = int(meta.get("promptTokenCount") or 0)
            tokens_out = int(meta.get("candidatesTokenCount") or 0)
            total_tokens = int(meta.get("totalTokenCount") or (tokens_in + tokens_out))
        except Exception:
            pass
    if error is not None:
        if status_code == 0 and getattr(error, "response", None) is not None:
            status_code = int(error.response.status_code)
        note = str(error)[:180]

    record_usage_event(
        service="gemini",
        action=action,
        status_code=status_code or (500 if error else 200),
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        total_tokens=total_tokens,
        note=note,
        db_path=db_path,
    )


def _maybe_send_webhook(alerts: List[Dict[str, Any]]) -> None:
    """Send optional webhook notification for warning/critical alerts with cooldown."""
    webhook_url = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return
    now = time.time()
    triggerable = [
        a for a in alerts
        if a.get("severity") in ("warning", "critical")
        and (now - _LAST_WEBHOOK_SENT.get(a["id"], 0)) >= WEBHOOK_COOLDOWN_SECONDS
    ]
    if not triggerable:
        return
    for a in triggerable:
        _LAST_WEBHOOK_SENT[a["id"]] = now
    text_lines = [f"[{a['severity'].upper()}] {a['title']}: {a['message']}" for a in triggerable]
    try:
        requests.post(
            webhook_url,
            json={"text": "ASEAN News Radar Budget/Limit Alert:\n" + "\n".join(text_lines), "alerts": triggerable},
            timeout=3,
        )
    except Exception:
        pass


def get_usage_report(db_path: Path = DB_PATH, trigger_webhook: bool = False) -> Dict[str, Any]:
    """Aggregate Gemini API + Vercel egress bandwidth metrics and evaluate budget/limit alerts."""
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    month = now.strftime("%Y-%m")
    limits = load_limits()

    gemini_stats = {
        "requests_today": 0,
        "requests_month": 0,
        "tokens_today": 0,
        "tokens_month": 0,
        "rate_limit_429_today": 0,
        "errors_today": 0,
        "by_action_today": {},
        "last_event_at": None,
    }
    vercel_stats = {
        "bytes_today": 0,
        "bytes_month": 0,
        "invocations_today": 0,
        "invocations_month": 0,
        "by_route_today": {},
        "snapshot_size_mb": round(SNAPSHOT_FILE.stat().st_size / (1024 * 1024), 2) if SNAPSHOT_FILE.exists() else 0.0,
    }

    rows: List[dict] = []
    if _use_sqlite(db_path) and db_path.exists():
        try:
            conn = sqlite3.connect(db_path, timeout=5)
            conn.row_factory = sqlite3.Row
            _ensure_usage_table(conn)
            cur = conn.execute(
                "SELECT ts, day, month, service, action, status_code, total_tokens, bytes_out FROM usage_events WHERE month = ?",
                (month,),
            )
            rows = [dict(r) for r in cur.fetchall()]
            conn.close()
        except Exception:
            rows = []
    elif TMP_METRICS_FILE.exists():
        try:
            with open(TMP_METRICS_FILE, "r", encoding="utf-8") as f:
                rows = [e for e in json.load(f).get("events", []) if e.get("month") == month]
        except Exception:
            rows = []

    for r in rows:
        svc = r.get("service")
        is_today = r.get("day") == today
        status = int(r.get("status_code") or 200)
        if svc == "gemini":
            gemini_stats["requests_month"] += 1
            gemini_stats["tokens_month"] += int(r.get("total_tokens") or 0)
            if not gemini_stats["last_event_at"] or (r.get("ts") or "") > gemini_stats["last_event_at"]:
                gemini_stats["last_event_at"] = r.get("ts")
            if is_today:
                gemini_stats["requests_today"] += 1
                gemini_stats["tokens_today"] += int(r.get("total_tokens") or 0)
                act = r.get("action") or "other"
                gemini_stats["by_action_today"][act] = gemini_stats["by_action_today"].get(act, 0) + 1
                if status == 429:
                    gemini_stats["rate_limit_429_today"] += 1
                elif status >= 400:
                    gemini_stats["errors_today"] += 1
        elif svc == "vercel":
            b_out = int(r.get("bytes_out") or 0)
            vercel_stats["bytes_month"] += b_out
            vercel_stats["invocations_month"] += 1
            if is_today:
                vercel_stats["bytes_today"] += b_out
                vercel_stats["invocations_today"] += 1
                rt = r.get("action") or "other"
                vercel_stats["by_route_today"][rt] = vercel_stats["by_route_today"].get(rt, 0) + b_out

    bw_mb_month = round(vercel_stats["bytes_month"] / (1024 * 1024), 3)
    bw_gb_month = round(bw_mb_month / 1024.0, 4)
    bw_mb_today = round(vercel_stats["bytes_today"] / (1024 * 1024), 3)

    vercel_stats["bandwidth_mb_month"] = bw_mb_month
    vercel_stats["bandwidth_gb_month"] = bw_gb_month
    vercel_stats["bandwidth_mb_today"] = bw_mb_today

    # Evaluate alerts
    alerts: List[Dict[str, Any]] = []

    def _pct(cur: float, lim: float) -> float:
        return round((cur / lim) * 100.0, 1) if lim > 0 else 0.0

    # 1. Gemini 429 Rate Limit alert
    if gemini_stats["rate_limit_429_today"] > 0:
        alerts.append({
            "id": "gemini_rate_limit_429",
            "service": "gemini",
            "severity": "critical",
            "title": "Gemini API Rate Limit Hit (429)",
            "message": f"{gemini_stats['rate_limit_429_today']} Gemini call(s) hit HTTP 429 today. Free fallback translator/scorer handled affected items automatically.",
            "current": gemini_stats["rate_limit_429_today"],
            "limit": 0,
            "pct": 100.0,
        })

    # 2. Gemini Daily Requests
    g_req_pct = _pct(gemini_stats["requests_today"], limits["gemini_daily_requests_limit"])
    if g_req_pct >= 100:
        alerts.append({
            "id": "gemini_daily_requests",
            "service": "gemini",
            "severity": "critical",
            "title": "Gemini Daily Request Limit Reached",
            "message": f"{gemini_stats['requests_today']} / {limits['gemini_daily_requests_limit']} requests used today ({g_req_pct}%).",
            "current": gemini_stats["requests_today"],
            "limit": limits["gemini_daily_requests_limit"],
            "pct": g_req_pct,
        })
    elif g_req_pct >= limits["gemini_warn_pct"]:
        alerts.append({
            "id": "gemini_daily_requests",
            "service": "gemini",
            "severity": "warning",
            "title": "Approaching Gemini Daily Request Limit",
            "message": f"{gemini_stats['requests_today']} / {limits['gemini_daily_requests_limit']} requests used today ({g_req_pct}%).",
            "current": gemini_stats["requests_today"],
            "limit": limits["gemini_daily_requests_limit"],
            "pct": g_req_pct,
        })

    # 3. Gemini Daily Tokens
    g_tok_pct = _pct(gemini_stats["tokens_today"], limits["gemini_daily_tokens_limit"])
    if g_tok_pct >= 100:
        alerts.append({
            "id": "gemini_daily_tokens",
            "service": "gemini",
            "severity": "critical",
            "title": "Gemini Daily Token Budget Exceeded",
            "message": f"{gemini_stats['tokens_today']:,} / {limits['gemini_daily_tokens_limit']:,} tokens used today ({g_tok_pct}%).",
            "current": gemini_stats["tokens_today"],
            "limit": limits["gemini_daily_tokens_limit"],
            "pct": g_tok_pct,
        })
    elif g_tok_pct >= limits["gemini_warn_pct"]:
        alerts.append({
            "id": "gemini_daily_tokens",
            "service": "gemini",
            "severity": "warning",
            "title": "Approaching Gemini Daily Token Budget",
            "message": f"{gemini_stats['tokens_today']:,} / {limits['gemini_daily_tokens_limit']:,} tokens used today ({g_tok_pct}%).",
            "current": gemini_stats["tokens_today"],
            "limit": limits["gemini_daily_tokens_limit"],
            "pct": g_tok_pct,
        })

    # 4. Vercel Monthly Bandwidth
    v_bw_pct = _pct(bw_gb_month, limits["vercel_monthly_bandwidth_gb"])
    if v_bw_pct >= 100:
        alerts.append({
            "id": "vercel_monthly_bandwidth",
            "service": "vercel",
            "severity": "critical",
            "title": "Vercel Monthly Bandwidth Limit Exceeded",
            "message": f"{bw_gb_month:.2f} GB / {limits['vercel_monthly_bandwidth_gb']:.0f} GB transferred this month ({v_bw_pct}%).",
            "current": bw_gb_month,
            "limit": limits["vercel_monthly_bandwidth_gb"],
            "pct": v_bw_pct,
        })
    elif v_bw_pct >= limits["vercel_warn_pct"]:
        alerts.append({
            "id": "vercel_monthly_bandwidth",
            "service": "vercel",
            "severity": "warning",
            "title": "Approaching Vercel Monthly Bandwidth Limit",
            "message": f"{bw_gb_month:.2f} GB / {limits['vercel_monthly_bandwidth_gb']:.0f} GB transferred this month ({v_bw_pct}%).",
            "current": bw_gb_month,
            "limit": limits["vercel_monthly_bandwidth_gb"],
            "pct": v_bw_pct,
        })

    # 5. Vercel Daily Invocations
    v_inv_pct = _pct(vercel_stats["invocations_today"], limits["vercel_daily_invocations_limit"])
    if v_inv_pct >= limits["vercel_warn_pct"]:
        alerts.append({
            "id": "vercel_daily_invocations",
            "service": "vercel",
            "severity": "critical" if v_inv_pct >= 100 else "warning",
            "title": "High Daily App Invocations",
            "message": f"{vercel_stats['invocations_today']} / {limits['vercel_daily_invocations_limit']} requests handled today ({v_inv_pct}%).",
            "current": vercel_stats["invocations_today"],
            "limit": limits["vercel_daily_invocations_limit"],
            "pct": v_inv_pct,
        })

    if trigger_webhook and alerts:
        _maybe_send_webhook(alerts)

    severities = {a["severity"] for a in alerts}
    overall_status = "critical" if "critical" in severities else ("warning" if "warning" in severities else "ok")

    return {
        "overall_status": overall_status,
        "generated_at": now.isoformat(),
        "gemini": gemini_stats,
        "vercel": vercel_stats,
        "limits": limits,
        "percentages": {
            "gemini_requests_pct": g_req_pct,
            "gemini_tokens_pct": g_tok_pct,
            "vercel_bandwidth_pct": v_bw_pct,
            "vercel_invocations_pct": v_inv_pct,
        },
        "alerts": alerts,
        "webhook_configured": bool(os.getenv("ALERT_WEBHOOK_URL", "").strip()),
    }
