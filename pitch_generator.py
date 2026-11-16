"""
Phase 5A: ASEAN Cross-Border News Radar — Concise (<200 Words) Cluster Pitch Composer
=====================================================================================
Generates a concise, <= 200-word cross-border story pitch email from a multi-country
story cluster, combining:
  1. Short News Summary (across the connected ASEAN markets)
  2. Why It Has Cross-Border Significance (for The Business Times readers)
  3. Suggested Story Angles (informed by broader web search & BT coverage check)
  4. Related Stories' Links (direct URLs to each story in the cluster)
"""

import json
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote_plus

import feedparser
import requests

from article_reader import get_or_fetch_full_article
from collect import DB_PATH, USER_AGENT, clean_html_text, init_db
from translate import GEMINI_ENDPOINT, get_gemini_api_key
from usage_monitor import record_gemini_response

CORRESPONDENT_DIRECTORY: Dict[str, str] = {
    "VN": "Vietnam Desk (vn-desk@businesstimes.com.sg)",
    "MY": "Malaysia Desk (kl-bureau@businesstimes.com.sg)",
    "ID": "Indonesia Desk (jakarta-bureau@businesstimes.com.sg)",
    "PH": "Philippines Desk (manila-bureau@businesstimes.com.sg)",
    "SG": "Singapore ASEAN Desk (asean-editor@businesstimes.com.sg)",
    "TH": "Thailand Desk (bangkok-bureau@businesstimes.com.sg)",
}


def build_topic_search_query(title_en: str, category: str) -> str:
    """Extract key nouns/entities from an English headline to form a clean web search query."""
    cleaned = re.sub(r" - [A-Za-z0-9 .]+$", "", title_en or "")
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    stop = {
        "the", "and", "for", "with", "that", "this", "from", "into", "over", "after",
        "before", "about", "what", "why", "how", "are", "was", "were", "will", "has",
        "have", "had", "says", "said", "new", "more", "than", "first", "video", "news",
    }
    tokens = [w for w in cleaned.split() if len(w) > 2 and w.lower() not in stop]
    core = " ".join(tokens[:7])
    if "asean" not in core.lower() and "southeast asia" not in core.lower():
        core = f"{core} ASEAN"
    return core.strip()


def search_live_web_context(query: str, max_results: int = 5) -> List[Dict[str, str]]:
    """Run a live internet search on the cluster topic for broader context."""
    url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-SG&gl=SG&ceid=SG:en"
    results: List[Dict[str, str]] = []
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10)
        if resp.status_code != 200:
            return results
        parsed = feedparser.parse(resp.content)
        for item in parsed.entries[:max_results]:
            title = clean_html_text(item.get("title", ""))
            desc = clean_html_text(item.get("summary") or item.get("description") or "")
            link = (item.get("link") or "").strip()
            pub_date = (item.get("published") or "").strip()
            source_obj = item.get("source")
            source = (
                clean_html_text(source_obj.get("title", ""))
                if isinstance(source_obj, dict)
                else "Web Source"
            )
            if title:
                results.append(
                    {
                        "title": title,
                        "snippet": desc if desc.lower() != title.lower() else "",
                        "source": source or "Web Source",
                        "pub_date": pub_date,
                        "link": link,
                    }
                )
    except Exception:
        pass
    return results


def search_live_bt_coverage(query: str, max_results: int = 3) -> List[Dict[str, str]]:
    """Search `site:businesstimes.com.sg` for prior BT coverage."""
    short_terms = " ".join(query.replace("ASEAN", "").split()[:4]).strip()
    bt_query = f"site:businesstimes.com.sg {short_terms}"
    return search_live_web_context(bt_query, max_results=max_results)


