"""
Ekayan Info Portal - AI Scraper
================================
This script reads website URLs from sources.json, fetches their content,
and uses the Gemini API to extract upcoming opportunities (admissions,
scholarships, fellowships, jobs). Results go into pending.json for the
Ekayan team to review and approve via the Admin Panel.

Usage:
    1. Add your GEMINI_API_KEY below (or set as environment variable)
    2. Add website URLs to sources.json
    3. Run: python scraper.py
    4. Open admin.html → "Review Queue" tab to approve/reject items

Requirements:
    pip install requests google-generativeai beautifulsoup4
"""

import json
import os
import re
import time
import argparse
from urllib.parse import urljoin, urlparse, parse_qsl, urlencode, urlunparse
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
import uuid
from datetime import datetime, date
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from google import genai
import sys

# Force Windows console to encode output in UTF-8 to prevent emoji crash (charmap codec errors)
if sys.platform.startswith('win'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

# ─────────────────────────────────────────────
#  CONFIG — Add your Gemini API key here
# ─────────────────────────────────────────────
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

# Toggle this to True when you want to sync opportunities to Supabase cloud database
USE_SUPABASE = True
import db

SOURCES_FILE = "sources.json"
PENDING_FILE = "pending.json"
DRY_RUN_REPORT_FILE = "dry_run_report.json"

def get_today_ist() -> date:
    """Return current date in Asia/Kolkata timezone."""
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()

TODAY_DATE = get_today_ist()
TODAY = TODAY_DATE.strftime("%Y-%m-%d")

_DOMAIN_LAST_REQUEST = {}

def _wait_for_domain(url: str, min_interval_sec: float = 1.5) -> None:
    """Apply per-domain rate limiting before issuing an HTTP request."""
    if not url or min_interval_sec <= 0:
        return
    try:
        domain = urlparse(url).netloc.lower()
    except Exception:
        domain = ""
    if not domain:
        return
    now = time.monotonic()
    last = _DOMAIN_LAST_REQUEST.get(domain)
    if last is not None:
        elapsed = now - last
        if elapsed < min_interval_sec:
            time.sleep(min_interval_sec - elapsed)
    _DOMAIN_LAST_REQUEST[domain] = time.monotonic()


_TRACKING_PARAMS = {"fbclid", "gclid", "ref", "source", "mc_cid", "mc_eid"}
_SCHEMELESS_HOST_RE = re.compile(r"^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+(:[0-9]{1,5})?(/.*)?$")


def sanitize_http_url(raw_url: str) -> str:
    """Validate and normalize an http(s) URL; reject javascript:/data:/file: and invalid schemes."""
    if not raw_url or not isinstance(raw_url, str):
        return ""
    trimmed = raw_url.strip()
    if not trimmed or trimmed == "#" or any(ch.isspace() or ch in '<>"\'`' for ch in trimmed):
        return ""
    has_scheme = bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", trimmed))
    candidate = trimmed
    if not has_scheme:
        if not _SCHEMELESS_HOST_RE.fullmatch(trimmed):
            return ""
        candidate = f"https://{trimmed}"
    try:
        parsed = urlparse(candidate)
        if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
            return candidate
    except Exception:
        pass
    return ""


def is_safe_http_url(raw_url: str) -> bool:
    """Return True if raw_url is a safe http:// or https:// URL (or valid scheme-less host)."""
    return bool(sanitize_http_url(raw_url))

def canonicalize_url(url: str) -> str:
    """Normalize URL for deduplication by stripping tracking params, fragments, and trailing slashes."""
    if not url:
        return ""
    raw = str(url).strip()
    try:
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return raw.lower().rstrip("/")
        filtered_qs = [
            (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
        ]
        clean_path = parsed.path.rstrip("/") or "/"
        return urlunparse((
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            clean_path,
            "",
            urlencode(filtered_qs),
            ""
        ))
    except Exception:
        return raw.lower().rstrip("/")


_SIDEBAR_PATTERN = re.compile(
    r"(sidebar|related|recommended|trending|widget|advert|promo|banner|comments|footer|newsletter)",
    re.IGNORECASE
)
_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12
}
_TRUSTED_APP_DOMAINS = {
    "forms.gle", "docs.google.com", "buddy4study.com", "www.buddy4study.com",
    "mahadbt.maharashtra.gov.in", "aglasem.com", "www.aglasem.com",
    "careers360.com", "school.careers360.com", "devnetjobsindia.org",
    "www.devnetjobsindia.org", "internshala.com", "www.internshala.com"
}
_STOPWORDS = {
    "with", "from", "that", "this", "for", "and", "the", "india", "indian",
    "scholarship", "scholarships", "admission", "admissions", "fellowship",
    "fellowships", "program", "programme", "scheme", "yojana", "school",
    "university", "college", "institute", "exam", "exams", "entrance", "test",
    "portal", "apply", "online", "form", "latest", "updates", "details",
    "student", "students", "announces", "new", "all", "get", "how", "who",
    "out", "are", "was", "you", "can", "not", "its", "per", "via",
    "2023", "2024", "2025", "2026", "2027", "2028"
}
_LAST_FETCHED_HEADING_BY_URL = {}


def extract_page_heading_from_html(html_content: str) -> str:
    """Extract <title> and first <h1> text from raw HTML for title-vs-link consistency checks."""
    if not html_content:
        return ""
    soup = BeautifulSoup(html_content, "html.parser")
    parts = []
    if soup.title and soup.title.string:
        parts.append(soup.title.string.strip())
    h1 = soup.find("h1")
    if h1:
        h1_text = h1.get_text(" ", strip=True)
        if h1_text:
            parts.append(h1_text)
    return " ".join(parts).strip()


def _distinctive_tokens(text: str) -> set:
    """Return distinctive 3+ char lowercase tokens excluding generic/year stopwords."""
    if not text:
        return set()
    return {t for t in re.findall(r"[a-z0-9]{3,}", text.lower()) if t not in _STOPWORDS}


def _html_to_clean_text(html_content: str, base_url: str, content_selector: str = None) -> str:
    """Extract clean main-content text from HTML, stripping sidebars/ads with body fallback."""
    if not html_content:
        return ""
    if base_url:
        heading = extract_page_heading_from_html(html_content)
        if heading:
            _LAST_FETCHED_HEADING_BY_URL[base_url] = heading
        else:
            _LAST_FETCHED_HEADING_BY_URL.pop(base_url, None)
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "form", "noscript"]):
        tag.decompose()
    for el in list(soup.find_all(True)):
        if getattr(el, "attrs", None) is None:
            continue
        classes = " ".join(el.get("class") or [])
        el_id = str(el.get("id") or "")
        if _SIDEBAR_PATTERN.search(classes) or _SIDEBAR_PATTERN.search(el_id):
            el.decompose()

    def _extract_from(node) -> str:
        node_copy = BeautifulSoup(str(node), "html.parser")
        for a in node_copy.find_all("a", href=True):
            href = a["href"].strip()
            if href and not href.startswith("#") and "javascript:" not in href.lower():
                a.replace_with(f"{a.get_text()} (Link: {urljoin(base_url, href)})")
        return node_copy.get_text(separator="\n", strip=True)

    candidates = []
    if content_selector:
        sel = soup.select_one(content_selector)
        if sel:
            candidates.append(sel)
    for tag_name in ("article", "main"):
        found = soup.find(tag_name)
        if found:
            candidates.append(found)

    for cand in candidates:
        cand_text = _extract_from(cand)
        if len(cand_text) >= 400:
            return cand_text[:15000]

    body_node = soup.body or soup
    return _extract_from(body_node)[:15000]


