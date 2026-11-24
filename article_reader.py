"""
Phase 4A: ASEAN Cross-Border News Radar — Concise English Story Summarizer
==========================================================================
When a colleague clicks a story on the dashboard, this module provides a clean,
non-repetitive English summary of the story:
  1. News Summary: Extracts the lead paragraph(s) from the source webpage (or the
     closest matching full-sentence excerpt from the news index when the source link
     is a redirect/paywall), translated into English.
  2. Key Details (only when distinct facts/quotes exist in the article body, never
     padded with repetitive opening sentences from other outlets or broad searches).
  3. Cross-Border Significance: Why the story matters across ASEAN and for BT.
"""

import difflib
import json
import re
import sqlite3
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import parse_qs, quote_plus, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

from collect import DB_PATH, USER_AGENT, clean_html_text, init_db
from translate import (
    GEMINI_ENDPOINT,
    get_gemini_api_key,
    translate_single_fallback,
)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,vi;q=0.8,id;q=0.8,ms;q=0.8",
}

STOP_WORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "over", "after",
    "before", "about", "what", "why", "how", "are", "was", "were", "will", "has",
    "have", "had", "says", "said", "new", "more", "than", "first", "video", "news",
    "eyes", "pushes", "urges", "calls", "signs", "adopts", "asean",
}


def ensure_full_text_columns(conn: sqlite3.Connection) -> None:
    """Ensure `full_text` and `full_text_en` columns exist in `articles` table."""
    cur = conn.execute("PRAGMA table_info(articles)")
    existing_cols = {row[1] for row in cur.fetchall()}
    if "full_text" not in existing_cols:
        conn.execute("ALTER TABLE articles ADD COLUMN full_text TEXT")
    if "full_text_en" not in existing_cols:
        conn.execute("ALTER TABLE articles ADD COLUMN full_text_en TEXT")
    conn.commit()


def strip_outlet_suffixes(title: str) -> str:
    """Remove all trailing `- Outlet Name - Section` suffixes from a headline."""
    cleaned = (title or "").strip()
    while True:
        new_cleaned = re.sub(r"\s+[-|]\s+[^-|]{2,40}$", "", cleaned).strip()
        if new_cleaned == cleaned:
            break
        cleaned = new_cleaned
    return cleaned


def normalize_for_comparison(text: str) -> str:
    """Normalize text to alphanumeric lowercase tokens."""
    cleaned = strip_outlet_suffixes(text)
    return re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()


def content_words(text: str) -> set:
    """Extract meaningful content words from text to verify topical relevance and overlap."""
    tokens = re.findall(r"[a-z0-9]{3,}", normalize_for_comparison(text))
    return {t for t in tokens if t not in STOP_WORDS}


def is_substantially_different(candidate: str, reference_headline: str) -> bool:
    """
    Reject candidate strings that merely repeat the headline or are too short.
    """
    cand_norm = normalize_for_comparison(candidate)
    ref_norm = normalize_for_comparison(reference_headline)
    if not cand_norm or len(cand_norm) < 60:
        return False

    ratio = difflib.SequenceMatcher(None, cand_norm, ref_norm).ratio()
    if ratio >= 0.60:
        return False

    if ref_norm in cand_norm and (len(cand_norm) - len(ref_norm) < 55):
        return False

    return True


def is_redundant_with_existing(candidate: str, existing_list: List[str]) -> bool:
    """
    Return True if `candidate` repeats the same information as any string in `existing_list`
    (checks both character sequence similarity and content-word overlap).
    """
    cand_norm = normalize_for_comparison(candidate)
    cand_words = content_words(candidate)
    if not cand_words:
        return True

    for ex in existing_list:
        ex_norm = normalize_for_comparison(ex)
        if difflib.SequenceMatcher(None, cand_norm, ex_norm).ratio() > 0.45:
            return True
        ex_words = content_words(ex)
        if ex_words:
            overlap = len(cand_words & ex_words) / float(min(len(cand_words), len(ex_words)))
            if overlap >= 0.55:
                return True
    return False


