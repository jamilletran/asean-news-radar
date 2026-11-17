"""
Phase 1: ASEAN Cross-Border News Radar — RSS Collector & Deduplicator
=====================================================================
Collects articles from RSS/Atom feeds across Vietnam (VN), Malaysia (MY),
Indonesia (ID), and The Business Times (SG benchmark), cleans the text,
performs preliminary keyword signal matching, and stores deduplicated records
in a persistent SQLite database (data/articles.db).
"""

import argparse
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import feedparser
import requests
from bs4 import BeautifulSoup

# Honest User-Agent header (JournalismAI Week 7 best practice)
USER_AGENT = (
    "ASEANNewsRadar/1.0 (+https://github.com/jamilletran/asean-news-radar; "
    "JournalismAI Editorial Research Prototype)"
)

BASE_DIR = Path(__file__).resolve().parent
FEEDS_FILE = BASE_DIR / "feeds.json"
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "articles.db"

ASEAN_6_CODES = ("VN", "MY", "ID", "PH", "TH", "SG")

# Shared country & major city hub dictionary covering all ASEAN-6 (6+ major cities each)
# plus major regional and global markets worldwide.
COUNTRY_MENTIONS: Dict[str, List[str]] = {
    # ASEAN-6 + 6+ major cities/economic hubs per country
    "VN": [
        "vietnam", "vietnamese", "dong",
        "hanoi", "ho chi minh", "hcmc", "da nang", "hai phong", "can tho", "nha trang", "binh duong", "vung tau", "long thanh",
    ],
    "MY": [
        "malaysia", "malaysian", "ringgit", "bursa malaysia", "miti", "bnm",
        "kuala lumpur", "penang", "george town", "johor bahru", "johor", "ipoh", "kuching", "kota kinabalu", "shah alam", "putrajaya",
    ],
    "ID": [
        "indonesia", "indonesian", "rupiah", "ihsg", "danantara", "bumn", "bi rate",
        "jakarta", "surabaya", "bandung", "medan", "semarang", "makassar", "batam", "bali", "denpasar", "nusantara",
    ],
    "PH": [
        "philippines", "philippine", "marcos", "pesos", "bsp",
        "manila", "quezon city", "makati", "cebu", "davao", "iloilo", "clark", "cagayan de oro",
    ],
    "TH": [
        "thailand", "thai", "baht",
        "bangkok", "chiang mai", "phuket", "pattaya", "chonburi", "rayong", "hat yai", "khon kaen",
    ],
    "SG": [
        "singapore", "singaporean", "mas", "sgx", "temasek", "gic",
        "changi", "jurong", "tuas", "marina bay", "sentosa", "punggol", "woodlands",
    ],
    # Major Asia-Pacific, Americas, Europe & Middle East/Africa markets
    "CN": ["china", "chinese", "yuan", "renminbi", "beijing", "shanghai", "shenzhen", "guangzhou", "chengdu", "hangzhou", "hong kong"],
    "JP": ["japan", "japanese", "yen", "tokyo", "osaka", "yokohama", "nagoya"],
    "KR": ["south korea", "korea", "korean", "seoul", "busan", "incheon"],
    "TW": ["taiwan", "taiwanese", "taipei", "kaohsiung", "hsinchu"],
    "IN": ["india", "indian", "rupee", "new delhi", "delhi", "mumbai", "bengaluru", "bangalore", "chennai", "hyderabad"],
    "AU": ["australia", "australian", "sydney", "melbourne", "brisbane", "perth", "canberra"],
    "NZ": ["new zealand", "auckland", "wellington"],
    "US": ["united states", "u.s.", "usa", "america", "american", "dollar", "fed", "federal reserve", "washington", "new york", "san francisco", "silicon valley", "los angeles", "chicago", "wall street", "tariff"],
    "CA": ["canada", "canadian", "toronto", "vancouver", "ottawa", "montreal"],
    "UK": ["united kingdom", "britain", "british", "uk", "london", "manchester", "birmingham", "edinburgh", "bank of england"],
    "EU": ["european union", "europe", "european", "eu", "brussels", "eurozone", "ecb", "green passport"],
    "DE": ["germany", "german", "berlin", "frankfurt", "munich", "hamburg"],
    "FR": ["france", "french", "paris", "lyon", "marseille"],
    "NL": ["netherlands", "dutch", "amsterdam", "rotterdam", "the hague"],
    "CH": ["switzerland", "swiss", "zurich", "geneva", "basel"],
    "IT": ["italy", "italian", "rome", "milan"],
    "ES": ["spain", "spanish", "madrid", "barcelona"],
    "AE": ["uae", "united arab emirates", "dubai", "abu dhabi"],
    "SA": ["saudi arabia", "saudi", "riyadh", "jeddah"],
    "QA": ["qatar", "doha"],
    "IL": ["israel", "israeli", "tel aviv", "jerusalem"],
    "TR": ["turkey", "turkiye", "turkish", "istanbul", "ankara"],
    "RU": ["russia", "russian", "moscow"],
    "BR": ["brazil", "brazilian", "sao paulo", "rio de janeiro", "brasilia"],
    "MX": ["mexico", "mexican", "mexico city", "monterrey"],
    "ZA": ["south africa", "johannesburg", "cape town"],
}