def _is_trusted_app_domain(netloc: str) -> bool:
    host = (netloc or "").lower().split(":")[0]
    if host in _TRUSTED_APP_DOMAINS:
        return True
    return host.endswith((".gov.in", ".ac.in", ".edu.in", ".nic.in"))


def filter_valid_opportunity(item: dict, scan_url: str, today_date: date = None, multi_item: bool = False, page_heading: str = "") -> tuple:
    """
    Validate an extracted opportunity deterministically.
    Returns (is_valid: bool, reason: str, needs_review: bool).
    Flag-only on title/link mismatch (never hard-rejects); a skipped check does not mark verified.
    """
    today_d = today_date or get_today_ist()
    title = str(item.get("title") or "").strip()
    desc = str(item.get("description") or "").strip()
    link = str(item.get("link") or "").strip()
    raw_deadline = item.get("deadline")

    # 1. Explicit deadline check
    if raw_deadline and str(raw_deadline).strip().lower() not in ("", "null", "none"):
        m = re.search(r"\d{4}-\d{2}-\d{2}", str(raw_deadline))
        if m:
            try:
                dl_date = datetime.strptime(m.group(0), "%Y-%m-%d").date()
                if dl_date < today_d:
                    return (False, "deadline_past", False)
            except ValueError:
                pass

    # 2. Stale-year guard when deadline is missing/rolling
    has_deadline = bool(raw_deadline and str(raw_deadline).strip().lower() not in ("", "null", "none"))
    if not has_deadline:
        title_and_url = f"{title} {link}"
        for yr_str in re.findall(r"\b(20\d{2})\b", title_and_url):
            yr = int(yr_str)
            if 2020 <= yr < today_d.year:
                return (False, f"stale_year_{yr}", False)

        # Check closed month+year mentions in title/description (e.g. "April 2026" when today is Dec 2026)
        combined = f"{title} {desc}".lower()
        future_year_present = any(int(y) > today_d.year for y in re.findall(r"\b(20\d{2})\b", combined))
        if not future_year_present:
            month_matches = re.findall(
                r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(20\d{2})\b",
                combined
            )
            if month_matches:
                parsed_ym = [(_MONTH_MAP[m], int(y)) for m, y in month_matches if m in _MONTH_MAP]
                if parsed_ym and all((y, m) < (today_d.year, today_d.month) for m, y in parsed_ym):
                    return (False, "closed_month_cycle", False)

    # 3. Title vs. page <title>/<h1> and URL-slug mismatch check (flag-only, never drops)
    needs_review = False
    title_tokens = _distinctive_tokens(title)

    # 3a. Single-article pages: compare extracted title against fetched page <title>/<h1>
    # Applies to ALL domains (including trusted domains; never exempted from page-title check).
    if not multi_item:
        heading_tokens = _distinctive_tokens(page_heading)
        if title_tokens and heading_tokens and not (title_tokens & heading_tokens):
            needs_review = True

    # 3b. URL-slug check on non-trusted domains (checks link's own slug and scan_url slug)
    if not needs_review and link.startswith("http"):
        try:
            link_host = urlparse(link).netloc
        except Exception:
            link_host = ""
        if not _is_trusted_app_domain(link_host):
            link_slug_tokens = _distinctive_tokens(urlparse(link).path)
            if title_tokens and link_slug_tokens and not (title_tokens & link_slug_tokens):
                needs_review = True
            elif canonicalize_url(link) != canonicalize_url(scan_url):
                scan_slug_tokens = _distinctive_tokens(urlparse(scan_url).path)
                title_compact = re.sub(r"[^a-z0-9]", "", title.lower())
                if title_tokens and scan_slug_tokens and not (
                    (title_tokens & scan_slug_tokens)
                    or any(tok in title_compact for tok in scan_slug_tokens)
                ):
                    needs_review = True

    return (True, "verify_link_mismatch" if needs_review else "ok", needs_review)