def extract_paragraphs_from_html(html: str) -> List[str]:
    """Extract clean article body paragraphs from raw HTML."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "noscript", "form", "iframe"]):
        tag.decompose()

    container = (
        soup.find("article")
        or soup.find("div", class_=re.compile(r"(article|content|detail|post|story|body|fck_detail)", re.I))
        or soup.find("main")
        or soup.body
        or soup
    )

    paragraphs: List[str] = []
    for p in container.find_all(["p"]):
        txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
        txt = re.sub(r"(Also read|Baca juga|Xem thêm|Đọc thêm)\s*:.*?(?=\.|$)", "", txt, flags=re.I).strip()
        if len(txt) < 65:
            continue
        if any(
            skip in txt.lower()
            for skip in (
                "all rights reserved",
                "subscribe to our newsletter",
                "iklan",
                "baca juga",
                "tin liên quan",
                "đọc thêm",
                "follow us on",
                "cookie policy",
                "advertorial",
                "copyright",
            )
        ):
            continue
        if not is_redundant_with_existing(txt, paragraphs):
            paragraphs.append(txt)

    return paragraphs[:4]


def fetch_best_news_excerpt_and_url(title_en: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Query Bing News RSS for the exact cleaned headline and return ONLY the single
    best, most informative excerpt that strictly matches the headline's topic words,
    plus the direct unencrypted URL if available. Never pads with unrelated results.
    """
    cleaned_title = strip_outlet_suffixes(title_en)
    title_kw = content_words(cleaned_title)
    words = [w for w in re.sub(r"[^\w\s]", " ", cleaned_title).split() if len(w) > 2]
    specific_q = " ".join(words[:9])
    if not specific_q:
        return None, None

    rss_url = f"https://www.bing.com/news/search?q={quote_plus(specific_q)}&format=rss"
    best_excerpt: Optional[str] = None
    best_url: Optional[str] = None

    try:
        resp = requests.get(rss_url, headers=BROWSER_HEADERS, timeout=(3, 5))
        if resp.status_code != 200:
            return None, None
        parsed = feedparser.parse(resp.content)
        for entry in parsed.entries[:5]:
            desc = clean_html_text(entry.get("summary") or entry.get("description") or "")
            desc = re.sub(r"\s*Read more at [A-Za-z0-9 .]+$", "", desc).strip()
            if not is_substantially_different(desc, cleaned_title):
                continue

            # Require strict keyword overlap with the headline so off-topic snippets never appear
            desc_kw = content_words(desc)
            if title_kw and len(title_kw & desc_kw) < max(1, min(2, len(title_kw))):
                continue

            raw_link = entry.get("link", "")
            if "url=" in raw_link:
                qs = parse_qs(urlparse(raw_link).query)
                if qs.get("url"):
                    best_url = qs["url"][0]

            best_excerpt = desc
            break
    except Exception:
        pass

    return best_excerpt, best_url


def build_english_key_points(
    art: dict,
    sibling_open_urls: Optional[List[Tuple[str, str]]] = None,
) -> str:
    """
    Build a clean, non-repetitive English summary of the article:
      - Bullet 1 (News Summary): The core lead summary of the story in English.
      - Bullet 2 (Key Details — optional): Included ONLY if a genuinely distinct
        second paragraph with new facts/quotes was extracted from the article body.
      - Final Bullet (Cross-Border Significance): Why it matters across ASEAN & for BT.
    """
    title_en = strip_outlet_suffixes(art.get("title_en") or art.get("title") or "")
    summary_en = (art.get("summary_en") or "").strip()
    why_matters = re.sub(
        r"\s*\(?(cosine\s+sim|semantic\s+similarity|sim)\s*=\s*[0-9.]+\)?",
        "",
        art.get("why_it_matters") or "",
        flags=re.I,
    ).strip()
    language = art.get("language", "en")
    url = art.get("link", "")

    best_excerpt, bing_direct_url = fetch_best_news_excerpt_and_url(title_en)

    # Candidate direct URLs to extract actual article paragraphs from
    url_candidates: List[Tuple[str, str]] = []
    if "news.google.com/rss/articles/" not in url:
        url_candidates.append((url, language))
    if bing_direct_url and "news.google.com" not in bing_direct_url:
        url_candidates.append((bing_direct_url, "auto"))
    for s_url, s_lang in (sibling_open_urls or []):
        if "news.google.com/rss/articles/" not in s_url:
            url_candidates.append((s_url, s_lang))

    en_paras: List[str] = []
    for target_url, target_lang in url_candidates[:2]:
        try:
            resp = requests.get(target_url, headers=BROWSER_HEADERS, timeout=(3, 5), allow_redirects=True)
            if resp.status_code == 200 and len(resp.text) > 600:
                resp.encoding = resp.apparent_encoding or "utf-8"
                extracted = extract_paragraphs_from_html(resp.text)
                if extracted:
                    if target_lang == "en":
                        en_paras = extracted[:5]
                    else:
                        joined = "\n\n".join(extracted[:5])
                        translated_chunk = translate_single_fallback(joined[:1800], "auto")
                        en_paras = [p.strip() for p in translated_chunk.split("\n") if len(p.strip()) > 45]
                    if en_paras:
                        break
        except Exception:
            continue

    if best_excerpt and re.search(r"\b(yang|untuk|dalam|dengan|dan|di|của|trong|những|các)\b", best_excerpt.lower()):
        try:
            best_excerpt = translate_single_fallback(best_excerpt, "auto")
        except Exception:
            pass

    # Pick at most 2 genuinely distinct factual paragraphs (Lead Summary + Key Details)
    factual_points: List[str] = []
    candidates = []
    if is_substantially_different(summary_en, title_en):
        candidates.append(summary_en)
    candidates.extend(en_paras)
    if best_excerpt:
        candidates.append(best_excerpt)

    for c in candidates:
        cleaned_c = re.sub(r"\s+", " ", (c or "")).strip()
        cleaned_c = re.sub(r"Also read:.*?(?=\.|$)", "", cleaned_c, flags=re.I).strip()
        cleaned_c = re.sub(
            r"\s*(?:\.\.\.|…)?\s*(?:Read the original news\s*:|Read original news\s*:|Read more\s*:|Continue reading\b|The post\b.*?\bappeared first on\b).*$",
            "",
            cleaned_c,
            flags=re.I,
        ).strip()
        if cleaned_c.endswith(("...", "…")):
            stripped = re.sub(r"(?:\.\.\.|…)\s*$", "", cleaned_c).strip()
            last_end = max(stripped.rfind(". "), stripped.rfind("! "), stripped.rfind("? "))
            cleaned_c = stripped[: last_end + 1].strip() if last_end >= 40 else stripped
        if not is_substantially_different(cleaned_c, title_en):
            continue
        if not is_redundant_with_existing(cleaned_c, factual_points):
            factual_points.append(cleaned_c)
        if len(factual_points) >= 3:
            break

    bullets: List[str] = []
    if factual_points:
        bullets.append(f"• Story Summary: {factual_points[0]}")
        for extra_pt in factual_points[1:]:
            bullets.append(f"• Additional Details: {extra_pt}")
    else:
        bullets.append(f"• Story Summary: {title_en} ({art.get('source_name')}).")

    if why_matters and why_matters.lower() != "unknown":
        bullets.append(f"• Cross-Border Significance: {why_matters}")

    return "\n\n".join(bullets)