def generate_pitch_with_gemini(
    cluster_articles: List[dict],
    live_web_results: List[Dict[str, str]],
    bt_coverage_results: List[Dict[str, str]],
    affected_countries: List[str],
    api_key: str,
) -> Optional[dict]:
    """
    Call Gemini 3.8 Flash to draft a crisp, <= 200-word pitch email with:
      1. Short News Summary
      2. Cross-Border Significance
      3. Suggested Story Angles
      4. Related Stories' Links
    """
    stories_payload = [
        {
            "country": a["country"],
            "source": a["source_name"],
            "headline": a.get("title_en") or a["title"],
            "key_points": (a.get("full_text_en") or a.get("summary_en") or "")[:600],
            "link": a["link"],
        }
        for a in cluster_articles
    ]

    prompt = (
        "You are the ASEAN Regional Editor at The Business Times (Singapore). "
        "Write a concise cross-border story pitch email to regional colleagues based on the cluster of stories and web context below.\n"
        "STRICT LENGTH RULE: The email body (excluding URLs at the bottom) MUST be under 220 words.\n"
        "Include these exact 4 short sections in `email_body`:\n"
        "1. News Summary (2 sentences summarizing what happened across the connected countries)\n"
        "2. Cross-Border Significance (1-2 sentences on why it matters across borders and for Singapore/BT readers)\n"
        "3. Suggested Feature & Analytical Angles for The Business Times (3 to 4 distinct bullet points pitching deep-dive feature, analytical, winners-vs-losers, or corporate strategy angles enriched by the broader web context and BT coverage gap)\n"
        "4. Related Stories Links (bulleted list of the source headlines and their URLs)\n\n"
        "Return strict JSON: {\"subject\": \"...\", \"email_body\": \"...\"}\n\n"
        f"Connected Markets: {json.dumps(affected_countries)}\n"
        f"Cluster Stories: {json.dumps(stories_payload, ensure_ascii=False)}\n"
        f"Broader Web Context: {json.dumps(live_web_results[:3], ensure_ascii=False)}\n"
        f"Prior BT Coverage: {json.dumps(bt_coverage_results[:2], ensure_ascii=False)}"
    )

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }

    resp = None
    try:
        resp = requests.post(
            GEMINI_ENDPOINT,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
                "User-Agent": USER_AGENT,
            },
            json=body,
            timeout=18,
        )
        resp.raise_for_status()
        record_gemini_response("pitch", resp=resp)
        raw_text = (
            resp.json()
            .get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "{}")
        )
        parsed = json.loads(raw_text)
        if parsed.get("email_body"):
            return parsed
    except Exception as exc:
        record_gemini_response("pitch", resp=resp, error=exc)
    return None