from difflib import SequenceMatcher

def is_similar_title(title_a: str, title_b: str) -> bool:
    """Returns True if two titles are near-duplicates."""
    a = title_a.lower().strip()
    b = title_b.lower().strip()
    
    if a == b:
        return True
        
    for suffix in [" - buddy4study", " - careers360", " - shiksha", " scholarship"]:
        if a + suffix == b or b + suffix == a:
            return True
            
    # Substring matching (e.g. "Doctoral Research Grants" and "Al Qasimi Foundation Doctoral Research Grants")
    # To prevent generic matches on small common phrases, the shorter string must be at least 20 chars
    if len(a) >= 20 and len(b) >= 20:
        if a in b or b in a:
            return True
            
    ratio = SequenceMatcher(None, a, b).ratio()
    threshold = 0.90 if min(len(a), len(b)) < 25 else 0.85
    
    if ratio >= threshold:
        if len(a) == len(b) and a[:-1] == b[:-1] and a[-1] != b[-1]:
            if a[-1].isalnum() or b[-1].isalnum():
                return False
        return True
        
    return False

# ─────────────────────────────────────────────
#  SETUP GEMINI CLIENT & SUPABASE HELPERS
# ─────────────────────────────────────────────
ai_client = None
if GEMINI_API_KEY and GEMINI_API_KEY != "YOUR_GEMINI_API_KEY_HERE":
    ai_client = genai.Client(api_key=GEMINI_API_KEY)


def get_existing_opportunities_from_supabase() -> tuple:
    """Fetch existing titles and links/source_urls from Supabase to prevent duplicates."""
    if not USE_SUPABASE:
        return set(), set()
    return db.get_existing_opportunities_from_supabase()


def push_to_supabase(opportunities: list) -> None:
    """Push opportunities directly to the Supabase opportunities table using db service-role client."""
    if not USE_SUPABASE:
        return
    if db.save_pending(opportunities):
        print(f"   ☁ Synced {len(opportunities)} items to Supabase cloud.")

