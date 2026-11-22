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
import os
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote_plus

import feedparser
import requests

from article_reader import BROWSER_HEADERS, get_or_fetch_full_article
from collect import DB_PATH, USER_AGENT, clean_html_text, init_db
from translate import GEMINI_ENDPOINT, get_gemini_api_key
from usage_monitor import record_gemini_response, record_usage_event

CORRESPONDENT_DIRECTORY: Dict[str, str] = {
    "MY": "Malaysia Correspondent (aileng@sph.com.sg; roamwithbee@gmail.com)",
    "ID": "Indonesia Correspondent (saeval@sph.com.sg)",
    "TH": "Thailand Correspondent (rxgoh@sph.com.sg; yrenald@sph.com.sg)",
    "VN": "Vietnam Correspondent (jtran@sph.com.sg)",
    "PH": "The Philippines Correspondent (ranosa.rachel@gmail.com)",
}
EDITORS_EMAIL = "Editors (btglobal@sph.com.sg)"
FULL_TEAM_EMAIL = "Full Team (btg-news-usrgrp@sph.com.sg)"
ALL_ASEAN_MARKETS = {"VN", "MY", "ID", "PH", "TH"}


def build_recommended_recipients(affected_countries: List[str]) -> List[str]:
    """Always suggest Editors; add Full Team if all 5 markets are affected; add matching country correspondents."""
    affected_set = {str(c).upper() for c in (affected_countries or [])}
    recipients: List[str] = [EDITORS_EMAIL]
    if ALL_ASEAN_MARKETS.issubset(affected_set):
        recipients.append(FULL_TEAM_EMAIL)
    for code in ("MY", "ID", "TH", "VN", "PH"):
        if code in affected_set and code in CORRESPONDENT_DIRECTORY:
            recipients.append(CORRESPONDENT_DIRECTORY[code])
    return recipients


def select_broadest_cluster_article(cluster_articles: List[dict]) -> dict:
    """Pick the broadest regional article in a multi-country cluster (avoiding partial-country headlines)."""
    if len(cluster_articles) <= 1:
        return cluster_articles[0]
    cluster_countries = {a["country"] for a in cluster_articles}
    if len(cluster_countries) < 2:
        return cluster_articles[0]

    def _scope_score(art: dict) -> tuple:
        hl = re.sub(r"\s+[-|]\s+[^-|]{2,45}$", "", art.get("title_en") or art.get("title") or "").lower()
        broad = 1 if any(w in hl for w in ("asean", "southeast asia", "south-east asia", "regional", "four ", "five ")) else 0
        named = sum(1 for w in ("singapore", "malaysia", "thailand", "vietnam", "indonesia", "philippines") if w in hl)
        narrow_pen = -1 if (len(cluster_countries) >= 3 and 1 <= named < len(cluster_countries)) else 0
        return (broad + narrow_pen, -abs(len(hl) - 75))

    return max(cluster_articles, key=_scope_score)


def build_topic_search_query(title_en: str, category: str) -> str:
    """Extract key nouns/entities from an English headline to form a clean web search query."""
    cleaned = re.sub(r" - [A-Za-z0-9 .]+$", "", title_en or "")
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    stop = {
        "the", "and", "for", "with", "that", "this", "from", "into", "over", "after",
        "before", "about", "what", "why", "how", "are", "was", "were", "will", "has",
        "have", "had", "says", "said", "new", "more", "than", "first", "video", "news",
        "set", "hit", "get", "puts", "put",
    }
    keep_short = {"us", "ai", "ev", "eu", "uk", "fx", "5g"}
    tokens = [w for w in cleaned.split() if (len(w) > 2 or w.lower() in keep_short) and w.lower() not in stop]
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


def fetch_root_news_fact_online(query: str, max_items: int = 5) -> List[str]:
    """
    Query Bing News RSS for the cluster topic to retrieve clean 1-2 sentence factual
    wire excerpts identifying the root news event (dates, numbers, full country scope).
    """
    if not query.strip():
        return []
    queries = [query.strip()]
    # Add a broader countries-focused query if the primary query is narrow or mentions ASEAN/regional
    q_no_asean = re.sub(r"\b(asean|regional|economies)\b", "", query, flags=re.I).strip()
    q_no_asean = re.sub(r"\s+", " ", q_no_asean)
    if q_no_asean:
        queries.append(f"{q_no_asean} countries")

    excerpts: List[str] = []
    for q in queries:
        url = f"https://www.bing.com/news/search?q={quote_plus(q)}&format=rss"
        try:
            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=(3, 4))
            if resp.status_code != 200:
                continue
            parsed = feedparser.parse(resp.content)
            for entry in parsed.entries[:max_items]:
                desc = clean_html_text(entry.get("summary") or entry.get("description") or "")
                desc = re.sub(r"\s*Read more at [A-Za-z0-9 .]+$", "", desc).strip()
                if len(desc) >= 45 and desc not in excerpts:
                    excerpts.append(desc)
        except Exception:
            continue
        if len(excerpts) >= max_items:
            break
    return excerpts[:max_items]


def get_openai_api_key() -> Optional[str]:
    """Retrieve OPENAI_API_KEY or free GROQ_API_KEY from environment without exposing it."""
    for env_name in ("OPENAI_API_KEY", "GROQ_API_KEY"):
        key = os.getenv(env_name, "").strip()
        if key and not key.startswith("your_"):
            return key
    return None