def build_concise_fallback_pitch(
    cluster_articles: List[dict],
    live_web_results: List[Dict[str, str]],
    bt_coverage_results: List[Dict[str, str]],
    affected_countries: List[str],
) -> dict:
    """
    Build a crisp, <= 200-word pitch email containing:
      - Short News Summary
      - Cross-Border Significance
      - Suggested Angles (with broader web insight + BT check)
      - Related Stories' Links
    """
    lead = cluster_articles[0]
    title_en = re.sub(r" - [A-Za-z0-9 .]+$", "", lead.get("title_en") or lead["title"]).strip()
    category = lead.get("ai_topic_category") or "Regional Business"
    markets_str = "/".join(affected_countries)
    subject = f"Pitch [{markets_str}]: {title_en[:70]}"

    # 1. Short News Summary (2 sentences across cluster stories)
    other_headlines = [
        f"{a['country']}'s {a['source_name']} reports \"{re.sub(r' - [A-Za-z0-9 .]+$', '', a.get('title_en') or a['title'])}\""
        for a in cluster_articles[1:3]
    ]
    summary_sentence_1 = f"{lead['country']}'s {lead['source_name']} reports on {title_en}."
    summary_sentence_2 = (
        f"In parallel, {'; and '.join(other_headlines)}."
        if other_headlines
        else "Regional outlets across ASEAN are tracking similar policy and market shifts."
    )

    # 2. Cross-Border Significance
    why_raw = re.sub(
        r"\s*\(?(cosine\s+sim|semantic\s+similarity|sim)\s*=\s*[0-9.]+\)?",
        "",
        lead.get("why_it_matters") or "",
        flags=re.I,
    )
    why_clean = why_raw.split(" — connects with")[0].strip().rstrip(".")
    significance = (
        f"{why_clean}. This connects policy, capital flows, and supply-chain decisions across {', '.join(affected_countries)} with direct relevance to Singapore investors."
    )

    # 3. Suggested Feature & Analytical Angles (3–4 tailored deep-dive angles)
    markets_list = ", ".join(affected_countries[:4])
    title_low = title_en.lower()

    if "mineral" in title_low or "nickel" in title_low or "supply chain" in title_low:
        angles = [
            f"Analytical Deep-Dive (From Raw Ore to EV Hub): Can {markets_list} genuinely move up the critical minerals refining and battery value chain, or do power grids, ESG standards, and processing tech remain bottlenecks?",
            f"Corporate & Capital Winners vs. Losers: Map which regional miners, smelters, and Singapore-based commodity traders/financiers stand to gain most from harmonized ASEAN mineral rules.",
            f"Geopolitical Feature (Navigating US-China Supply Chains): How ASEAN resource holders ({', '.join([c for c in affected_countries if c != 'SG'][:3])}) are balancing Chinese processing dominance against Western off-take partnerships.",
            f"Policy vs. Reality Check: Compare Indonesia's resource nationalism (export bans & hilirisasi) with the Philippines' new investment push — are ASEAN members partners or competitors for the same downstream FDI?",
        ]
    elif "digital economy" in title_low or "defa" in title_low or "e-commerce" in title_low:
        angles = [
            f"Analytical Feature (Inside ASEAN's $2T Digital Pact): Beyond the summit signing, which cross-border friction points (data localization, customs, QR/FX settlement) will DEFA actually solve first for businesses in {markets_list}?",
            f"Winners & Losers in Regional Tech: How big regional platforms (Grab, Sea, TikTok Shop) vs. local MSMEs in {', '.join([c for c in affected_countries if c != 'SG'][:3])} are positioning for unified digital trade rules.",
            f"Singapore Hub Angle: What ASEAN digital trade harmonization means for Singapore-based fintechs, cloud/data-centre operators, and cross-border payment rails.",
            f"Regulatory Deep-Dive: Compare readiness gaps across {', '.join([c for c in affected_countries if c != 'SG'][:3])} before the pact enters into force in 180 days.",
        ]
    elif "nvidia" in title_low or "ai" in title_low or "gpu" in title_low or "megaspeed" in title_low:
        angles = [
            f"Investigative / Analytical Feature: How tightening scrutiny over AI chip flows and GPU supply chains is reshaping data-centre investments across {markets_list}.",
            f"Market Analysis (AI Boom or Valuation Bubble?): Assess how institutional investors and sovereign funds in Singapore and ASEAN are hedging concentration risk in global AI hardware.",
            f"Regulatory & Compliance Angle: Compare how authorities in {', '.join([c for c in affected_countries if c != 'SG'][:3])} and Singapore are policing transshipment and export-control compliance.",
            f"Enterprise Adoption Feature: How ASEAN conglomerates and banks are balancing AI infrastructure spending against near-term ROI pressures.",
        ]
    elif "currenc" in title_low or "ringgit" in title_low or "rupiah" in title_low or "bank" in title_low:
        angles = [
            f"Analytical Feature (ASEAN's Local-Currency Push): How central bank local-currency settlement across {markets_list} is changing corporate treasury and FX hedging costs.",
            f"Banking & Fintech Deep-Dive: Which regional banks and cross-border payment players in Singapore and {', '.join([c for c in affected_countries if c != 'SG'][:3])} are capturing volume from intra-ASEAN trade?",
            f"Macro Comparison: Weigh the limits of de-dollarisation in Southeast Asia when commodity pricing and sovereign debt remain USD-denominated.",
        ]
    else:
        bt_context = (
            f" (advancing beyond recent BT coverage: \"{re.sub(r' - [A-Za-z0-9 .]+$', '', bt_coverage_results[0]['title'])[:50]}\")"
            if bt_coverage_results
            else ""
        )
        angles = [
            f"Analytical Feature (The Big Picture): Unpack the structural drivers behind this {category.lower()} shift across {markets_list} and what it signals for regional integration{bt_context}.",
            f"Corporate Winners & Losers: Identify which domestic champions in {', '.join([c for c in affected_countries if c != 'SG'][:3])} and Singapore-listed peers have the highest revenue or capex exposure.",
            f"Comparative Policy Analysis: Contrast how regulators in {', '.join([c for c in affected_countries if c != 'SG'][:3])} are executing on this policy versus industry expectations on the ground.",
            f"Singapore Capital & Trade Angle: Examine the spillover for Singapore banks, regional headquarters, and institutional investors financing ASEAN {category.lower()}.",
        ]

    angles_block = "\n".join(f"• {ang}" for ang in angles[:4])

    # 4. Related Stories' Links
    links_lines = [
        f"• [{a['country']} — {a['source_name']}] {re.sub(r' - [A-Za-z0-9 .]+$', '', a.get('title_en') or a['title'])}\n  {a['link']}"
        for a in cluster_articles
    ]
    if live_web_results:
        w0 = live_web_results[0]
        links_lines.append(f"• [Web Background — {w0['source']}] {w0['title']}\n  {w0['link']}")

    email_body = (
        f"Hi team,\n\n"
        f"NEWS SUMMARY\n"
        f"{summary_sentence_1} {summary_sentence_2}\n\n"
        f"CROSS-BORDER SIGNIFICANCE\n"
        f"{significance}\n\n"
        f"SUGGESTED FEATURE & ANALYTICAL ANGLES FOR THE BUSINESS TIMES\n"
        f"{angles_block}\n\n"
        f"RELATED STORIES & LINKS\n"
        + "\n".join(links_lines)
        + "\n\nBest,\nASEAN Desk"
    )

    return {
        "subject": subject,
        "email_body": email_body,
    }