EXTRACTION_PROMPT = """
You are an assistant helping an Indian NGO called Ekayan Foundation find opportunities for underprivileged youth.

Below is the text content of a webpage. Extract ALL upcoming opportunities (admissions, scholarships, fellowships, or job openings) that are still open or have future deadlines, AND match Ekayan Foundation's target geography.

CRITICAL RELEVANCE RULES:
1. ADMISSIONS & SCHOLARSHIPS: ONLY include opportunities specifically for Maharashtra / Pune (or national/all-India opportunities that Maharashtra students are eligible for). You MUST SKIP state-specific admissions or scholarships restricted to other Indian states (e.g., UP only, Rajasthan only, Andhra Pradesh only, Bihar only, etc.), and SKIP expensive study-abroad programs that are not financially viable for underprivileged youth.
2. FELLOWSHIPS & JOBS: Prioritize opportunities in Pune, Mumbai, and Maharashtra (or remote/pan-India roles open to Maharashtra candidates). Strong out-of-state national fellowships/jobs may also be included if relevant to Indian youth.
3. NON-INDIA: Skip any opportunity restricted to a foreign country/region outside India (e.g., US only, Canada only, UK residents only).
4. FRESHNESS: SKIP any opportunity from past years (2023, 2024, 2025, or earlier 2026 cycles whose application window has already closed), even if no exact deadline date is printed. Only extract active/upcoming 2026-2027 opportunities.
5. MAIN CONTENT ONLY: Ignore sidebar ads, "Related Articles", or sponsored banners. Extract only genuine admissions, scholarships, fellowships, or job openings from the main page content, and ensure "link" matches that opportunity itself.

For each opportunity found, return a JSON array with objects using exactly this structure:
{{
  "title": "Name of the opportunity",
  "category": "admissions" | "scholarships" | "fellowships" | "jobs",
  "organization": "Name of the offering institution/company",
  "deadline": "YYYY-MM-DD format, or null if not found",
  "description": "Structured ad-free summary (4-6 lines) covering: Eligibility, Benefits/Stipend/Salary, Required Documents (if mentioned), and How to Apply",
  "link": "Direct application or info URL if available, else the source URL"
}}

Today's date is {today}. Only include opportunities with deadlines in the FUTURE (after today), or where no deadline was mentioned. Skip anything already closed.

If no valid opportunities are found, return an empty array: []

Webpage content:
---
{content}
---

Return ONLY a valid JSON array. No explanation text.
""".strip()


DEADLINE_PROMPT = """
You are an assistant helping an Indian NGO called Ekayan Foundation find opportunities for underprivileged youth.

Below is the text content of a detail webpage for an opportunity (such as a scholarship or fellowship).
Extract the application deadline date for this opportunity.

Return ONLY the date in YYYY-MM-DD format (e.g. 2026-08-31) if a valid deadline date is found, or "null" if no deadline is specified or if it is not found.
Do not write any explanation, introduction, markdown code fences, or punctuation. Just return the date or "null".

Today's date is {today}.

Webpage content:
---
{content}
---

Return ONLY the YYYY-MM-DD date or "null".
""".strip()


def extract_deadline_from_detail_page(page_text: str) -> str:
    """Call Gemini to extract a deadline in YYYY-MM-DD format from detail page text."""
    if not page_text or len(page_text.strip()) < 100:
        return ""
    if not ai_client:
        return ""
        
    prompt = DEADLINE_PROMPT.format(today=TODAY, content=page_text)
    
    models_to_try = get_available_gemini_models()
    for model_name in models_to_try:
        try:
            response = ai_client.models.generate_content(
                model=model_name,
                contents=prompt
            )
            if response and getattr(response, "text", None):
                raw = response.text.strip().replace("`", "").replace("'", "").replace('"', "")
                import re
                date_match = re.search(r'\d{4}-\d{2}-\d{2}', raw)
                if date_match:
                    return date_match.group(0)
        except Exception:
            pass
    return ""


def fetch_page_content(url: str, return_html: bool = False, content_selector: str = None, rate_limit_sec: float = 1.5) -> str:
    """Fetch a webpage and return its content (HTML or clean main-content text)."""
    html_content = ""
    text_content = ""
    _wait_for_domain(url, min_interval_sec=rate_limit_sec)
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Ch-Ua": '"Chromium";v="122", "Not(A:Brand";v="24", "Google Chrome";v="122"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1"
        }
        resp = requests.get(url, headers=headers, timeout=15)
        resp.raise_for_status()
        html_content = resp.text

        if not return_html:
            text_content = _html_to_clean_text(html_content, url, content_selector=content_selector)
    except Exception as e:
        print(f"  ℹ HTTP fetch note ({url}): {e}")

    if return_html and html_content and len(html_content) >= 500:
        return html_content
    elif not return_html and len(text_content) >= 300:
        return text_content[:15000]

    # Fallback 1: Cloudscraper (bypasses Cloudflare anti-bot 403 pages without browser memory overhead)
    try:
        import cloudscraper
        print(f"   🛡️ Standard HTTP fetch blocked/empty ({url}). Falling back to Cloudscraper...")
        _wait_for_domain(url, min_interval_sec=max(rate_limit_sec, 2.0))
        scraper = cloudscraper.create_scraper(
            browser={
                'browser': 'chrome',
                'platform': 'windows',
                'desktop': True
            }
        )
        resp = scraper.get(url, timeout=15)
        if resp.status_code == 200 and len(resp.text) >= 300:
            html_content = resp.text
            if return_html:
                return html_content
            cs_text = _html_to_clean_text(html_content, url, content_selector=content_selector)
            if len(cs_text) >= 300:
                return cs_text[:15000]
    except Exception as cs_err:
        print(f"  ⚠ Cloudscraper fallback note: {cs_err}")

    return html_content if return_html else (text_content[:15000] if text_content else "")