def get_or_fetch_full_article(article_id: str, db_path: Path = DB_PATH) -> Optional[dict]:
    """
    Retrieve an article by ID and attach its concise, non-repetitive English Summary (`full_text_en`)
    and related cross-border stories.
    """
    conn = init_db(db_path)
    ensure_full_text_columns(conn)
    conn.row_factory = sqlite3.Row

    row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    if not row:
        conn.close()
        return None

    art = dict(row)
    related_rows = []
    if art.get("cluster_id"):
        related_rows = conn.execute(
            """
            SELECT id, country, language, source_name, title_en, summary_en, link, cross_border_score, bt_relevance_score
            FROM articles
            WHERE cluster_id = ? AND id != ?
            ORDER BY cross_border_score DESC
            """,
            (art["cluster_id"], article_id),
        ).fetchall()

    topic_siblings = conn.execute(
        """
        SELECT id, country, language, source_name, title_en, summary_en, link, cross_border_score, bt_relevance_score
        FROM articles
        WHERE ai_topic_category = ?
          AND id != ?
          AND country IN ('VN', 'MY', 'ID', 'PH')
        ORDER BY cross_border_score DESC
        LIMIT 8
        """,
        (art.get("ai_topic_category") or "", article_id),
    ).fetchall()

    if not related_rows:
        related_rows = [r for r in topic_siblings if r["country"] != art["country"]][:4]

    title_words = content_words(art.get("title_en") or "")
    sibling_open_urls: List[Tuple[str, str]] = []
    for cand in list(related_rows) + list(topic_siblings):
        c_link = cand["link"]
        if "news.google.com/rss/articles/" in c_link:
            continue
        c_words = content_words(cand["title_en"] or "")
        if len(title_words & c_words) >= 2:
            pair = (c_link, cand["language"])
            if pair not in sibling_open_urls:
                sibling_open_urls.append(pair)

    cached_kp = (art.get("full_text_en") or "").strip()
    if not cached_kp or not cached_kp.startswith("• Story Summary:"):
        kp_en = build_english_key_points(art, sibling_open_urls=sibling_open_urls)
        conn.execute(
            "UPDATE articles SET full_text_en = ? WHERE id = ?",
            (kp_en, article_id),
        )
        conn.commit()
        art["full_text_en"] = kp_en

    art["related_articles"] = [dict(r) for r in related_rows]
    conn.close()
    return art