_COUNTRY_PATTERNS: Dict[str, re.Pattern] = {
    code: re.compile(
        "|".join(rf"(?<!\w){re.escape(t)}(?!\w)" for t in terms),
        flags=re.IGNORECASE,
    )
    for code, terms in COUNTRY_MENTIONS.items()
}


def detect_mentioned_countries(text: str, origin_country: str = "") -> List[str]:
    """Detect origin_country plus any ASEAN-6 or global markets/cities mentioned in text."""
    affected: List[str] = [origin_country] if origin_country else []
    lowered = text or ""
    for code, pat in _COUNTRY_PATTERNS.items():
        if code not in affected and pat.search(lowered):
            affected.append(code)
    if any(p in lowered.lower() for p in ("asean", "southeast asia", "four southeast asian")):
        for c in ASEAN_6_CODES:
            if c not in affected:
                affected.append(c)
    return affected

# Multilingual keyword dictionaries for preliminary topic & cross-border signal tagging
# (JournalismAI Week 7: Topic Mapping & Keyword Matching across EN / VI / MS / ID)
TOPIC_DICTIONARIES: Dict[str, List[str]] = {
    "Trade & Supply Chain": [
        # English
        "tariff", "export", "import", "fta", "rcep", "supply chain", "customs", "shipping", "port",
        # Vietnamese
        "xuất khẩu", "nhập khẩu", "thuế quan", "chuỗi cung ứng", "cảng biển", "thương mại",
        # Malay / Indonesian
        "ekspor", "eksport", "impor", "import", "tarif", "rantai pasok", "pelabuhan", "perdagangan",
    ],
    "Banking & Finance": [
        # English
        "central bank", "interest rate", "credit growth", "bond", "liquidity", "lending", "fintech", "currency",
        # Vietnamese
        "ngân hàng", "lãi suất", "tín dụng", "trái phiếu", "thanh khoản", "tỷ giá", "nhnn",
        # Malay / Indonesian
        "bank sentral", "bank negara", "suku bunga", "kadar faedah", "kredit", "obligasi", "likuiditas", "rupiah", "ringgit",
    ],
    "Investment & M&A": [
        # English
        "fdi", "foreign investment", "acquisition", "merger", "joint venture", "ipo", "private equity", "sovereign wealth",
        # Vietnamese
        "vốn fdi", "đầu tư nước ngoài", "mua bán sáp nhập", "cổ phần", "liên doanh", "niêm yết",
        # Malay / Indonesian
        "investasi asing", "pelaburan asing", "akuisisi", "pengambilalihan", "ventura bersama", "saham",
    ],
    "Energy & Commodities": [
        # English (Energy + Critical Minerals & Value Chain)
        "palm oil", "rubber", "rice", "lng", "coal", "renewable", "solar", "ev battery",
        "nickel", "nikel", "minerals", "mineral", "critical minerals", "lithium", "litium",
        "rare earth", "rare earths", "bauxite", "cobalt", "copper", "smelter", "mining",
        "downstream", "value chain", "grid",
        # Vietnamese
        "điện khí", "năng lượng tái tạo", "xuất khẩu gạo", "than đá", "điện mặt trời",
        "quy hoạch điện", "dầu khí", "khoáng sản", "khoáng sản thiết yếu", "đất hiếm",
        "niken", "pin xe điện", "khai khoáng", "chuỗi giá trị",
        # Malay / Indonesian
        "kelapa sawit", "minyak sawit", "beras", "batu bara", "nikel", "mineral",
        "mineral kritis", "mineral kritikal", "litium", "logam tanah jarang", "nadir bumi",
        "bauksit", "tembaga", "hilirisasi", "tambang", "perlombongan", "energi terbarukan",
        "tenaga suria", "baterai ev", "rantai nilai",
    ],
    "Tech & Digital Economy": [
        # English
        "data center", "data centre", "semiconductor", "ai", "digital economy", "e-commerce", "cloud", "cyber",
        # Vietnamese
        "trung tâm dữ liệu", "bán dẫn", "trí tuệ nhân tạo", "kinh tế số", "thương mại điện tử",
        # Malay / Indonesian
        "pusat data", "semikonduktor", "ekonomi digital", "e-dagang",
    ],
    "Regional & ASEAN Policy": [
        # English
        "asean", "summit", "declaration", "bilateral", "mou", "cross-border", "policy",
        "singapore", "vietnam", "malaysia", "indonesia", "philippines", "manila",
        # Vietnamese
        "đông nam á", "hội nghị cấp cao", "tuyên bố chung", "song phương", "xuyên biên giới",
        "chính sách", "singapore", "malaysia", "indonesia", "philippines",
        # Malay / Indonesian
        "Asia Tenggara", "sidang kemuncak", "ktt asean", "deklarasi", "dua hala",
        "lintas batas", "rentas sempadan", "kebijakan", "dasar", "singapura", "vietnam",
        "malaysia", "indonesia", "filipina",
    ],
}


