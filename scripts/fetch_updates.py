"""
CA Pulse — Automated Daily Regulatory Feed Fetcher
--------------------------------------------------
Uses only Python's built-in standard library (zero external pip dependencies)
so it runs reliably and free on GitHub Actions every morning at 8:00 AM IST.

How it works:
1. Loads existing updates from `updates.json` (preserving curated entries).
2. Fetches targeted Google News RSS feeds for official Indian CA regulatory
   authorities (CBDT / Income Tax, CBIC / GSTN, MCA, and ICAI).
3. Deduplicates by normalized title & URL, tags client types and timeline,
   and prepends any fresh items to `updates.json` (capped at 60 items).
"""

import email.utils
import hashlib
import html
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

UPDATES_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "updates.json")
MAX_ITEMS = 60
ITEMS_PER_FEED = 5
REQUEST_TIMEOUT = 15

# Targeted RSS feeds focused on Indian statutory notifications and advisories
RSS_FEEDS = [
    {
        "category": "Income Tax",
        "query": "CBDT notification OR circular OR Income Tax Act 2025 India",
        "default_applies_to": "Income Tax assessees & tax practitioners",
        "default_clients": ["SME / MSME", "Corporate / Ind AS"],
    },
    {
        "category": "GST",
        "query": "CBIC GST notification OR GSTN advisory India",
        "default_applies_to": "GST registered taxpayers & ERP/compliance teams",
        "default_clients": ["SME / MSME", "Exporters", "Corporate / Ind AS"],
    },
    {
        "category": "MCA",
        "query": "MCA circular OR Ind AS OR ROC filing extension India",
        "default_applies_to": "Companies, LLPs & statutory auditors",
        "default_clients": ["Corporate / Ind AS", "Audit Firms"],
    },
    {
        "category": "CA Tech & ICAI",
        "query": "ICAI announcement OR Peer Review OR auditing standard India",
        "default_applies_to": "Practising CA firms & ICAI members",
        "default_clients": ["Audit Firms"],
    },
]


def clean_html_text(raw_text: str) -> str:
    """Strip HTML tags and normalize whitespace."""
    if not raw_text:
        return ""
    unescaped = html.unescape(raw_text)
    no_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return re.sub(r"\s+", " ", no_tags).strip()