def fetch_page_text(url: str, content_selector: str = None, rate_limit_sec: float = 1.5) -> str:
    """Fetch plain text content of a page."""
    return fetch_page_content(url, return_html=False, content_selector=content_selector, rate_limit_sec=rate_limit_sec)


def fetch_page_html(url: str) -> str:
    """Fetch raw HTML content of a page."""
    return fetch_page_content(url, return_html=True)


def get_available_gemini_models() -> list:
    """Return standard verified Gemini generation models."""
    return ["gemini-2.5-flash", "gemini-3.6-flash", "gemini-flash-latest", "gemini-2.5-flash-lite"]


def extract_opportunities(page_text: str, source_url: str, category_hint: str) -> list:
    """Call Gemini API via google.genai Client to extract structured opportunities."""
    if not page_text or len(page_text.strip()) < 150:
        print("  ⚠ Page text too short or empty to extract opportunities. Skipping.")
        return []
    
    if not ai_client:
        print("  ⚠ Gemini Client not initialized. Check GEMINI_API_KEY.")
        return []
        
    prompt = EXTRACTION_PROMPT.format(today=TODAY, content=page_text)
    response = None
    
    # Models list (tries auto-discovered models first, then fallback candidates)
    models_to_try = get_available_gemini_models()
    for model_name in models_to_try:
        try:
            response = ai_client.models.generate_content(
                model=model_name,
                contents=prompt
            )
            if response and getattr(response, "text", None):
                break
        except Exception as e:
            if model_name != models_to_try[-1]:
                print(f"  ℹ Model {model_name} unavailable: {e}. Trying next fallback...")
            else:
                print(f"  ⚠ Gemini extraction error across models ({model_name}): {e}")
                return []
                
    if not response or not getattr(response, "text", None):
        print("  ⚠ Gemini API returned an empty or blocked response. Skipping page.")
        return []

    try:
        raw = response.text.strip()
        # Strip markdown code fences if present
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        if raw.endswith("```"):
            raw = raw[:-3].strip()
            
        items = json.loads(raw)
        if not isinstance(items, list):
            print("  ⚠ Gemini returned invalid non-list JSON format. Skipping.")
            return []
        
        # Stamp each item with metadata
        safe_source_url = sanitize_http_url(source_url)
        for item in items:
            item["id"] = f"ai-{uuid.uuid4().hex[:8]}"
            item["source_url"] = safe_source_url or None
            item["ai_found_on"] = TODAY
            item["status"] = "pending"  # pending | approved | rejected
            # Fallback category from hint if AI left it blank
            if not item.get("category"):
                item["category"] = category_hint or "scholarships"

            # Validate extracted link scheme; fall back to safe_source_url if empty, root homepage, or unsafe
            safe_link = sanitize_http_url(str(item.get("link") or ""))
            if not safe_link:
                item["link"] = safe_source_url or None
            else:
                try:
                    parsed = urlparse(safe_link)
                    if parsed.netloc and (parsed.path in ('', '/')) and not parsed.query and safe_source_url:
                        item["link"] = safe_source_url
                    else:
                        item["link"] = safe_link
                except Exception:
                    item["link"] = safe_source_url or None
        
        return items
    except Exception as e:
        print(f"  ⚠ Gemini response parsing error: {e}")
        return []


def load_json(path: str) -> list | dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def discover_sitemap_urls(sitemap_url: str, max_urls: int = 5) -> list:
    """Fetch a sitemap XML and return the latest relevant article URLs."""
    try:
        print(f"   🔍 Auto-discovering latest URLs from sitemap: {sitemap_url}...")
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
        resp = requests.get(sitemap_url, headers=headers, timeout=15)
        resp.raise_for_status()
        
        soup = BeautifulSoup(resp.text, "xml")
        urls = [loc.text for loc in soup.find_all("loc")]
        
        # Filter for relevant terms
        keywords = ["scholarship", "admission", "fellowship", "dates", "deadline", "closing", "apply"]
        relevant_urls = []
        for u in urls:
            if u.endswith((".jpg", ".jpeg", ".png", ".webp")):
                continue
            if any(k in u.lower() for k in keywords):
                relevant_urls.append(u)
                
        # Take the N most recent (bottom of sitemap)
        latest_urls = relevant_urls[-max_urls:]
        print(f"   ✅ Discovered {len(latest_urls)} latest articles to scan.")
        return latest_urls
    except Exception as e:
        print(f"  ⚠ Sitemap discovery error: {e}")
        return []