def build_pitch_prompt(
    cluster_articles: List[dict],
    live_web_results: List[Dict[str, str]],
    bt_coverage_results: List[Dict[str, str]],
    affected_countries: List[str],
    root_online_facts: Optional[List[str]] = None,
) -> str:
    """Build shared structured editorial prompt for OpenAI and Gemini pitch generation."""
    stories_payload = [
        {
            "publisher_country": a["country"],
            "publication": a["source_name"],
            "headline": a.get("title_en") or a["title"],
            "full_body_facts": (a.get("full_text_en") or a.get("summary_en") or "")[:1200],
            "link": a["link"],
        }
        for a in cluster_articles
    ]

    return (
        "You are the ASEAN Regional Editor at The Business Times (Singapore). "
        "Write a concise cross-border pitch email to regional colleagues based strictly on the verified facts below.\n"
        "STRICT LENGTH RULE: The email body (excluding URLs at the bottom) MUST be under 280 words.\n"
        "STRICT FACT-CHECK RULE: `publisher_country` and `Coverage Footprint` ONLY indicate where the newspapers are based — NEVER assume the event, investors, regulators, or reactions took place in those countries unless that country's name is explicitly written inside the headline, `Root News Online Facts`, or `full_body_facts`! If a VN/TH/MY/ID/PH outlet reports on a US or global story (e.g. Anthropic IPO), NEVER write 'in Vietnam', 'Vietnamese investors', or 'funds in Thailand' unless explicitly stated in the text. Never invent facts, numbers, or country attributions not present in the sources.\n"
        "EDITORIAL FOCUS RULE: Every angle MUST focus on The Business Times' ASEAN sweet spot — connecting multiple ASEAN countries (e.g. comparing or linking 2–4 specific ASEAN markets such as VN, MY, ID, PH, TH, SG rather than a single country). Frame significance for ASEAN businesses and investors in general (do NOT narrow it only to Singapore investors).\n"
        "Include these exact 5 uppercase section headers in `email_body`:\n"
        "NEWS SUMMARY\n"
        "(Read `Root News Online Facts` AND ALL `Cluster Stories` headlines and `full_body_facts`. Start Sentence 1 with the root news event—including exact verified dates, numbers, and affected countries—then add 1–2 crisp factual sentences on verified reactions, claims, market moves, or policy impacts explicitly stated in the sources. Never confuse `publisher_country` with the actor country, and never mention newspaper names inside NEWS SUMMARY.)\n\n"
        "CROSS-BORDER SIGNIFICANCE\n"
        "(1–2 sentences on why it matters across those ASEAN markets for regional businesses and investors)\n\n"
        "SUGGESTED ASEAN ANGLES & MULTIMEDIA IDEAS FOR THE BUSINESS TIMES\n"
        "(4 distinct, story-specific bullet points starting with `• ` connecting 2–4 ASEAN markets. Every angle MUST state a clear editorial thesis/question and concrete story idea — NEVER write generic filler:\n"
        " - Multi-Country BT Feature/Analysis (sharp thesis/tension + specific ASEAN companies, policy, or sector impact)\n"
        " - Special Project Blueprint (ONE crisp, story-specific line only — naming the exact interactive format [Scrollytelling Map / Interactive Scorecard / Policy Impact Matrix], the specific topic/entities, 3–4 ASEAN countries, and the core regional takeaway)\n"
        " - Short Video / Reel (60–90s story-specific explainer with a clear narrative hook across those ASEAN markets)\n"
        " - Social Media Visual / Carousel (specific chart/graphic idea naming the exact metrics/comparison across those ASEAN countries))\n\n"
        "BUSINESS TIMES COVERAGE CHECK\n"
        "(State clearly in 1 line whether The Business Times has already covered this story based strictly on `Prior BT Coverage`: if `Prior BT Coverage` has results, write `• Prior BT coverage found: [Headline](URL)` for up to 2 results; if `Prior BT Coverage` is empty `[]`, write `Not yet covered by The Business Times in recent web results — fresh cross-border angle.` Never invent BT articles.)\n\n"
        "RELATED STORIES & LINKS\n"
        "(Bulleted list showing country code and publication name, embedding each URL into its title text as Markdown: `• [Country Code-Publication] [Headline](URL)`)\n\n"
        "Return strict JSON: {\"subject\": \"Pitch [Country/Codes]: <broad regional topic title>\", \"email_body\": \"...\"}\n\n"
        f"Coverage Footprint (where the newspapers are based): {json.dumps(affected_countries)}\n"
        f"Root News Online Facts: {json.dumps((root_online_facts or [])[:6], ensure_ascii=False)}\n"
        f"Cluster Stories: {json.dumps(stories_payload, ensure_ascii=False)}\n"
        f"Broader Web Context: {json.dumps(live_web_results[:3], ensure_ascii=False)}\n"
        f"Prior BT Coverage: {json.dumps(bt_coverage_results[:2], ensure_ascii=False)}"
    )