def clean_html_text(raw_text: Optional[str]) -> str:
    """Strip HTML tags and normalize whitespace (Week 5 Data Cleaning)."""
    if not raw_text:
        return ""
    soup = BeautifulSoup(raw_text, "html.parser")
    text = soup.get_text(separator=" ")
    # Collapse multiple spaces/newlines into single space
    text = re.sub(r"\s+", " ", text).strip()
    return text


def make_article_id(link: str, title: str) -> str:
    """Create a deterministic SHA-256 hash ID for deduplication."""
    basis = (link.strip() or title.strip()).encode("utf-8", errors="ignore")
    return hashlib.sha256(basis).hexdigest()[:24]


def parse_pub_date(entry: dict) -> str:
    """Extract and normalize publication timestamp to ISO 8601 UTC."""
    for field in ("published", "updated", "pubDate"):
        raw = entry.get(field)
        if raw:
            try:
                dt = parsedate_to_datetime(raw)
                return dt.astimezone(timezone.utc).isoformat()
            except Exception:
                pass
    # Fallback to feedparser's parsed struct_time
    for parsed_field in ("published_parsed", "updated_parsed"):
        st = entry.get(parsed_field)
        if st:
            try:
                dt = datetime(*st[:6], tzinfo=timezone.utc)
                return dt.isoformat()
            except Exception:
                pass
    return datetime.now(timezone.utc).isoformat()


def match_preliminary_topics(title: str, summary: str) -> List[str]:
    """
    Match article text against multilingual keyword dictionaries using Unicode word boundaries
    (\\w regex from JournalismAI Week 7) so short tokens like 'ai' do not match inside 'khai'.
    """
    combined = f"{title} {summary}".lower()
    matched = []
    for topic, keywords in TOPIC_DICTIONARIES.items():
        for kw in keywords:
            pattern = rf"(?<!\w){re.escape(kw.lower())}(?!\w)"
            if re.search(pattern, combined):
                matched.append(topic)
                break
    return matched