def generate_editorial_pitch(
    article_id: Optional[str] = None,
    cluster_id: Optional[str] = None,
    db_path: Path = DB_PATH,
) -> dict:
    """Generate a concise (<200 words) cross-border pitch email from a story cluster."""
    conn = init_db(db_path)
    conn.row_factory = sqlite3.Row

    member_ids: List[str] = []
    if not cluster_id and article_id:
        art_cluster_row = conn.execute(
            "SELECT cluster_id FROM articles WHERE id = ?", (article_id,)
        ).fetchone()
        if art_cluster_row and art_cluster_row["cluster_id"]:
            cluster_id = art_cluster_row["cluster_id"]

    if cluster_id:
        cluster_row = conn.execute(
            "SELECT * FROM story_clusters WHERE cluster_id = ?", (cluster_id,)
        ).fetchone()
        if cluster_row:
            member_ids = json.loads(cluster_row["article_ids"] or "[]")

    if article_id and article_id not in member_ids:
        member_ids.insert(0, article_id)

    conn.close()

    if not member_ids:
        raise ValueError("No valid cluster_id supplied for pitch generation.")

    cluster_articles: List[dict] = []
    for mid in member_ids[:4]:
        art = get_or_fetch_full_article(mid, db_path=db_path)
        if art:
            cluster_articles.append(art)

    if not cluster_articles:
        raise ValueError("Could not load cluster articles from database.")

    lead_article = cluster_articles[0]

    try:
        affected = json.loads(lead_article.get("affected_countries") or "[]")
    except Exception:
        affected = [lead_article["country"]]
    for r in cluster_articles[1:]:
        if r["country"] not in affected:
            affected.append(r["country"])
    if "SG" not in affected:
        affected.append("SG")

    recipients = [
        CORRESPONDENT_DIRECTORY.get(c, f"{c} Desk") for c in affected if c in CORRESPONDENT_DIRECTORY
    ]

    search_query = build_topic_search_query(
        lead_article.get("title_en") or lead_article["title"],
        lead_article.get("ai_topic_category") or "",
    )
    live_web_results = search_live_web_context(search_query, max_results=5)
    bt_coverage_results = search_live_bt_coverage(search_query, max_results=3)

    api_key = get_gemini_api_key()
    pitch_data = None
    if api_key:
        pitch_data = generate_pitch_with_gemini(
            cluster_articles=cluster_articles,
            live_web_results=live_web_results,
            bt_coverage_results=bt_coverage_results,
            affected_countries=affected,
            api_key=api_key,
        )

    if not pitch_data or not pitch_data.get("email_body"):
        pitch_data = build_concise_fallback_pitch(
            cluster_articles=cluster_articles,
            live_web_results=live_web_results,
            bt_coverage_results=bt_coverage_results,
            affected_countries=affected,
        )

    pitch_data["recipients"] = recipients
    pitch_data["affected_countries"] = affected
    pitch_data["live_web_sources"] = live_web_results
    pitch_data["bt_prior_sources"] = bt_coverage_results
    pitch_data["lead_article"] = {
        "id": lead_article["id"],
        "country": lead_article["country"],
        "source_name": lead_article["source_name"],
        "title_en": lead_article.get("title_en") or lead_article["title"],
        "link": lead_article["link"],
    }
    pitch_data["related_articles_used"] = [
        {
            "id": r["id"],
            "country": r["country"],
            "source_name": r["source_name"],
            "title_en": r.get("title_en") or r["title"],
            "link": r["link"],
        }
        for r in cluster_articles[1:]
    ]
    return pitch_data