def generate_pitch_with_openai(
    cluster_articles: List[dict],
    live_web_results: List[Dict[str, str]],
    bt_coverage_results: List[Dict[str, str]],
    affected_countries: List[str],
    api_key: str,
    root_online_facts: Optional[List[str]] = None,
) -> Optional[dict]:
    """Call OpenAI-compatible Chat Completions (OpenAI, Groq free tier, GitHub Models, or OpenRouter) to synthesize the pitch."""
    using_groq = bool(os.getenv("GROQ_API_KEY", "").strip() and not os.getenv("OPENAI_API_KEY", "").strip())
    default_url = "https://api.groq.com/openai/v1/chat/completions" if using_groq else "https://api.openai.com/v1/chat/completions"
    default_model = "openai/gpt-oss-120b" if using_groq else "gpt-4o-mini"
    endpoint = os.getenv("OPENAI_BASE_URL", "").strip() or default_url
    model = os.getenv("OPENAI_PITCH_MODEL", "").strip() or default_model
    service_tag = "groq" if "groq.com" in endpoint else "openai"
    prompt = build_pitch_prompt(
        cluster_articles=cluster_articles,
        live_web_results=live_web_results,
        bt_coverage_results=bt_coverage_results,
        affected_countries=affected_countries,
        root_online_facts=root_online_facts,
    )
    body = {
        "model": model,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "You are an expert ASEAN business news editor. Return only valid JSON."},
            {"role": "user", "content": prompt},
        ],
    }
    for use_json_mode in (True, False):
        req_body = dict(body)
        if not use_json_mode:
            req_body.pop("response_format", None)
        resp = None
        try:
            resp = requests.post(
                endpoint,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": USER_AGENT,
                },
                json=req_body,
                timeout=18,
            )
            if resp.status_code == 400 and use_json_mode:
                continue
            resp.raise_for_status()
            data = resp.json()
            usage = data.get("usage") or {}
            record_usage_event(
                service=service_tag,
                action="pitch",
                status_code=resp.status_code,
                tokens_in=int(usage.get("prompt_tokens") or 0),
                tokens_out=int(usage.get("completion_tokens") or 0),
                total_tokens=int(usage.get("total_tokens") or 0),
            )
            raw_text = (data.get("choices", [{}])[0].get("message", {}) or {}).get("content", "{}")
            m_json = re.search(r"\{.*\}", raw_text, re.S)
            parsed = json.loads(m_json.group(0) if m_json else raw_text)
            if parsed.get("email_body"):
                return parsed
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", 500) if resp is None else resp.status_code
            record_usage_event(service=service_tag, action="pitch", status_code=status, note=str(exc)[:180])
            if not (status == 400 and use_json_mode):
                break
    return None