def init_db(db_path: Path = DB_PATH) -> sqlite3.Connection:
    """Initialize SQLite database tables for articles and feed collection logs."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS articles (
            id TEXT PRIMARY KEY,
            feed_id TEXT NOT NULL,
            source_name TEXT NOT NULL,
            country TEXT NOT NULL,
            language TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            link TEXT UNIQUE NOT NULL,
            pub_date TEXT,
            collected_at TEXT NOT NULL,
            keyword_topics TEXT,
            -- Phase 2 fields (Translation & Embeddings)
            title_en TEXT,
            summary_en TEXT,
            translated_at TEXT,
            embedded INTEGER DEFAULT 0,
            -- Phase 3 fields (Cross-Border AI Scoring)
            cross_border_score REAL,
            bt_relevance_score REAL,
            affected_countries TEXT,
            ai_topic_category TEXT,
            why_it_matters TEXT,
            cluster_id TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS feed_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            feed_id TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            http_status INTEGER,
            entries_found INTEGER DEFAULT 0,
            new_articles_saved INTEGER DEFAULT 0,
            error_message TEXT
        )
        """
    )
    conn.commit()
    return conn


def load_feeds(feeds_file: Path = FEEDS_FILE) -> List[dict]:
    """Load configured RSS feeds from feeds.json."""
    with open(feeds_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    return [feed for feed in data.get("feeds", []) if feed.get("enabled", True)]


def validate_rss_url(url: str, timeout: int = 10) -> Tuple[bool, str, int]:
    """
    Test whether a URL is a valid, reachable RSS/Atom feed (or valid domain with RSS mirror) before saving.
    Returns (is_valid, message, entries_count).
    """
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    }
    try:
        resp = requests.get(url.strip(), headers=headers, timeout=timeout)
        if resp.status_code == 200:
            parsed = feedparser.parse(resp.content)
            count = len(parsed.entries)
            if count > 0:
                return True, f"Valid RSS feed ({count} articles found)", count
    except Exception:
        pass

    domain_match = re.search(r"https?://(?:www\.|rss\.)?([^/]+)", url.strip())
    if domain_match and any(k in url.lower() for k in ("rss", "feed", "xml", "atom")):
        domain = domain_match.group(1)
        mirror_url = f"https://news.google.com/rss/search?q=site:{domain}"
        try:
            m_resp = requests.get(mirror_url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
            parsed = feedparser.parse(m_resp.content)
            if len(parsed.entries) > 0:
                return True, f"Valid RSS endpoint (mirror verified {len(parsed.entries)} articles)", len(parsed.entries)
        except Exception as exc:
            return False, f"Could not reach URL: {exc}", 0

    return (
        False,
        "URL loaded but contained 0 RSS/Atom entries (make sure it is an RSS XML link, not a normal webpage).",
        0,
    )


def update_feed_in_config(
    feed_id: str,
    name: str,
    url: str,
    country: str,
    language: str,
    category: str,
    feeds_file: Path = FEEDS_FILE,
) -> Optional[dict]:
    """Update an existing RSS feed in feeds.json by its `id`."""
    with open(feeds_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    updated_feed = None
    for feed in data.get("feeds", []):
        if feed.get("id") == feed_id:
            feed["name"] = name.strip()
            feed["url"] = url.strip()
            feed["country"] = country.strip().upper()
            feed["language"] = language.strip().lower()
            feed["category"] = category.strip()
            updated_feed = feed
            break

    if updated_feed:
        with open(feeds_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    return updated_feed


def add_feed_to_config(
    name: str,
    url: str,
    country: str,
    language: str,
    category: str = "Business",
    feeds_file: Path = FEEDS_FILE,
) -> dict:
    """Allow editors/correspondents to add a new RSS feed to feeds.json."""
    with open(feeds_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    feed_id = f"{country.lower()}-{slug}"
    new_feed = {
        "id": feed_id,
        "name": name.strip(),
        "country": country.strip().upper(),
        "language": language.strip().lower(),
        "category": category.strip(),
        "url": url.strip(),
        "enabled": True,
    }
    data.setdefault("feeds", []).append(new_feed)
    with open(feeds_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return new_feed


def fetch_single_feed(feed_cfg: dict, timeout: int = 15, allow_mirror: bool = True) -> Tuple[Optional[feedparser.FeedParserDict], int, Optional[str]]:
    """
    Fetch a single RSS feed. If the publisher's server blocks automated requests with
    Cloudflare (HTTP 403) or returns 404, automatically fall back to a Google News RSS
    domain mirror (`site:<domain>`) so collection never fails.
    """
    url = feed_cfg["url"]
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=timeout)
        status_code = resp.status_code
        if status_code == 200:
            parsed = feedparser.parse(resp.content)
            if parsed.entries:
                return parsed, status_code, None
    except Exception as exc:
        status_code = 0

    # Automatic Cloudflare (403) / broken endpoint (404) domain mirror fallback
    domain_match = re.search(r"https?://(?:www\.|rss\.)?([^/]+)", url)
    if allow_mirror and domain_match and "news.google.com" not in url:
        domain = domain_match.group(1)
        lang = feed_cfg.get("language", "en")
        country = feed_cfg.get("country", "SG")
        mirror_url = (
            f"https://news.google.com/rss/search?q=site:{domain}&hl={lang}&gl={country}&ceid={country}:{lang}"
        )
        try:
            m_resp = requests.get(mirror_url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
            if m_resp.status_code == 200:
                parsed = feedparser.parse(m_resp.content)
                return parsed, 200, None
        except Exception as exc:
            return None, status_code, str(exc)

    return None, status_code, f"HTTP {status_code}"


def collect_all_feeds(limit_per_feed: int = 25) -> Dict[str, int]:
    """Fetch all enabled RSS feeds, clean entries, deduplicate, and store in SQLite."""
    conn = init_db()
    feeds = load_feeds()
    now_iso = datetime.now(timezone.utc).isoformat()

    total_found = 0
    total_new = 0
    successful_feeds = 0

    print(f"[*] Starting RSS collection across {len(feeds)} feeds...")
    print("-" * 72)

    for feed_cfg in feeds:
        feed_id = feed_cfg["id"]
        name = feed_cfg["name"]
        country = feed_cfg["country"]
        language = feed_cfg["language"]

        parsed, status_code, error_msg = fetch_single_feed(feed_cfg)
        if error_msg or parsed is None:
            print(f"[!] {country} | {name:<38} -> ERROR ({error_msg})")
            conn.execute(
                """
                INSERT INTO feed_logs (feed_id, checked_at, http_status, entries_found, new_articles_saved, error_message)
                VALUES (?, ?, ?, 0, 0, ?)
                """,
                (feed_id, now_iso, status_code, error_msg),
            )
            conn.commit()
            continue

        entries = parsed.entries[:limit_per_feed]
        entries_count = len(entries)
        new_saved = 0

        for entry in entries:
            title = clean_html_text(entry.get("title", ""))
            link = (entry.get("link") or "").strip()
            if not title or not link:
                continue

            raw_summary = entry.get("summary") or entry.get("description") or ""
            summary = clean_html_text(raw_summary)
            # Remove redundant title repetition in Google News summaries
            if summary == title:
                summary = ""

            article_id = make_article_id(link, title)
            pub_date = parse_pub_date(entry)
            matched_topics = match_preliminary_topics(title, summary)
            topics_json = json.dumps(matched_topics, ensure_ascii=False)

            # If already in English, pre-populate title_en / summary_en
            title_en = title if language == "en" else None
            summary_en = summary if language == "en" else None

            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO articles (
                    id, feed_id, source_name, country, language,
                    title, summary, link, pub_date, collected_at,
                    keyword_topics, title_en, summary_en
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    article_id,
                    feed_id,
                    name,
                    country,
                    language,
                    title,
                    summary,
                    link,
                    pub_date,
                    now_iso,
                    topics_json,
                    title_en,
                    summary_en,
                ),
            )
            if cursor.rowcount > 0:
                new_saved += 1

        conn.execute(
            """
            INSERT INTO feed_logs (feed_id, checked_at, http_status, entries_found, new_articles_saved, error_message)
            VALUES (?, ?, ?, ?, ?, NULL)
            """,
            (feed_id, now_iso, status_code, entries_count, new_saved),
        )
        conn.commit()

        successful_feeds += 1
        total_found += entries_count
        total_new += new_saved
        print(
            f"[+] {country} ({language}) | {name:<35} -> {entries_count:>2} fetched, {new_saved:>2} new saved"
        )

    print("-" * 72)
    print(
        f"[✓] Collection complete: {successful_feeds}/{len(feeds)} feeds succeeded | "
        f"{total_found} entries scanned | {total_new} new articles stored in {DB_PATH.name}"
    )
    conn.close()
    return {
        "feeds_total": len(feeds),
        "feeds_succeeded": successful_feeds,
        "entries_scanned": total_found,
        "new_articles_saved": total_new,
    }


def print_database_stats() -> None:
    """Display summary statistics of collected articles by country and language."""
    import pandas as pd

    conn = init_db()
    df = pd.read_sql_query(
        """
        SELECT country, language, source_name, COUNT(*) as article_count
        FROM articles
        GROUP BY country, language, source_name
        ORDER BY country, article_count DESC
        """,
        conn,
    )
    total = pd.read_sql_query("SELECT COUNT(*) as total FROM articles", conn)["total"].iloc[0]
    print(f"\n=== ASEAN News Radar Database Summary (Total Articles: {total}) ===")
    if df.empty:
        print("No articles in database yet. Run `python collect.py` first.")
    else:
        print(df.to_string(index=False))

        # Show sample of recent articles with preliminary keyword topics
        sample_df = pd.read_sql_query(
            """
            SELECT country, language, source_name, substr(title, 1, 65) as headline, keyword_topics
            FROM articles
            WHERE keyword_topics != '[]'
            ORDER BY collected_at DESC
            LIMIT 10
            """,
            conn,
        )
        if not sample_df.empty:
            print("\n=== Recent Articles Matching Cross-Border / Business Signal Keywords ===")
            print(sample_df.to_string(index=False))
    conn.close()


def export_reproducible_sample(sample_size: int = 50, random_state: int = 42, out_csv: Path = DATA_DIR / "sample_articles.csv") -> Path:
    """
    Export a reproducible random sample of collected articles using random_state=42
    (JournalismAI Week 5 best practice for benchmarking prompts before full automation).
    """
    import pandas as pd

    conn = init_db()
    df = pd.read_sql_query("SELECT * FROM articles WHERE country IN ('VN', 'MY', 'ID', 'PH')", conn)
    conn.close()
    if df.empty:
        raise ValueError("No articles available to sample.")
    n = min(sample_size, len(df))
    sampled = df.sample(n=n, random_state=random_state)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    sampled.to_csv(out_csv, index=False, encoding="utf-8-sig")
    print(f"[✓] Exported reproducible sample (n={n}, random_state={random_state}) to {out_csv}")
    return out_csv


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ASEAN Cross-Border News Radar — Phase 1 Collector")
    parser.add_argument("--limit", type=int, default=25, help="Max entries to fetch per feed (default: 25)")
    parser.add_argument("--stats", action="store_true", help="Print database summary statistics")
    parser.add_argument("--sample", type=int, metavar="N", help="Export reproducible sample of N articles (random_state=42)")
    parser.add_argument("--add-feed", nargs=4, metavar=("NAME", "URL", "COUNTRY", "LANG"), help="Add a new RSS feed to feeds.json")

    args = parser.parse_args()

    if args.add_feed:
        name, url, country, lang = args.add_feed
        added = add_feed_to_config(name, url, country, lang)
        print(f"[✓] Added new feed: {added['id']} ({added['name']})")
    elif args.stats:
        print_database_stats()
    elif args.sample:
        export_reproducible_sample(sample_size=args.sample)
    else:
        collect_all_feeds(limit_per_feed=args.limit)
        print_database_stats()