def discover_urls_from_category_page(category_url: str, max_urls: int = 5, filter_keywords: list = None) -> list:
    """Fetch a category listing page and return relevant opportunity links."""
    try:
        print(f"   🔍 Discovering links from category page: {category_url}...")
        html = fetch_page_html(category_url)
        if not html:
            return []
            
        soup = BeautifulSoup(html, "html.parser")
        links = []
        from urllib.parse import urljoin, urlparse
        
        parsed_cat = urlparse(category_url)
        cat_path = parsed_cat.path.rstrip('/')
        
        junk_terms = ["login", "signup", "auth.", "facebook", "twitter", "instagram", "youtube", "linkedin", "privacy", "terms", "about", "contact", "search"]
        default_keywords = ["exam", "admission", "scholarship", "fellowship", "result", "form", "date", "apply", "test", "course", "article", "job", "recruitment", "grant"]
        
        active_keywords = filter_keywords if filter_keywords else default_keywords

        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith("#") or "javascript:" in href.lower():
                continue
                
            full_url = urljoin(category_url, href)
            parsed_full = urlparse(full_url)
            
            # Skip the category page itself or root homepage
            if full_url.rstrip("/") == category_url.rstrip("/") or parsed_full.path in ("", "/"):
                continue
                
            # Skip junk/nav links
            if any(junk in full_url.lower() for junk in junk_terms):
                continue
                
            # Check if link path is a subpath of category page OR matches keywords
            is_subpath = bool(cat_path and len(cat_path) > 1 and parsed_full.path.startswith(cat_path + "/"))
            has_kw = any(kw.lower() in full_url.lower() or kw.lower() in a.get_text().lower() for kw in active_keywords)
            
            if is_subpath or has_kw:
                if full_url not in links:
                    links.append(full_url)
                    if len(links) >= max_urls:
                        break
                        
        print(f"   ✅ Discovered {len(links)} articles from category page to scan.")
        return links
    except Exception as e:
        print(f"  ⚠ Category page discovery error: {e}")
        return []