def normalize_key(text: str) -> str:
    """Create a normalized comparison key for deduplication."""
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def parse_pub_date(pub_date_str: str) -> tuple[str, str]:
    """Convert RFC-2822 RSS pubDate into (YYYY-MM-DD, 'DD Mon YYYY')."""
    try:
        dt = email.utils.parsedate_to_datetime(pub_date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%d %b %Y")
    except Exception:
        now = datetime.now(timezone.utc)
        return now.strftime("%Y-%m-%d"), now.strftime("%d %b %Y")


def infer_timeline(title: str, summary: str) -> str:
    """Classify an update as Future or Latest based on forward-looking keywords."""
    combined = f"{title} {summary}".lower()
    if re.search(r"\b(from april|w\.e\.f|effective from|upcoming|extended till|deadline|2027|2028)\b", combined):
        # Only mark Future if it refers to an upcoming rollout rather than past completion
        if re.search(r"\b(upcoming|from april|w\.e\.f|effective from|extended till)\b", combined):
            return "Future"
    return "Latest"


def extract_keywords(title: str, category: str) -> list[str]:
    """Generate clean search keywords for the portal's prompt search bar."""
    stop_words = {
        "the", "and", "for", "with", "from", "that", "this", "india",
        "news", "today", "says", "under", "into", "over", "after", "about"
    }
    words = re.findall(r"[a-zA-Z0-9\-]{3,}", title.lower())
    unique = []
    for w in [category.lower()] + words:
        if w not in stop_words and w not in unique:
            unique.append(w)
    return unique[:10]


def fetch_rss_items(feed_cfg: dict) -> list[dict]:
    """Fetch and parse RSS XML items for a single regulatory category."""
    encoded_query = urllib.parse.quote_plus(feed_cfg["query"])
    rss_url = f"https://news.google.com/rss/search?q={encoded_query}&hl=en-IN&gl=IN&ceid=IN:en"

    req = urllib.request.Request(
        rss_url,
        headers={"User-Agent": "CA-Pulse-Updater/1.0 (+https://github.com)"},
    )

    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as response:
            xml_bytes = response.read()
    except Exception as exc:
        print(f"[WARN] Failed to fetch feed for {feed_cfg['category']}: {exc}")
        return []

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        print(f"[WARN] XML parse error for {feed_cfg['category']}: {exc}")
        return []

    parsed_items = []
    for item_el in root.findall("./channel/item")[:ITEMS_PER_FEED]:
        raw_title = clean_html_text(item_el.findtext("title", ""))
        link = (item_el.findtext("link") or "").strip()
        pub_date = (item_el.findtext("pubDate") or "").strip()
        raw_desc = clean_html_text(item_el.findtext("description", ""))
        source_el = item_el.find("source")
        source_name = clean_html_text(source_el.text) if source_el is not None and source_el.text else "Regulatory News Feed"

        if not raw_title or not link:
            continue

        # Remove trailing " - Source Name" often appended by Google News titles
        clean_title = re.sub(r"\s+-\s+[^-]+$", "", raw_title).strip()
        issue_date, issue_label = parse_pub_date(pub_date)
        summary_text = raw_desc if len(raw_desc) > len(clean_title) + 15 else (
            f"{clean_title}. Published via {source_name} — verify full text on the official portal."
        )

        # Short deterministic ID based on category + normalized title
        digest = hashlib.sha1(normalize_key(clean_title).encode("utf-8")).hexdigest()[:8].upper()
        prefix = {
            "Income Tax": "IT",
            "GST": "GST",
            "MCA": "MCA",
            "CA Tech & ICAI": "TECH",
        }.get(feed_cfg["category"], "AUTO")

        timeline = infer_timeline(clean_title, summary_text)

        parsed_items.append({
            "id": f"{prefix}-AUTO-{digest}",
            "category": feed_cfg["category"],
            "timeline": timeline,
            "title": clean_title,
            "refNo": f"Auto-Detected Alert ({source_name})",
            "issueDate": issue_date,
            "issueLabel": issue_label,
            "effectiveDate": issue_date,
            "effectiveLabel": f"Reported {issue_label} (Verify Official Circular)",
            "appliesTo": feed_cfg["default_applies_to"],
            "summary": summary_text[:360],
            "actionPoint": "Review the official circular/notification link and assess applicability for impacted client groups.",
            "riskNote": "Confirm exact statutory effective date and penalty clauses from the primary government notification before advising clients.",
            "sourceName": source_name,
            "sourceUrl": link,
            "clientTypes": feed_cfg["default_clients"],
            "keywords": extract_keywords(clean_title, feed_cfg["category"]),
        })

    return parsed_items


def load_existing_updates() -> list[dict]:
    """Safely load existing updates.json or return an empty list."""
    if not os.path.exists(UPDATES_FILE):
        return []
    try:
        with open(UPDATES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception as exc:
        print(f"[WARN] Could not read existing updates.json: {exc}")
        return []


def main() -> None:
    existing = load_existing_updates()
    seen_ids = {item.get("id") for item in existing if item.get("id")}
    seen_titles = {normalize_key(item.get("title", "")) for item in existing}
    seen_urls = {item.get("sourceUrl", "").strip() for item in existing}

    newly_added = []
    for feed_cfg in RSS_FEEDS:
        for candidate in fetch_rss_items(feed_cfg):
            title_key = normalize_key(candidate["title"])
            if (
                candidate["id"] in seen_ids
                or title_key in seen_titles
                or candidate["sourceUrl"] in seen_urls
            ):
                continue
            seen_ids.add(candidate["id"])
            seen_titles.add(title_key)
            seen_urls.add(candidate["sourceUrl"])
            newly_added.append(candidate)

    if not newly_added:
        print("[INFO] No brand-new regulatory updates detected today.")
        return

    # Prepend new items and sort newest first while capping total size
    combined = newly_added + existing
    combined.sort(key=lambda x: x.get("issueDate", ""), reverse=True)
    combined = combined[:MAX_ITEMS]

    with open(UPDATES_FILE, "w", encoding="utf-8") as f:
        json.dump(combined, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(f"[OK] Added {len(newly_added)} new update(s). Total saved: {len(combined)}.")


if __name__ == "__main__":
    main()