def generate_pitch_with_gemini(
    cluster_articles: List[dict],
    live_web_results: List[Dict[str, str]],
    bt_coverage_results: List[Dict[str, str]],
    affected_countries: List[str],
    api_key: str,
    root_online_facts: Optional[List[str]] = None,
) -> Optional[dict]:
    """
    Call Gemini Flash to draft a crisp pitch email when OpenAI is not configured.
    """
    prompt = build_pitch_prompt(
        cluster_articles=cluster_articles,
        live_web_results=live_web_results,
        bt_coverage_results=bt_coverage_results,
        affected_countries=affected_countries,
        root_online_facts=root_online_facts,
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
    root_online_facts: Optional[List[str]] = None,
) -> dict:
    """
    Build a crisp, <= 200-word pitch email containing:
      - Short News Summary
      - Cross-Border Significance
      - Suggested Angles (with broader web insight + BT check)
      - Related Stories' Links
    """
    lead = select_broadest_cluster_article(cluster_articles)
    title_en = re.sub(r"\s+[-|]\s+[^-|]{2,45}$", "", lead.get("title_en") or lead["title"]).strip()
    category = lead.get("ai_topic_category") or "Regional Business"
    markets_str = "/".join(affected_countries)
    short_title = title_en if len(title_en) <= 82 else title_en[:80].rsplit(" ", 1)[0].rstrip(" ,;:-")
    subject = f"Pitch [{markets_str}]: {short_title}"

    # 1. Fact-Based Multi-Article News Summary (2–3 sentences synthesizing what happened + what is discussed)
    def _clean_hl(art: dict) -> str:
        t = (art.get("title_en") or art["title"] or "").strip()
        while True:
            nt = re.sub(r"\s+[-|]\s+[^-|]{2,45}$", "", t).strip()
            if nt == t:
                break
            t = nt
        t = re.sub(r"^(ASEAN-\d+|ASEAN\s+202\d|ASEAN\s+Summit(\s+Day\s+\d+)?|Video|DFA)\s*:\s*", "", t, flags=re.I).strip()
        return t.rstrip(".")

    def _is_redundant(a_text: str, b_text: str) -> bool:
        wa = set(re.findall(r"[a-z0-9]{2,}", a_text.lower()))
        wb = set(re.findall(r"[a-z0-9]{2,}", b_text.lower()))
        if not wa or not wb:
            return True
        overlap = len(wa & wb) / max(1, min(len(wa), len(wb)))
        novel_words = wb - wa - {"the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "will", "has", "have", "had"}
        if len(novel_words) >= 5 and overlap < 0.72:
            return False
        return overlap >= 0.35

    def _clean_body_block(raw_text: str, own_hl: str = "") -> str:
        if not raw_text:
            return ""
        cleaned_lines = []
        for ln in raw_text.splitlines():
            ln_clean = re.sub(r"^[•\-\*]\s*", "", ln.strip())
            if not ln_clean:
                continue
            if re.match(r"^(KEY\s+|Cross-Border Significance:|Key Headline:|Original Headline:|Source:|Markets:|Topic:)", ln_clean, flags=re.I):
                continue
            if "— connects with" in ln_clean:
                continue
            ln_clean = re.sub(r"^(?:Story\s+Summary|Additional\s+Details?|Context|Key\s+Point|Summary|Details?)\s*:\s*", "", ln_clean, flags=re.I).strip()
            ln_clean = re.sub(r"^(?:©\s*[A-Za-z0-9 .&]+\s*)+", "", ln_clean).strip()
            ln_clean = re.sub(r"^(?:Story\s+Summary|Additional\s+Details?|Context|Key\s+Point|Summary|Details?)\s*:\s*", "", ln_clean, flags=re.I).strip()
            ln_clean = re.sub(r"^[A-Z]{2,}(?:[/,\s]+[A-Z]{2,})*\s*--\s*", "", ln_clean).strip()
            ln_clean = re.sub(
                r"\s+(?:The\s+Edge\s+Malaysia|Astro\s+Awani|Berita\s+Harian|Utusan\s+Malaysia|Malaysiakini|"
                r"The\s+Business\s+Times|The\s+Straits\s+Times|Nikkei\s+Asia|BusinessWorld\s+Online|"
                r"Inquirer\.net|Philstar\.com|Rappler|PNA|Bangkok\s+Post|Prachachat\s+Turakij|Matichon|"
                r"Thairath|The\s+Standard|VnExpress|Tuoi\s+Tre|Thanh\s+Nien|Dan\s+Tri|CafeF|Nguoi\s+Quan\s+Sat|"
                r"CNBC\s+Indonesia|Bisnis\s+Indonesia|Kontan|Republika|Antara)\.?$",
                "",
                ln_clean,
                flags=re.I,
            ).strip()
            if own_hl and ln_clean.rstrip(".").lower() == own_hl.lower():
                continue
            if any(b in ln_clean.lower() for b in ("subscribe to", "sign in to", "all rights reserved", "read more at")):
                continue
            if ln_clean:
                cleaned_lines.append(ln_clean)
        return " ".join(cleaned_lines)

    cluster_countries = {a["country"] for a in cluster_articles}
    lead_for_s1 = lead
    if len(cluster_articles) > 1 and len(cluster_countries) >= 2:
        def _s1_scope_score(art: dict) -> tuple:
            hl = _clean_hl(art).lower()
            broad = 1 if any(w in hl for w in ("asean", "southeast asia", "south-east asia", "regional", "four ", "five ")) else 0
            named = sum(1 for w in ("singapore", "malaysia", "thailand", "vietnam", "indonesia", "philippines") if w in hl)
            narrow_pen = -1 if (len(cluster_countries) >= 3 and 1 <= named < len(cluster_countries)) else 0
            return (broad + narrow_pen, -abs(len(hl) - 75))
        lead_for_s1 = max(cluster_articles, key=_s1_scope_score)
    lead_hl = _clean_hl(lead_for_s1)

    event_candidates = []
    discussion_candidates = []
    seen_all_sents: List[str] = []

    # Step 1: Scan online root-news excerpts first to identify the foundational news event
    for idx, rf in enumerate((root_online_facts or [])[:4]):
        rf_clean = _clean_body_block(rf)
        if not rf_clean:
            continue
        safe_rf = re.sub(r"\bU\.S\.", "US", rf_clean)
        safe_rf = re.sub(r"\bU\.K\.", "UK", safe_rf)
        safe_rf = re.sub(r"\b(Mr|Ms|Mrs|Dr|Prof|Inc|Ltd|Co)\.", r"\1", safe_rf)
        for sent in re.split(r"(?<=[.!?])\s+", safe_rf):
            sc = sent.strip()
            sc = re.sub(r"^(?:[A-Z]{3,}(?:\s+[A-Z]{2,})*)\s*:\s*", "", sc).strip()
            sc = re.sub(r"^This comes after\s+", "", sc, flags=re.I).strip()
            if re.match(r"^A day after\b", sc, flags=re.I):
                continue
            if sc.endswith("...") or sc.endswith("…"):
                sc_no_dots = sc.rstrip(".… ").strip()
                # If the sentence already ends cleanly on an "X and Y" list (e.g. "Brazil, Indonesia, Malaysia, Singapore and Thailand"),
                # keep the full list instead of cutting at the list's internal comma.
                if re.search(r",\s+[A-Za-z][^,]{1,30}\s+and\s+[A-Za-z][^,]{1,30}$", sc_no_dots):
                    sc = sc_no_dots + "."
                else:
                    # Otherwise salvage complete leading clause before a truncated trailing clause (e.g. ", citing ...")
                    trimmed = sc_no_dots.rsplit(",", 1)[0].strip()
                    if len(trimmed) >= 45 and not re.search(r",\s*(?:and|or|including)$", trimmed, flags=re.I):
                        sc = trimmed + "."
                    else:
                        continue
            if sc:
                sc = sc[0].upper() + sc[1:]
            if not (35 <= len(sc) <= 240) or any(_is_redundant(sc, prev) for prev in seen_all_sents):
                continue
            seen_all_sents.append(sc)
            sl = sc.lower()
            fact_pts = 2 if re.search(r"\b(\d+|four|five|six|countries|nations|billion|million|%|nov|oct|dec|monday|tuesday|wednesday|thursday|friday)\b", sl) else 0
            broad_pts = 2 if any(w in sl for w in ("four ", "five ", "six ", "countries", "nations", "asean", "southeast asia", "data cent")) else 0
            named = sum(1 for w in ("singapore", "malaysia", "thailand", "vietnam", "indonesia", "philippines") if w in sl)
            multi_bonus = named * 2 if (named >= 3 or ("indonesia" in sl and named >= 2)) else 0
            root_pts = 4 if any(w in sl for w in ("issued", "announced", "introduces", "introduced", "tightened", "effective", "take effect", "tighter controls", "new measure", "new export rule", "signed", "reached", "launched", "five countries", "four asean", "commerce department")) else 0
            is_speculative_impact = any(w in sl for w in ("could be ", "could impact", "may affect", "expected to ", "said ", "warned ", "significantly affected")) and root_pts == 0
            sc_final = sc if sc.endswith((".", "!", "?")) else f"{sc}."
            score_root = 4 + fact_pts + broad_pts + multi_bonus + root_pts
            if is_speculative_impact:
                discussion_candidates.append((score_root, f"root_{idx}", sc_final))
            else:
                event_candidates.append((score_root, f"root_{idx}", sc_final))

    # Step 2: Scan actual cluster stories (full_text_en & summary_en) for discussion points, comments, claims & impacts
    sources_to_scan = [
        (a.get("id", str(idx)), _clean_hl(a), _clean_body_block(a.get("full_text_en") or "", _clean_hl(a)), 2)
        for idx, a in enumerate(cluster_articles)
    ] + [
        (a.get("id", str(idx)) + "_sum", _clean_hl(a), _clean_body_block(a.get("summary_en") or "", _clean_hl(a)), 1)
        for idx, a in enumerate(cluster_articles)
    ]

    # Include external live_web_results only if they provide real discussion/insight beyond a bare headline+source
    for idx, w in enumerate(live_web_results[:3]):
        w_title = re.sub(r"\s+[-|]\s+[^-|]{2,45}$", "", (w.get("title") or "").strip()).rstrip(".").strip()
        w_src = (w.get("source") or "").strip()
        w_snip = _clean_body_block(w.get("snippet") or "", w_title)
        if w_src:
            w_snip = re.sub(rf"\s+{re.escape(w_src)}\.?$", "", w_snip, flags=re.I).strip()
        if w_snip and len(w_snip) >= 55 and w_snip.rstrip(".").lower() != w_title.lower():
            sources_to_scan.append((f"web_{idx}", w_title, w_snip, 0))

    for src_id, own_hl, block, src_priority in sources_to_scan:
        if not block:
            continue
        safe_block = re.sub(r"\bU\.S\.", "US", block)
        safe_block = re.sub(r"\bU\.K\.", "UK", safe_block)
        safe_block = re.sub(r"\b(Mr|Ms|Mrs|Dr|Prof|Inc|Ltd|Co)\.", r"\1", safe_block)
        for sent in re.split(r"(?<=[.!?])\s+", safe_block):
            sc = re.sub(r"^(ASEAN-\d+|ASEAN\s+202\d|Video|DFA)\s*:\s*", "", sent.strip(), flags=re.I)
            sc = re.sub(r"^(?:©\s*[A-Za-z0-9 .&]+\s*)+", "", sc).strip()
            sc = re.sub(r"^[A-Z]{2,}(?:[/,\s]+[A-Z]{2,})*\s*--\s*", "", sc).strip()
            if not (32 <= len(sc) <= 240):
                continue
            if own_hl and sc.rstrip(".").lower() == own_hl.lower():
                continue
            if any(_is_redundant(sc, prev) for prev in seen_all_sents):
                continue
            seen_all_sents.append(sc)
            sl = sc.lower()
            fact_pts = 2 if re.search(r"\b(\d+|four|five|six|countries|nations|billion|million|%|nov|oct|dec|monday|tuesday|wednesday|thursday|friday)\b", sl) else 0
            broad_pts = 2 if any(w in sl for w in ("four ", "five ", "six ", "countries", "nations", "asean", "southeast asia", "data cent")) else 0
            named = sum(1 for w in ("singapore", "malaysia", "thailand", "vietnam", "indonesia", "philippines") if w in sl)
            multi_country_bonus = named * 2 if (named >= 3 or "indonesia" in sl and named >= 2) else 0
            narrow_pen = -3 if (len(cluster_countries) >= 3 and 1 <= named < len(cluster_countries) and not broad_pts) else 0
            score_val = src_priority * 2 + fact_pts + broad_pts + multi_country_bonus + narrow_pen
            sc_final = sc if sc.endswith((".", "!", "?")) else f"{sc}."

            is_root_event = any(w in sl for w in (
                "announced", "introduces", "introduced", "effective", "take effect", "took effect",
                "tighter controls", "new measure", "signed", "reached", "launched", "approved",
                "enacted", "imposed", "imposes", "five countries", "four asean",
            ))
            is_reaction_or_impact = any(w in sl for w in (
                "said", "warned", "urged", "assess", "clarification", "monitoring", "experts say",
                "support", "concern", "sticking point", "however", "meanwhile", "reeling",
                "sees limited", "too early", "ordered", "urges", "debate", "critic", "analysts",
                "stocks", "shares", "down nearly", "fell ", "slump", "could impact",
            ))
            if is_root_event:
                score_val += 4
                event_candidates.append((score_val, src_id, sc_final))
            elif is_reaction_or_impact:
                discussion_candidates.append((score_val, src_id, sc_final))
            else:
                event_candidates.append((score_val, src_id, sc_final))

    event_candidates.sort(key=lambda x: x[0], reverse=True)
    discussion_candidates.sort(key=lambda x: x[0], reverse=True)

    summary_sents: List[str] = []
    # Pick 1–2 fact-based event sentences (fall back to lead_hl if no body event sentence exists)
    for _, _, s_txt in event_candidates:
        if all(not _is_redundant(s_txt, chosen) for chosen in summary_sents):
            summary_sents.append(s_txt)
            break
    if not summary_sents:
        summary_sents.append(f"{lead_hl}.")

    # Pick 1–2 distinct discussion/reaction/impact sentences from the cluster
    for _, _, s_txt in discussion_candidates + event_candidates[1:]:
        if len(summary_sents) >= 3:
            break
        if all(not _is_redundant(s_txt, chosen) for chosen in summary_sents):
            summary_sents.append(s_txt)

    # If only 1 sentence so far, check contrasting clauses from other headlines as a last resort
    if len(summary_sents) == 1:
        for other in cluster_articles[1:4]:
            ohl = _clean_hl(other)
            m_clause = re.search(r"(?:,\s*(?:but|while|as|amid)|;)\s+(.+)$", ohl, flags=re.I)
            if m_clause:
                tail = m_clause.group(1).strip().rstrip(".")
                if len(tail) >= 12 and not _is_redundant(summary_sents[0], tail):
                    summary_sents.append(f"However, {tail}." if re.search(r",\s*but\s+", ohl, flags=re.I) else f"{tail[0].upper()}{tail[1:]}.")
                    break

    news_summary = " ".join(summary_sents[:3])

    # 2. Cross-Border Significance
    why_raw = re.sub(
        r"\s*\(?(cosine\s+sim|semantic\s+similarity|sim)\s*=\s*[0-9.]+\)?",
        "",
        lead.get("why_it_matters") or "",
        flags=re.I,
    )
    why_clean = why_raw.split(" — connects with")[0].strip().rstrip(".")
    significance = (
        f"{why_clean}. This connects policy, capital flows, and supply-chain decisions across {', '.join(affected_countries)} with direct relevance to businesses and investors across ASEAN."
    )

    # 3. Suggested ASEAN Angles & Multimedia Ideas (sharp story thesis + ASEAN investor focus + 1-line Special Project Blueprint)
    asean_focus = [c for c in affected_countries if c in ("VN", "MY", "ID", "PH", "TH", "SG")]
    for fallback_c in ("MY", "ID", "VN", "TH", "PH", "SG"):
        if len(asean_focus) >= 3:
            break
        if fallback_c not in asean_focus:
            asean_focus.append(fallback_c)
    markets_list = ", ".join(asean_focus[:4])
    non_sg_str = ", ".join([c for c in asean_focus if c != "SG"][:3]) or markets_list
    title_low = title_en.lower()
    if len(lead_hl) <= 95:
        topic_focus = lead_hl
    else:
        cut = lead_hl[:85].rsplit(" ", 1)[0]
        while True:
            nc = re.sub(r"\s+(of|the|a|an|in|on|at|to|for|and|with|by)$", "", cut, flags=re.I).strip(" ,;:-")
            if nc == cut:
                break
            cut = nc
        topic_focus = cut

    if "mineral" in title_low or "nickel" in title_low or "supply chain" in title_low:
        angles = [
            f"Multi-Country Feature (From Raw Ore to EV Hub): Test whether {markets_list} can capture downstream refining margins in {topic_focus} despite power-grid, ESG, and processing bottlenecks.",
            f"Special Project Blueprint (Scrollytelling Map): Base map of mineral & EV battery hubs across {markets_list} -> country-by-country supply-chain deep-dives on {topic_focus} -> who captures downstream value.",
            f"Short Video (60–90s Explainer): Compare resource nationalism vs. foreign investor incentives across {non_sg_str} in the race for EV battery supply chains.",
            f"Social Media Chart Card: Mineral value-chain flow graphic showing where {markets_list} sit from raw mining to refined battery components.",
        ]
    elif "digital economy" in title_low or "defa" in title_low or "e-commerce" in title_low:
        angles = [
            f"Multi-Country Analysis (Digital Integration Reality Check): Unpack which cross-border bottlenecks — data localisation, customs, or QR/FX payments — {topic_focus} actually solves first across {markets_list}.",
            f"Special Project Blueprint (Interactive Policy Matrix): Side-by-side scorecard on {topic_focus} across {markets_list} -> what unified digital rules unlock first for ASEAN firms and investors.",
            f"Short Video / Reel: 60-second explainer on how {topic_focus} reshapes competition between regional platforms (Grab, Sea) and local MSMEs across {markets_list}.",
            f"Social Media Visual Card: Comparative chart ranking digital-trade readiness, e-commerce scale, and fintech adoption across {markets_list}.",
        ]
    elif "ai" in title_low or "gpu" in title_low or "chip" in title_low or "semiconductor" in title_low or "data cent" in title_low:
        angles = [
            f"Multi-Country Tech Strategy: Can ASEAN turn AI compute demand into durable tech hubs? Examine how {topic_focus} tests power grids, chip access, and data-centre economics across {markets_list}.",
            f"Special Project Blueprint (Scrollytelling Map): Base map of SEA data centres across {markets_list} -> country-by-country sections on {topic_focus} with charts/pix -> how curbs reshape SEA’s AI ambition.",
            f"Short Video (Bureau Explainer): 75-second video showing where AI hardware capex is clustering across {markets_list} and the power/policy bottlenecks investors watch.",
            f"Social Media Carousel: Data-centre MW capacity and capex chart comparing {markets_list} for regional tech and infrastructure investors.",
        ]
    elif any(w in title_low for w in ("south china sea", "code of conduct", "myanmar", "ceasefire", "summit", "trump", "tariff", "apec", "diplom")):
        angles = [
            f"Multi-Country Geopolitics & Trade Angle: Can ASEAN keep shipping lanes and trade corridors insulated? Examine how businesses and investors in {markets_list} are pricing risk around {topic_focus}.",
            f"Special Project Blueprint (Interactive Policy Matrix): Track where {markets_list} align or split on {topic_focus} -> trade & maritime exposure map -> what diplomatic sticking points mean for ASEAN dealmaking.",
            f"Short Video (60–90s Explainer): Break down why the unresolved sticking points in {topic_focus} matter for ASEAN ports, energy routes, and cross-border supply chains.",
            f"Social Media Stakes Card: Timeline and trade-exposure graphic showing what moved, what stalled, and which ASEAN sectors face the sharpest impact.",
        ]
    elif any(w in title_low for w in ("oil", "lng", "fuel", "energy", "power", "electricity", "solar", "green", "gold")):
        angles = [
            f"Multi-Country Commodity & Cost Angle: Cheap input or margin squeeze? Examine how {topic_focus} shifts import bills, state subsidies, and producer margins across {markets_list}.",
            f"Special Project Blueprint (Interactive Scorecard): Commodity & cost-sensitivity tracker across {markets_list} -> which ASEAN airlines, utilities, manufacturers, and miners gain or lose from {topic_focus}.",
            f"Short Video (60–90s Explainer): Visual breakdown of how {topic_focus} feeds into inflation, consumer purchasing power, and central bank rate expectations in {non_sg_str}.",
            f"Social Media Chart Card: Side-by-side graphic comparing net importers vs. exporters and investor positioning across {markets_list}.",
        ]
    elif any(w in title_low for w in ("currenc", "ringgit", "rupiah", "baht", "bank", "rate", "gdp", "stock", "equity", "m&a", "ipo", "debt", "loan")):
        angles = [
            f"Multi-Country Markets & Finance Angle: Diverging rates, shared pressures — unpack how {topic_focus} is shifting borrowing costs, FX hedging, and foreign fund flows across {markets_list}.",
            f"Special Project Blueprint (Interactive Scorecard): Comparative tracker of policy rates, FX moves, and equity flows around {topic_focus} across {markets_list} -> where investors are rotating next.",
            f"Short Video Explainer: Quick 60s market briefing on how {topic_focus} affects corporate earnings and credit quality across ASEAN.",
            f"Social Media Chart Card: Multi-market yield, currency, and valuation scorecard comparing {markets_list} for regional investors.",
        ]
    else:
        bt_context = (
            f" (building beyond recent BT coverage: \"{re.sub(r' - [A-Za-z0-9 .]+$', '', bt_coverage_results[0]['title'])[:48]}\")"
            if bt_coverage_results
            else ""
        )
        blueprint_kind = (
            "Scrollytelling Map"
            if any(w in title_low for w in ("rail", "port", "factory", "cable", "infrastructure", "abroad", "expansion", "brand", "steel"))
            else "Interactive Scorecard"
        )
        angles = [
            f"Multi-Country Corporate & Strategy Angle: Why ASEAN players are moving across borders — examine the capital, execution, and market-share stakes behind {topic_focus} across {markets_list}{bt_context}.",
            f"Special Project Blueprint ({blueprint_kind}): Map cross-border footprint and investment corridors behind {topic_focus} across {markets_list} -> country-by-country reporting with charts/pix -> outlook for ASEAN investors.",
            f"Short Video (60–90s Regional Briefing): On-the-ground story showing how {topic_focus} changes competition for consumers, suppliers, and rivals in {non_sg_str}.",
            f"Social Media Visual / Carousel: Deal and market-footprint graphic comparing key numbers, partners, and regional competitors across {markets_list}.",
        ]

    angles_block = "\n".join(f"• {ang}" for ang in angles[:4])

    # 4. Related Stories & Links (show [Country-Publication] + embed links into title text)
    links_lines = [
        f"• [{a['country']}-{a['source_name']}] [{_clean_hl(a)}]({a['link']})"
        for a in cluster_articles
    ]
    if live_web_results:
        w0 = live_web_results[0]
        links_lines.append(f"• [Web Background-{w0['source']}] [{w0['title']}]({w0['link']})")

    if bt_coverage_results:
        bt_check_block = "\n".join(
            f"• Prior BT coverage found: [{b['title']}]({b['link']})" for b in bt_coverage_results[:2]
        )
    else:
        bt_check_block = "Not yet covered by The Business Times in recent web results — fresh cross-border angle."

    email_body = (
        f"Hi team,\n\n"
        f"NEWS SUMMARY\n"
        f"{news_summary}\n\n"
        f"CROSS-BORDER SIGNIFICANCE\n"
        f"{significance}\n\n"
        f"SUGGESTED ASEAN ANGLES & MULTIMEDIA IDEAS FOR THE BUSINESS TIMES\n"
        f"{angles_block}\n\n"
        f"BUSINESS TIMES COVERAGE CHECK\n"
        f"{bt_check_block}\n\n"
        f"RELATED STORIES & LINKS\n"
        + "\n".join(links_lines)
        + "\n\nBest,\nASEAN Desk"
    )

    return {
        "subject": subject,
        "email_body": email_body,
    }


def fetch_thematic_country_articles(
    lead_article: dict, existing_ids: List[str], db_path: Path = DB_PATH, max_extra: int = 2
) -> List[str]:
    """Pull 1-2 related stories from other ASEAN-6 markets on the same beat/theme when a cluster has < 3 countries."""
    if not db_path.exists():
        return []
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        lead_cat = lead_article.get("ai_topic_category") or ""
        lead_tokens = {
            w for w in re.findall(r"[a-z]{4,}", (lead_article.get("title_en") or "").lower())
            if w not in {
                "with", "from", "that", "this", "have", "will", "more", "than", "after",
                "about", "into", "over", "asean", "asia", "world", "global", "amid", "says",
            }
        }
        rows = conn.execute(
            """
            SELECT id, country, title_en, cross_border_score
            FROM articles
            WHERE feed_id != 'sg-businesstimes-coverage'
              AND country IN ('VN', 'MY', 'ID', 'PH', 'TH', 'SG')
              AND country != ?
              AND ai_topic_category = ?
              AND cross_border_score >= 5.5
            ORDER BY collected_at DESC, cross_border_score DESC
            LIMIT 40
            """,
            (lead_article.get("country", ""), lead_cat),
        ).fetchall()
        scored_extra = []
        used_countries = {lead_article.get("country", "")}
        for r in rows:
            if r["id"] in existing_ids or r["country"] in used_countries:
                continue
            r_tokens = set(re.findall(r"[a-z]{4,}", (r["title_en"] or "").lower()))
            overlap = len(lead_tokens & r_tokens)
            if overlap >= 2:
                scored_extra.append((overlap, float(r["cross_border_score"] or 0), r["id"], r["country"]))
        scored_extra.sort(reverse=True)
        picked = []
        for _, _, eid, ec in scored_extra:
            if ec not in used_countries:
                picked.append(eid)
                used_countries.add(ec)
            if len(picked) >= max_extra:
                break
        return picked
    finally:
        conn.close()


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
    for mid in member_ids[:6]:
        art = get_or_fetch_full_article(mid, db_path=db_path)
        if art:
            cluster_articles.append(art)

    if not cluster_articles:
        raise ValueError("Could not load cluster articles from database.")

    lead_article = cluster_articles[0]

    # Enrich with thematic stories from other ASEAN-6 countries if fewer than 3 markets are represented
    if len({a["country"] for a in cluster_articles}) < 3:
        extra_ids = fetch_thematic_country_articles(
            lead_article, [a["id"] for a in cluster_articles], db_path=db_path, max_extra=2
        )
        for eid in extra_ids:
            extra_art = get_or_fetch_full_article(eid, db_path=db_path)
            if extra_art:
                cluster_articles.append(extra_art)

    try:
        affected = json.loads(lead_article.get("affected_countries") or "[]")
    except Exception:
        affected = [lead_article["country"]]
    for r in cluster_articles[1:]:
        if r["country"] not in affected:
            affected.append(r["country"])
    if "SG" not in affected:
        affected.append("SG")

    recipients = build_recommended_recipients(affected)

    broad_lead = select_broadest_cluster_article(cluster_articles)
    search_query = build_topic_search_query(
        broad_lead.get("title_en") or broad_lead["title"],
        broad_lead.get("ai_topic_category") or "",
    )
    live_web_results = search_live_web_context(search_query, max_results=5)
    bt_coverage_results = search_live_bt_coverage(search_query, max_results=3)
    root_online_facts = fetch_root_news_fact_online(search_query, max_items=6)

    openai_key = get_openai_api_key()
    api_key = os.getenv("GEMINI_PITCH_API_KEY", "").strip() or get_gemini_api_key()
    pitch_data = None
    if openai_key:
        pitch_data = generate_pitch_with_openai(
            cluster_articles=cluster_articles,
            live_web_results=live_web_results,
            bt_coverage_results=bt_coverage_results,
            affected_countries=affected,
            api_key=openai_key,
            root_online_facts=root_online_facts,
        )
    if (not pitch_data or not pitch_data.get("email_body")) and api_key:
        pitch_data = generate_pitch_with_gemini(
            cluster_articles=cluster_articles,
            live_web_results=live_web_results,
            bt_coverage_results=bt_coverage_results,
            affected_countries=affected,
            api_key=api_key,
            root_online_facts=root_online_facts,
        )

    if not pitch_data or not pitch_data.get("email_body"):
        pitch_data = build_concise_fallback_pitch(
            cluster_articles=cluster_articles,
            live_web_results=live_web_results,
            bt_coverage_results=bt_coverage_results,
            affected_countries=affected,
            root_online_facts=root_online_facts,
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