def main(dry_run: bool = False):
    print("=" * 50)
    print(f"  Ekayan Info Portal — AI Scraper {'(DRY RUN)' if dry_run else ''}")
    print(f"  Running on: {TODAY} (Asia/Kolkata)")
    print("=" * 50)

    # Validate API Key
    if GEMINI_API_KEY == "YOUR_GEMINI_API_KEY_HERE" or not GEMINI_API_KEY.strip():
        print("\n⚠ ERROR: Gemini API Key is not configured!")
        print("Please edit scraper.py (line 31) and replace 'YOUR_GEMINI_API_KEY_HERE' with your real API key,")
        print("or set the environment variable in your terminal:")
        print("  PowerShell:  $env:GEMINI_API_KEY=\"AIzaSy...\"")
        print("  CMD:         set GEMINI_API_KEY=AIzaSy...\n")
        return

    # Load sources
    sources_data = load_json(SOURCES_FILE)
    sources = sources_data.get("sources", [])
    if not sources:
        print("\n⚠ No sources found in sources.json. Add URLs and re-run.\n")
        return
    
    # Load existing pending items (to avoid duplicates) using canonical URLs
    existing_pending = db.get_pending() if USE_SUPABASE else []
    existing_titles = {item.get("title", "").lower().strip() for item in existing_pending if item.get("title")}
    existing_links = set()
    for item in existing_pending:
        if item.get("link"):
            existing_links.add(canonicalize_url(item.get("link")))
    
    # Also fetch existing titles and links from Supabase to prevent double scraping
    if USE_SUPABASE:
        db_titles, db_links = db.get_existing_opportunities_from_supabase()
        existing_titles.update(db_titles)
        for u in db_links:
            existing_links.add(canonicalize_url(u))
    
    new_items = []
    rejection_counts = {}
    dry_run_details = []
    per_source_summary = {}
    
    run_stats = {
        "date": TODAY,
        "dry_run": dry_run,
        "total_discovered_urls": 0,
        "total_scanned_urls": 0,
        "total_new_opportunities": 0,
        "rejection_counts": rejection_counts,
        "sources": {},
        "errors": []
    }
    
    for source in sources:
        url = source.get("url", "")
        label = source.get("label", url)
        category_hint = source.get("category_hint", "")
        multi_item = bool(source.get("multi_item", False))
        max_urls = int(source.get("max_urls", 5))
        rate_limit_sec = float(source.get("rate_limit_sec", 1.5))
        content_selector = source.get("content_selector")
        
        run_stats["sources"][label] = {
            "discovered": 0,
            "scanned": 0,
            "found": 0,
            "rejected": 0,
            "errors": []
        }
        per_source_summary[label] = {
            "clean_text_lengths": [],
            "extracted_count": 0,
            "hard_reject_count": 0,
            "rejection_reasons": {},
            "flagged_count": 0,
            "accepted_count": 0,
            "sample_items": []
        }
        
        # Check if this is a category page, a sitemap, or a direct URL
        urls_to_scan = []
        source_type = source.get("type", "")
        try:
            if source_type == "category_page":
                print(f"\n🌐 Reading Category Page: {label}")
                print(f"   Category URL: {url}")
                filter_kws = source.get("link_filter_keywords", [])
                urls_to_scan = discover_urls_from_category_page(url, max_urls=max_urls, filter_keywords=filter_kws)
            elif url.endswith(".xml") or "sitemap" in url or source_type == "sitemap":
                print(f"\n🌐 Reading Sitemap: {label}")
                print(f"   Sitemap URL: {url}")
                urls_to_scan = discover_sitemap_urls(url, max_urls=max_urls)
            else:
                urls_to_scan = [url]
        except Exception as e:
            print(f"  ⚠ Discovery error for {label}: {e}")
            run_stats["errors"].append(f"Discovery error ({label}): {e}")
            run_stats["sources"][label]["errors"].append(str(e))
            
        run_stats["sources"][label]["discovered"] = len(urls_to_scan)
        run_stats["total_discovered_urls"] += len(urls_to_scan)
            
        for scan_url in urls_to_scan:
            if len(urls_to_scan) > 1:
                print(f"\n   📄 Scanning discovered page: {scan_url}")
            else:
                print(f"\n🌐 Scanning: {label}")
                print(f"   URL: {scan_url}")
                
            run_stats["total_scanned_urls"] += 1
            run_stats["sources"][label]["scanned"] += 1
                 
            try:
                page_text = fetch_page_text(scan_url, content_selector=content_selector, rate_limit_sec=rate_limit_sec)
                if not page_text:
                    run_stats["sources"][label]["errors"].append(f"Empty content from {scan_url}")
                    per_source_summary[label]["clean_text_lengths"].append(0)
                    dry_run_details.append({"source": label, "url": scan_url, "clean_text_len": 0, "extracted": 0})
                    continue
                
                per_source_summary[label]["clean_text_lengths"].append(len(page_text))
                found = extract_opportunities(page_text, scan_url, category_hint)
                per_source_summary[label]["extracted_count"] += len(found)
                
                # Filter, enrich, and deduplicate
                source_new_count = 0
                for item in found:
                    is_duplicate = False
                    item_title = item.get("title", "")
                    item_link_canon = canonicalize_url(item.get("link") or "")
                    
                    # 1. Check title similarity
                    for existing in existing_titles:
                        if is_similar_title(item_title, existing):
                            is_duplicate = True
                            break
                            
                    # 2. Check canonical link similarity (never block multi-item pages via scan_url)
                    if not is_duplicate and item_link_canon and item_link_canon in existing_links:
                        is_duplicate = True
                            
                    if is_duplicate:
                        print(f"      ⏭ Skipped (duplicate): {item_title}")
                        continue

                    page_heading = _LAST_FETCHED_HEADING_BY_URL.get(scan_url, "")
                    # Pre-enrichment deterministic check
                    ok, reason, needs_review = filter_valid_opportunity(
                        item, scan_url, today_date=TODAY_DATE, multi_item=multi_item, page_heading=page_heading
                    )
                    if not ok:
                        rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
                        run_stats["sources"][label]["rejected"] += 1
                        per_source_summary[label]["hard_reject_count"] += 1
                        src_reasons = per_source_summary[label]["rejection_reasons"]
                        src_reasons[reason] = src_reasons.get(reason, 0) + 1
                        print(f"      🚫 Rejected ({reason}): {item_title}")
                        continue

                    link = item.get("link")
                    if link and link.startswith("http") and canonicalize_url(link) != canonicalize_url(scan_url):
                        if not item.get("deadline") or str(item.get("deadline")).strip().lower() in ["", "null", "none"]:
                            print(f"      🔍 Detail scanning for deadline: {link}")
                            detail_text = fetch_page_text(link, rate_limit_sec=rate_limit_sec)
                            if detail_text and len(detail_text) > 150:
                                deadline = extract_deadline_from_detail_page(detail_text)
                                if deadline:
                                    item["deadline"] = deadline
                                    print(f"         📅 Extracted deadline: {deadline}")
                                else:
                                    print(f"         ℹ No deadline found on detail page.")

                    # Post-enrichment deterministic check (catches past deadlines found on detail page)
                    ok_post, reason_post, needs_review_post = filter_valid_opportunity(
                        item, scan_url, today_date=TODAY_DATE, multi_item=multi_item, page_heading=page_heading
                    )
                    if not ok_post:
                        rejection_counts[reason_post] = rejection_counts.get(reason_post, 0) + 1
                        run_stats["sources"][label]["rejected"] += 1
                        per_source_summary[label]["hard_reject_count"] += 1
                        src_reasons = per_source_summary[label]["rejection_reasons"]
                        src_reasons[reason_post] = src_reasons.get(reason_post, 0) + 1
                        print(f"      🚫 Rejected post-enrichment ({reason_post}): {item_title}")
                        continue

                    if needs_review_post:
                        item["needs_review"] = True
                        item["review_reason"] = reason_post
                        per_source_summary[label]["flagged_count"] += 1

                    # Final URL scheme guard before saving
                    item["source_url"] = sanitize_http_url(str(item.get("source_url") or "")) or None
                    item["link"] = sanitize_http_url(str(item.get("link") or "")) or item["source_url"]

                    new_items.append(item)
                    existing_titles.add(item_title.lower().strip())
                    if item_link_canon:
                        existing_links.add(item_link_canon)
                    source_new_count += 1
                    per_source_summary[label]["accepted_count"] += 1
                    if len(per_source_summary[label]["sample_items"]) < 3:
                        per_source_summary[label]["sample_items"].append({
                            "title": item_title,
                            "category": item.get("category"),
                            "deadline": item.get("deadline"),
                            "link": item.get("link"),
                            "needs_review": bool(needs_review_post)
                        })
                    flag_note = " [⚠️ Verify Link]" if needs_review_post else ""
                    print(f"      ✅ Found: {item_title} (Deadline: {item.get('deadline')}){flag_note}")
                
                run_stats["sources"][label]["found"] += source_new_count
                run_stats["total_new_opportunities"] += source_new_count
                dry_run_details.append({
                    "source": label,
                    "url": scan_url,
                    "clean_text_len": len(page_text),
                    "extracted": len(found),
                    "accepted": source_new_count
                })
            except Exception as scan_err:
                print(f"  ⚠ Scan error on {scan_url}: {scan_err}")
                run_stats["errors"].append(f"Scan error ({scan_url}): {scan_err}")
                run_stats["sources"][label]["errors"].append(str(scan_err))

    if dry_run:
        report = {
            "stats": run_stats,
            "per_source_summary": per_source_summary,
            "pages": dry_run_details,
            "accepted_items": new_items
        }
        save_json(DRY_RUN_REPORT_FILE, report)
        print(f"\n🧪 DRY RUN COMPLETE — 0 DB writes, 0 bot_state writes, 0 notifications sent. Report saved to {DRY_RUN_REPORT_FILE}")
        print(f"   Rejection summary: {rejection_counts}")
        return

    if new_items:
        if USE_SUPABASE:
            # Strip internal-only review flags before Supabase insert to match opportunities schema
            db_payload = [
                {k: v for k, v in opp.items() if k not in ("needs_review", "review_reason")}
                for opp in new_items
            ]
            db.save_pending(db_payload)
            print(f"\n🎉 Done! {len(new_items)} new opportunity/ies synced to Supabase")
            
            # Trigger WhatsApp notification to the Admin
            try:
                from whatsapp_notify import notify_admin_new_opportunities
                print("   📲 Sending notification list to WhatsApp admin...")
                notify_admin_new_opportunities(new_items)
            except Exception as wa_err:
                print(f"   ⚠ Failed to trigger WhatsApp admin notification: {wa_err}")

            print("   → Open admin.html or reply via WhatsApp to approve them.")
        else:
            save_json(PENDING_FILE, new_items)
            print(f"\n🎉 Dry Run Done! {len(new_items)} new opportunity/ies saved to local {PENDING_FILE}")
    else:
        print("\n✅ No new opportunities found this run.")

    if rejection_counts:
        print(f"📊 Deterministic filter rejections: {rejection_counts}")
        
    # Dispatch Telegram report to Admin
    try:
        from telegram_notify import send_pipeline_run_report
        print("\n📲 Dispatching pipeline run report to Telegram...")
        send_pipeline_run_report(run_stats)
    except Exception as tg_err:
        print(f"  ⚠ Failed to send Telegram run report: {tg_err}")
    
    print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ekayan Info Portal AI Scraper")
    parser.add_argument("--dry-run", action="store_true", help="Run extraction without DB writes or notifications")
    args = parser.parse_args()
    env_dry_run = os.environ.get("DRY_RUN", "false").strip().lower() == "true"
    main(dry_run=(args.dry_run or env_dry_run))
