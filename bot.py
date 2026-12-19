import asyncio
from datetime import datetime, timedelta, timezone
import html
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import time
import traceback
import urllib.error
import urllib.request
from urllib.parse import parse_qs, unquote, urlencode, urlparse, urlunparse

import httpx
import tornado.web
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

URL_REGEX = re.compile(
    r"(?:https?://|www\.|link\.amazon/|(?:amzn|amazn|fktr|fkrt|myntr|myntra|ajiio|bitli|spoo|ekaro|extp|clnk|wishlink|cutt|bit)\.[a-z]{2,}/|(?:amazon|flipkart|shopsy|ajio|meesho|nykaa|croma|tatacliq|jiomart|snapdeal|firstcry)\.[a-z.]{2,}/)\S+",
    re.IGNORECASE,
)
GENERIC_ASIN_PATH_REGEX = re.compile(
    r"/(?:dp|gp/product|gp/aw/d|gp/offer-listing|exec/obidos/ASIN|product|d)/([A-Z0-9]{10})(?:[/?#]|$)",
    re.IGNORECASE,
)
MYNTRA_ID_REGEX = re.compile(
    r"/(?:(\d{6,10})/buy|(?:product|reviews|p)/(\d{6,10})|(\d{6,10})/?$)",
    re.IGNORECASE,
)
EMBEDDED_TARGET_REGEX = re.compile(
    r"https?://(?:www\.|m\.)?(?:myntra\.com|amazon\.in|amzn\.in|flipkart\.com|shopsy\.in|ajio\.com|meesho\.com|nykaa\.com|nykaafashion\.com|croma\.com|tatacliq\.com|jiomart\.com|reliancedigital\.in|snapdeal\.com|firstcry\.com)[^\s\"'<>\\]+",
    re.IGNORECASE,
)
EMBEDDED_MYNTRA_SCHEME_REGEX = re.compile(
    r"myntra://[^\s\"'<>\\]{0,140}?/(\d{6,10})(?=/|\?|&|$)",
    re.IGNORECASE,
)

SHORT_AMAZON_DOMAINS = (
    "amzn.to", "amzn.in", "amzn.eu", "amzn.asia", "amazn.lt", "amazn.in", "amazn.to", "a.co", "link.amazon",
)
SHORT_FLIPKART_DOMAINS = (
    "fktr.in", "fkrt.it", "fkrt.cc", "fkrt.co", "fkrt.site", "fkrt.to", "fkrt.xyz", "fkrt.in", "fkrt.pro",
)
SHORT_MYNTRA_DOMAINS = ("myntr.it", "myntr.in", "myntr.to")
SHORT_AJIO_DOMAINS = ("ajiio.co", "ajiio.in")
GENERIC_SHORTENERS = (
    "bitli.in", "spoo.me", "bit.ly", "cutt.ly", "tinyurl.com", "extp.in", "clnk.in",
    "earnkaro.com", "ekaro.in", "wishlink.com", "hypd.store", "shorturl.at", "rb.gy", "is.gd", "t.co",
)
ALL_SHORTENERS = (
    SHORT_AMAZON_DOMAINS + SHORT_FLIPKART_DOMAINS + SHORT_MYNTRA_DOMAINS
    + SHORT_AJIO_DOMAINS + GENERIC_SHORTENERS
)
SKIP_CONVERSION_DOMAINS = (
    "t.me", "telegram.me", "wa.me", "whatsapp.com", "youtube.com", "youtu.be",
    "instagram.com", "facebook.com", "fb.com", "x.com", "twitter.com",
)
STORE_HOST_KEYWORDS = (
    "amazon.", "flipkart.", "shopsy.", "myntra.", "ajio.", "meesho.", "nykaa.",
    "nykaafashion.", "croma.", "tatacliq.", "jiomart.", "reliancedigital.",
    "snapdeal.", "firstcry.", "boat-lifestyle.",
)

META_REFRESH_REGEX = re.compile(
    r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\']?[^"\']*?url=([^"\'>\s;]+)',
    re.IGNORECASE,
)
JS_REDIRECT_REGEX = re.compile(
    r'(?:(?:window\.|document\.)?location(?:\.href|\.replace|\.assign)?)\s*(?:=|\()\s*["\']([^"\']+)["\']',
    re.IGNORECASE,
)

BLOAT_PREFIXES = ("pf_rd_", "pd_rd_", "utm_", "hv", "gad_", "mk_", "aff")
AMAZON_BLOAT_KEYS = {
    "ref", "ref_", "qid", "sr", "crid", "sprefix", "dib", "dib_tag", "content-id",
    "_encoding", "encoding", "ie", "linkcode", "linkid", "camp", "creative",
    "creativeasin", "ascsubtag", "gclid", "fbclid", "social_share", "starsleft",
    "skiptwisterog", "dchild", "nsdoptoutparam", "sbo", "mcid", "hydadcr",
    "th", "psc", "smid", "ufe", "btn_type", "btn_ref",
}
EK_STRIP_KEYS = {
    "affid", "affextparam1", "affextparam2", "affcmpid", "gclid", "fbclid",
    "cmpid", "otracker", "otracker1", "cid", "ssid", "q", "marketplace", "sattr", "st",
}
WRAPPER_QUERY_KEYS = (
    "dl", "url", "u", "ulp", "redirect", "redirect_url", "redirect_uri", "redirecturl",
    "target", "r", "dest", "destination", "mpre", "link", "go", "to", "next",
    "af_web_dp", "af_dp", "deep_link_value", "landing",
)

HEADER_POOL = (
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    },
    {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
    },
    {
        "User-Agent": "TelegramBot (like TwitterBot)",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    },
)
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
AFFILIATE_TAG = os.environ.get("AFFILIATE_TAG", "").strip()
_raw_ek = os.environ.get("EARNKARO_API_TOKEN", "").strip().strip('"').strip("'")
EARNKARO_API_TOKEN = re.sub(r"^Bearer\s+", "", _raw_ek, flags=re.IGNORECASE).strip()
EARNKARO_CONVERTER_URL = os.environ.get(
    "EARNKARO_CONVERTER_URL",
    "https://ekaro-api.affiliaters.in/api/converter/public",
).strip()

RAW_SECRET = os.environ.get("WEBHOOK_SECRET", "myaffiliatebot2026").strip()
WEBHOOK_SECRET = re.sub(r"[^A-Za-z0-9_-]", "", RAW_SECRET) or "myaffiliatebot2026"
RAW_ADMIN_IDS = os.environ.get("ADMIN_ID", "").strip()
ADMIN_IDS = {int(x.strip()) for x in RAW_ADMIN_IDS.split(",") if x.strip().isdigit()}

USER_COOLDOWN_SECONDS = max(0.0, float(os.environ.get("USER_COOLDOWN_SECONDS", "3").strip() or "3"))
MAX_LINKS_PER_MESSAGE = max(1, min(10, int(os.environ.get("MAX_LINKS_PER_MESSAGE", "5").strip() or "5")))
CACHE_TTL_SECONDS = max(60, int(float(os.environ.get("CACHE_TTL_MINUTES", "30").strip() or "30") * 60))
BOT_FOOTER = os.environ.get("BOT_FOOTER", "Thanks for your support!").strip()

# Optional conversion activity logging (silent Telegram message to LOG_CHAT_ID or ADMIN_IDS)
LOG_CHAT_ID_RAW = os.environ.get("LOG_CHAT_ID", "").strip()
ENABLE_CONVERSION_LOGS = os.environ.get("ENABLE_CONVERSION_LOGS", "1").strip().lower() not in ("0", "false", "no", "off")
LOG_ADMIN_TESTS = os.environ.get("LOG_ADMIN_TESTS", "1").strip().lower() not in ("0", "false", "no", "off")
IST = timezone(timedelta(hours=5, minutes=30))

# Optional Amazon Creators API v3.2 config (India uses EU token endpoint)
CREATORS_CLIENT_ID = os.environ.get("AMAZON_CREATORS_CLIENT_ID", "").strip()
CREATORS_CLIENT_SECRET = os.environ.get("AMAZON_CREATORS_CLIENT_SECRET", "").strip()
CREATORS_TOKEN_URL = os.environ.get(
    "AMAZON_CREATORS_TOKEN_URL",
    "https://api.amazon.co.uk/auth/o2/token",
).strip()
CREATORS_API_BASE_URL = os.environ.get(
    "AMAZON_CREATORS_API_BASE_URL",
    "https://creatorsapi.amazon",
).strip().rstrip("/")
CREATORS_MARKETPLACE = os.environ.get("AMAZON_CREATORS_MARKETPLACE", "www.amazon.in").strip()
CREATORS_SCOPE = os.environ.get("AMAZON_CREATORS_SCOPE", "creatorsapi::default").strip()
CREATORS_ENABLE_CARDS = (
    bool(CREATORS_CLIENT_ID and CREATORS_CLIENT_SECRET)
    and os.environ.get("AMAZON_CREATORS_ENABLE_CARDS", "1").strip().lower() not in ("0", "false", "no", "off")
)
# Hard-cap Amazon Creators API content cache at 24h (1440 min) per Amazon IP License
AMAZON_ITEM_CACHE_TTL_SECONDS = max(
    60,
    min(86400, int(float(os.environ.get("AMAZON_CACHE_TTL_MINUTES", "30").strip() or "30") * 60)),
)

ADMIN_ALERT_COOLDOWN = 1800
TOKEN_ERROR_CODES = ("missing_earnkaro_token", "earnkaro_http_401", "earnkaro_http_403", "earnkaro_auth_rejected")

# In-memory state
USER_LAST_REQUEST = {}
CONVERT_CACHE = {}
AMAZON_ITEM_CACHE = {}  # asin -> (card_dict, monotonic_ts)
_CREATORS_TOKEN_CACHE = {"token": "", "expires_at": 0.0}
_CREATORS_TOKEN_LOCK = None  # created lazily inside active event loop
LAST_ADMIN_ALERT = {}
STATS = {"ok": 0, "failed": 0, "cache_hits": 0, "last_fail": "none", "creators_ok": 0, "creators_fail": 0}


def host_matches(host: str, domains) -> bool:
    h = (host or "").lower().strip(".")
    return any(h == d or h.endswith("." + d) for d in domains)


def is_amazon_host(host: str) -> bool:
    return bool(re.search(r"(?:^|\.)amazon\.[a-z.]+$", (host or "").lower()))


def is_skip_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host_matches(host, SKIP_CONVERSION_DOMAINS)


def clean_matched_url(raw_url: str) -> str:
    trimmed = raw_url.strip().rstrip(".,;:!?)\"'>]")
    if trimmed.lower().startswith("https://"):
        return "https://" + trimmed[8:]
    if trimmed.lower().startswith("http://"):
        return "http://" + trimmed[7:]
    return f"https://{trimmed}"

def safe_multi_unquote(val: str) -> str:
    cur = val.strip()
    for _ in range(3):
        nxt = unquote(cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def _is_disallowed_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
    )


def _is_trusted_shopping_host(host: str) -> bool:
    h = (host or "").lower().strip(".")
    return (
        host_matches(h, ALL_SHORTENERS)
        or is_amazon_host(h)
        or any(k in h for k in STORE_HOST_KEYWORDS)
    )


async def check_safe_public_url(url: str):
    """Return (is_safe, reason). Guards against non-HTTP schemes, creds, localhost & private/metadata IPs."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        return False, f"bad_scheme:{parsed.scheme}"
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or "." not in host:
        return False, f"bad_host:{host}"
    if parsed.username or parsed.password:
        return False, "url_has_credentials"
    if host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        return False, f"local_host:{host}"
    try:
        ipaddress.ip_address(host)
        if _is_disallowed_ip(host):
            return False, f"disallowed_ip:{host}"
        return True, "ok"
    except ValueError:
        pass
    try:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except Exception as e:
        if _is_trusted_shopping_host(host):
            return True, "ok_trusted_dns_fallback"
        return False, f"dns_error:{type(e).__name__}:{e}"
    if not infos:
        if _is_trusted_shopping_host(host):
            return True, "ok_trusted_dns_empty"
        return False, "dns_empty"
    for info in infos:
        addr = info[4][0]
        if _is_disallowed_ip(addr):
            return False, f"disallowed_ip:{addr}"
    return True, "ok"


async def is_safe_public_url(url: str) -> bool:
    ok, _ = await check_safe_public_url(url)
    return ok

def extract_urls_from_message(message, raw_text: str) -> list:
    """Extract unique HTTP(S)/shopping URLs from message text, hidden hyperlinks, and inline buttons."""
    candidates = [clean_matched_url(m) for m in URL_REGEX.findall(raw_text or "")]
    if message:
        for attr in ("entities", "caption_entities"):
            for ent in getattr(message, attr, None) or []:
                url = getattr(ent, "url", None)
                if isinstance(url, str) and url.strip():
                    candidates.append(clean_matched_url(url))
        markup = getattr(message, "reply_markup", None)
        for row in getattr(markup, "inline_keyboard", None) or []:
            for btn in row:
                url = getattr(btn, "url", None)
                if isinstance(url, str) and url.strip():
                    candidates.append(clean_matched_url(url))

    seen = set()
    unique_urls = []
    for u in candidates:
        key = u.rstrip("/")
        if key and key not in seen:
            seen.add(key)
            unique_urls.append(u)
    return unique_urls


def extract_asin(parsed):
    match = GENERIC_ASIN_PATH_REGEX.search(parsed.path)
    if match:
        return match.group(1).upper()
    query = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
    for key in ("url", "redirecturl", "u", "dl", "target", "ulp"):
        if key in query and query[key]:
            match = GENERIC_ASIN_PATH_REGEX.search(safe_multi_unquote(query[key][0]))
            if match:
                return match.group(1).upper()
    if "asin" in query and query["asin"]:
        candidate = query["asin"][0].strip().upper()
        if re.fullmatch(r"[A-Z0-9]{10}", candidate):
            return candidate
    return None


def detect_store(host: str):
    h = (host or "").lower()
    if is_amazon_host(h) or host_matches(h, SHORT_AMAZON_DOMAINS):
        return "Amazon"
    if host_matches(h, ("flipkart.com",) + SHORT_FLIPKART_DOMAINS):
        return "Flipkart"
    if host_matches(h, ("shopsy.in",)):
        return "Shopsy"
    if host_matches(h, ("myntra.com",) + SHORT_MYNTRA_DOMAINS):
        return "Myntra"
    if host_matches(h, ("ajio.com",) + SHORT_AJIO_DOMAINS):
        return "Ajio"
    if host_matches(h, ("meesho.com",)):
        return "Meesho"
    if host_matches(h, ("nykaa.com", "nykaafashion.com", "nykaaman.com")):
        return "Nykaa"
    if host_matches(h, ("croma.com",)):
        return "Croma"
    if host_matches(h, ("tatacliq.com",)):
        return "Tata CLiQ"
    if host_matches(h, ("jiomart.com",)):
        return "JioMart"
    if host_matches(h, ("reliancedigital.in",)):
        return "Reliance Digital"
    if host_matches(h, ("snapdeal.com",)):
        return "Snapdeal"
    if host_matches(h, ("firstcry.com",)):
        return "FirstCry"
    if host_matches(h, ("boat-lifestyle.com",)):
        return "boAt"
    return None


def is_canonical_store_product(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if is_amazon_host(host) and extract_asin(parsed):
        return True
    if host_matches(host, ("flipkart.com", "shopsy.in")) and (
        "/p/" in parsed.path.lower() or "pid=" in parsed.query.lower()
    ):
        return True
    if host_matches(host, ("myntra.com",)) and MYNTRA_ID_REGEX.search(parsed.path):
        return True
    if host_matches(host, ("ajio.com", "meesho.com", "nykaa.com", "croma.com")) and "/p/" in parsed.path.lower():
        return True
    return False


def unwrap_query_redirect(url: str):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    qs_low = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
    for k in WRAPPER_QUERY_KEYS:
        vals = qs_low.get(k)
        if not vals:
            continue
        candidate = safe_multi_unquote(vals[0])
        if candidate.lower().startswith(("http://", "https://")):
            cand_host = (urlparse(candidate).hostname or "").lower().removeprefix("www.")
            if cand_host and cand_host != host:
                return candidate
        if candidate.lower().startswith("myntra://"):
            sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(candidate)
            if sm:
                return f"https://www.myntra.com/{sm.group(1)}/buy"
    return None


def find_embedded_store_url(body: str):
    cleaned_body = html.unescape(body.replace(r"\/", "/").replace(r"\u0026", "&"))
    fallback_amazon = None
    for variant in (cleaned_body, safe_multi_unquote(cleaned_body)):
        for m in EMBEDDED_TARGET_REGEX.finditer(variant):
            cand = m.group(0).rstrip(".,;:!?)\"'>]")
            if is_canonical_store_product(cand):
                return cand
            if not fallback_amazon and is_amazon_host((urlparse(cand).hostname or "").lower()):
                fallback_amazon = cand
        sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(variant)
        if sm:
            return f"https://www.myntra.com/{sm.group(1)}/buy"
    return fallback_amazon

def _unwrap_app_scheme_redirect(location: str):
    low = location.lower()
    if low.startswith("intent://"):
        fb = re.search(r"S\.browser_fallback_url=([^;]+)", location)
        if fb:
            return safe_multi_unquote(fb.group(1))
        if "scheme=myntra" in low:
            sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(
                "myntra://" + location[len("intent://"):].split("#", 1)[0]
            )
            return f"https://www.myntra.com/{sm.group(1)}/buy" if sm else None
        if "scheme=http;" in low:
            return "http://" + location[len("intent://"):].split("#", 1)[0]
        return "https://" + location[len("intent://"):].split("#", 1)[0]
    if low.startswith("myntra://"):
        sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(location)
        return f"https://www.myntra.com/{sm.group(1)}/buy" if sm else None
    if low.startswith(("com.amazon.mobile.shopping.web://", "com.amazon.mobile.shopping://")):
        decoded = safe_multi_unquote(location)
        rest = location.split("://", 1)[1]
        if rest.lower().startswith(("amazon.", "www.amazon.", "m.amazon.")):
            return f"https://{rest}"
        amz_match = re.search(
            r"https?://(?:www\.|m\.)?amazon\.[a-z.]+[^\s\"'<>]+",
            decoded,
            re.IGNORECASE,
        )
        if amz_match:
            return amz_match.group(0)
        asin_match = re.search(
            r"(?:asin=|/(?:dp|gp/product)/)([A-Z0-9]{10})(?=[/?&#]|$)",
            decoded,
            re.IGNORECASE,
        )
        if asin_match:
            return f"https://www.amazon.in/dp/{asin_match.group(1).upper()}"
        return None
    if low.startswith("amzn://"):
        decoded = safe_multi_unquote(location)
        asin_match = re.search(
            r"(?:asin=|/(?:dp|gp/product)/)([A-Z0-9]{10})(?=[/?&#]|$)",
            decoded,
            re.IGNORECASE,
        )
        if asin_match:
            return f"https://www.amazon.in/dp/{asin_match.group(1).upper()}"
        return None
    return location


def _is_amazon_redirect_wrapper(url: str) -> bool:
    parsed = urlparse(url)
    path_low = (parsed.path or "").lower()
    if any(p in path_low for p in ("/gp/r.html", "/gp/redirect", "/exec/obidos/redirect")):
        return True
    return bool(unwrap_query_redirect(url))


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _urllib_probe_sync(url: str, headers: dict, method: str = "GET", timeout: float = 8.0):
    """Fallback HTTP probe using stdlib urllib without following redirects."""
    opener = urllib.request.build_opener(
        _NoRedirectHandler(),
        urllib.request.HTTPSHandler(context=_build_ssl_context()),
    )
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            body = ""
            if method == "GET" and ("text/html" in ctype or "text/plain" in ctype or not ctype):
                body = resp.read(65536).decode("utf-8", errors="ignore")
            return resp.status, (resp.headers.get("Location") or "").strip(), ctype, body, None
    except urllib.error.HTTPError as e:
        loc = (e.headers.get("Location") or "").strip() if e.headers else ""
        ctype = (e.headers.get("Content-Type") or "").lower() if e.headers else ""
        return e.code, loc, ctype, "", None
    except Exception as e:
        return 0, "", "", "", f"{type(e).__name__}:{str(e)[:80]}"


def urljoin_fallback(base: str, loc: str) -> str:
    from urllib.parse import urljoin
    if loc.lower().startswith(("intent://", "myntra://", "amzn://", "com.amazon.")):
        return loc
    return urljoin(base, loc)


async def expand_short_url(url: str) -> str:
    current = url
    visited = set()
    deadline = time.monotonic() + 16.0
    header_idx = 0
    tried_head = set()
    tried_urllib = set()
    last_reason = "none"

    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=8.0) as client:
            for _ in range(10):
                if time.monotonic() >= deadline:
                    last_reason = f"expand_deadline:{urlparse(current).hostname or current[:60]}"
                    print(f"[EXPAND STOP] Deadline exceeded: {url} (at {current})", flush=True)
                    break
                if current in visited:
                    last_reason = f"redirect_loop:{urlparse(current).hostname or current[:60]}"
                    print(f"[EXPAND STOP] Redirect loop: {url} (at {current})", flush=True)
                    break
                visited.add(current)

                if is_canonical_store_product(current):
                    return current

                unwrapped = unwrap_query_redirect(current)
                if unwrapped and unwrapped not in visited:
                    current = unwrapped
                    continue

                # Once already on amazon.* (and not a redirect wrapper), stop immediately to avoid Amazon 503s
                cur_host = (urlparse(current).hostname or "").lower()
                if is_amazon_host(cur_host) and not _is_amazon_redirect_wrapper(current):
                    return current

                if not current.lower().startswith(("http://", "https://")):
                    app_target = _unwrap_app_scheme_redirect(current)
                    if app_target and app_target != current:
                        current = app_target
                        continue
                    last_reason = f"non_http_scheme:{current[:80]}"
                    print(f"[EXPAND STOP] Non-HTTP URL: {current}", flush=True)
                    break

                is_safe, reason = await check_safe_public_url(current)
                if not is_safe:
                    last_reason = f"expand_blocked:{reason[:80]}"
                    print(f"[EXPAND BLOCKED] {reason} | {current}", flush=True)
                    break

                headers = HEADER_POOL[header_idx % len(HEADER_POOL)]
                try:
                    response = await client.get(current, headers=headers)
                    status = response.status_code
                    location = (response.headers.get("location") or "").strip() if response.is_redirect else ""
                    ctype = (response.headers.get("content-type") or "").lower()
                    body = (
                        response.text[:65536]
                        if status == 200 and ("text/html" in ctype or "text/plain" in ctype or not ctype)
                        else ""
                    )
                    httpx_err = None
                    base_url_join = lambda loc: str(response.url.join(loc))
                except Exception as e:
                    status = 0
                    location = ""
                    ctype = ""
                    body = ""
                    httpx_err = f"httpx_{type(e).__name__}:{str(e)[:60]}"
                    base_url_join = lambda loc: urljoin_fallback(current, loc)

                if location:
                    resolved = _unwrap_app_scheme_redirect(location)
                    if not resolved:
                        last_reason = f"app_redirect_unhandled:{location[:80]}"
                        print(f"[EXPAND STOP] Unhandled app redirect: {location}", flush=True)
                        break
                    current = base_url_join(resolved)
                    continue

                if status in (0, 403, 405, 406, 429, 500, 502, 503, 504):
                    if current not in tried_head:
                        tried_head.add(current)
                        try:
                            head_resp = await client.head(current, headers=headers)
                            if head_resp.is_redirect:
                                hloc = (head_resp.headers.get("location") or "").strip()
                                resolved = _unwrap_app_scheme_redirect(hloc) if hloc else None
                                if resolved:
                                    current = str(head_resp.url.join(resolved))
                                    continue
                        except Exception:
                            pass
                    if header_idx + 1 < len(HEADER_POOL):
                        header_idx += 1
                        visited.discard(current)
                        continue
                    # Final fallback: stdlib urllib (different TLS/header behavior than httpx)
                    if current not in tried_urllib:
                        tried_urllib.add(current)
                        uloc = ""
                        for method in ("HEAD", "GET"):
                            ust, uloc, uct, ubody, uerr = await asyncio.to_thread(
                                _urllib_probe_sync, current, HEADER_POOL[0], method, 8.0
                            )
                            if uloc:
                                resolved = _unwrap_app_scheme_redirect(uloc)
                                if resolved:
                                    current = urljoin_fallback(current, resolved)
                                    break
                            if ust == 200 and ubody:
                                status, ctype, body, httpx_err = ust, uct, ubody, None
                                break
                            if uerr:
                                last_reason = f"urllib_{method.lower()}_{uerr}"
                            elif ust:
                                last_reason = f"http_{ust}:{cur_host}"
                        else:
                            if last_reason == "none":
                                last_reason = httpx_err or f"http_{status}:{cur_host}"
                            print(f"[EXPAND STOP] urllib fallback failed ({last_reason}) url={current}", flush=True)
                            break
                        if current not in visited:
                            continue
                        if uloc:
                            last_reason = f"redirect_loop:{cur_host}"
                            print(f"[EXPAND STOP] urllib redirect loop: {current}", flush=True)
                            break

                if (
                    status == 200
                    and body
                    and ("text/html" in ctype or "text/plain" in ctype or not ctype)
                    and not any(s in cur_host for s in STORE_HOST_KEYWORDS)
                ):
                    embedded = find_embedded_store_url(body)
                    if embedded:
                        return embedded
                    unesc = html.unescape(body.replace(r"\/", "/").replace(r"\u0026", "&"))
                    m = META_REFRESH_REGEX.search(unesc) or JS_REDIRECT_REGEX.search(unesc)
                    if m:
                        target = m.group(1).strip()
                        if not target.lower().startswith(("javascript:", "mailto:", "about:", "#")):
                            next_url = urljoin_fallback(current, target)
                            if next_url not in visited:
                                current = next_url
                                continue
                last_reason = httpx_err or f"http_{status}:{cur_host}"
                print(
                    f"[EXPAND STOP] status={status} ctype={ctype or 'none'} err={httpx_err or 'none'} url={current}",
                    flush=True,
                )
                break
    except Exception as e:
        last_reason = f"expand_err:{type(e).__name__}:{str(e)[:80]}"
        print(f"[EXPAND WARN] {url} -> {type(e).__name__}: {e}", flush=True)
    if last_reason != "none":
        STATS["last_fail"] = last_reason
    return current

def clean_ek_target_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith(("dl.flipkart.com", "m.flipkart.com")):
        host = "www.flipkart.com"
    elif host in ("flipkart.com", "myntra.com", "ajio.com", "meesho.com", "shopsy.in"):
        host = f"www.{host}"
    elif host.startswith(("m.myntra.com", "m.ajio.com")):
        host = "www." + host[2:]
    raw_query = parse_qs(parsed.query, keep_blank_values=True)
    clean_query = {
        k: v
        for k, v in raw_query.items()
        if k.lower() not in EK_STRIP_KEYS and not k.lower().startswith(BLOAT_PREFIXES)
    }
    return urlunparse(("https", host, parsed.path, "", urlencode(clean_query, doseq=True), ""))


def _extract_url_from_ek_response(data) -> str:
    if isinstance(data, str):
        m = URL_REGEX.search(data)
        return clean_matched_url(m.group(0)) if m else ""
    if isinstance(data, dict):
        for key in ("data", "converted_url", "url", "link"):
            val = data.get(key)
            if not val:
                continue
            found = _extract_url_from_ek_response(val)
            if found:
                return found
    return ""


async def convert_via_earnkaro(target_url: str):
    if not EARNKARO_API_TOKEN:
        return None, "missing_earnkaro_token"
    headers = {"Authorization": f"Bearer {EARNKARO_API_TOKEN}", "Content-Type": "application/json"}
    payload = {"deal": target_url, "convert_option": "convert_only"}
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(EARNKARO_CONVERTER_URL, json=payload, headers=headers)
            if resp.status_code != 200:
                snippet = resp.text[:160].replace("\n", " ")
                print(f"[EARNKARO] HTTP {resp.status_code}: {snippet}", flush=True)
                return None, f"earnkaro_http_{resp.status_code}"
            data = resp.json()
            if isinstance(data, dict) and data.get("success") in (0, False, "0", "false"):
                msg = str(data.get("data") or data.get("message") or data.get("error") or "rejected")[:120]
                print(f"[EARNKARO] Rejected ({target_url}): {msg}", flush=True)
                low_msg = msg.lower()
                if any(tok in low_msg for tok in ("unauth", "invalid token", "token expired", "expired token")):
                    return None, "earnkaro_auth_rejected"
                return None, f"earnkaro_rejected:{msg}"
            out_url = _extract_url_from_ek_response(data)
            if not out_url:
                print(f"[EARNKARO] Unexpected response: {str(data)[:200]}", flush=True)
                return None, "earnkaro_unconverted_url"
            if out_url.rstrip("/") == target_url.rstrip("/"):
                return None, "earnkaro_unchanged_url"
            return out_url, None
    except Exception as e:
        print(f"[EARNKARO] Error: {e}", flush=True)
        return None, f"earnkaro_error:{type(e).__name__}"


def _prune_caches(now: float):
    cutoff = now - CACHE_TTL_SECONDS
    for k in [k for k, val in CONVERT_CACHE.items() if val[2] < cutoff]:
        CONVERT_CACHE.pop(k, None)
    if len(CONVERT_CACHE) > 2000:
        for k in list(CONVERT_CACHE.keys())[:500]:
            CONVERT_CACHE.pop(k, None)

    amz_cutoff = now - AMAZON_ITEM_CACHE_TTL_SECONDS
    for k in [k for k, val in AMAZON_ITEM_CACHE.items() if val[1] < amz_cutoff]:
        AMAZON_ITEM_CACHE.pop(k, None)
    if len(AMAZON_ITEM_CACHE) > 500:
        for k in list(AMAZON_ITEM_CACHE.keys())[:100]:
            AMAZON_ITEM_CACHE.pop(k, None)

    cd_cutoff = now - max(60.0, USER_COOLDOWN_SECONDS * 4)
    for k in [k for k, ts in USER_LAST_REQUEST.items() if ts < cd_cutoff]:
        USER_LAST_REQUEST.pop(k, None)


def _fallback_store_label(url: str) -> str:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.").removeprefix("m.")
    return host or "Store"


async def _get_creators_access_token(force_refresh: bool = False):
    """Fetch and cache the 1-hour OAuth 2.0 Bearer token from Login with Amazon (v3.2)."""
    if not (CREATORS_CLIENT_ID and CREATORS_CLIENT_SECRET):
        return None, "missing_creators_credentials"

    now = time.monotonic()
    if not force_refresh and _CREATORS_TOKEN_CACHE["token"] and now < _CREATORS_TOKEN_CACHE["expires_at"]:
        return _CREATORS_TOKEN_CACHE["token"], None

    global _CREATORS_TOKEN_LOCK
    if _CREATORS_TOKEN_LOCK is None:
        _CREATORS_TOKEN_LOCK = asyncio.Lock()

    async with _CREATORS_TOKEN_LOCK:
        now = time.monotonic()
        if not force_refresh and _CREATORS_TOKEN_CACHE["token"] and now < _CREATORS_TOKEN_CACHE["expires_at"]:
            return _CREATORS_TOKEN_CACHE["token"], None

        payload = {
            "grant_type": "client_credentials",
            "client_id": CREATORS_CLIENT_ID,
            "client_secret": CREATORS_CLIENT_SECRET,
            "scope": CREATORS_SCOPE,
        }
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.post(
                    CREATORS_TOKEN_URL,
                    json=payload,
                    headers={"Content-Type": "application/json"},
                )
            if resp.status_code != 200:
                snippet = resp.text[:160].replace("\n", " ")
                print(f"[CREATORS AUTH] HTTP {resp.status_code}: {snippet}", flush=True)
                return None, f"creators_auth_http_{resp.status_code}"
            data = resp.json()
            token = (data.get("access_token") or "").strip()
            expires_in = int(data.get("expires_in") or 3600)
            if not token:
                print(f"[CREATORS AUTH] Missing access_token: {str(data)[:160]}", flush=True)
                return None, "creators_auth_no_token"
            _CREATORS_TOKEN_CACHE["token"] = token
            _CREATORS_TOKEN_CACHE["expires_at"] = now + max(60, expires_in - 120)
            return token, None
        except Exception as e:
            print(f"[CREATORS AUTH] Error: {type(e).__name__}: {e}", flush=True)
            return None, f"creators_auth_err:{type(e).__name__}"


def _parse_creators_item(item: dict, asin: str, fetched_at_ist: str):
    """Extract clean card fields from a Creators API v3 GetItems item object."""
    if not isinstance(item, dict):
        return None
    title = ((item.get("itemInfo") or {}).get("title") or {}).get("displayValue") or ""
    image_url = (((item.get("images") or {}).get("primary") or {}).get("large") or {}).get("url") or ""
    if not image_url:
        image_url = (((item.get("images") or {}).get("primary") or {}).get("medium") or {}).get("url") or ""
    detail_url = (item.get("detailPageURL") or "").strip()

    price_display = ""
    mrp_display = ""
    savings_pct = None
    avail_type = ""
    avail_msg = ""

    listings = ((item.get("offersV2") or {}).get("listings")) or []
    if isinstance(listings, list) and listings:
        chosen = next((l for l in listings if isinstance(l, dict) and l.get("isBuyBoxWinner")), None) or listings[0]
        if isinstance(chosen, dict):
            price_obj = chosen.get("price") or {}
            price_display = ((price_obj.get("money") or {}).get("displayAmount") or "").strip()
            savings_obj = price_obj.get("savings") or {}
            pct_raw = savings_obj.get("percentage")
            if isinstance(pct_raw, (int, float)) and pct_raw > 0:
                savings_pct = int(round(pct_raw))
            mrp_display = (((price_obj.get("savingBasis") or {}).get("money") or {}).get("displayAmount") or "").strip()
            avail_obj = chosen.get("availability") or {}
            avail_type = (avail_obj.get("type") or "").strip().upper()
            avail_msg = (avail_obj.get("message") or "").strip()

    if not any((title, image_url, price_display, detail_url)):
        return None
    return {
        "asin": asin,
        "title": title.strip(),
        "image_url": image_url.strip(),
        "detail_url": detail_url,
        "price_display": price_display,
        "mrp_display": mrp_display,
        "savings_pct": savings_pct,
        "avail_type": avail_type,
        "avail_msg": avail_msg,
        "fetched_at_ist": fetched_at_ist,
    }


async def fetch_amazon_creators_item(asin: str):
    """Return (card_dict, err_code) for a single Amazon ASIN using Creators API GetItems."""
    if not CREATORS_ENABLE_CARDS or not asin:
        return None, "creators_disabled"

    now = time.monotonic()
    cached = AMAZON_ITEM_CACHE.get(asin.upper())
    if cached and (now - cached[1]) < AMAZON_ITEM_CACHE_TTL_SECONDS:
        return cached[0], None

    endpoint = f"{CREATORS_API_BASE_URL}/catalog/v1/getItems"
    payload = {
        "itemIds": [str(asin).upper()],
        "itemIdType": "ASIN",
        "marketplace": CREATORS_MARKETPLACE,
        "partnerTag": AFFILIATE_TAG,
        "resources": [
            "itemInfo.title",
            "images.primary.large",
            "offersV2.listings.price",
            "offersV2.listings.availability",
        ],
    }

    for attempt in range(2):
        token, tok_err = await _get_creators_access_token(force_refresh=(attempt > 0))
        if not token:
            STATS["creators_fail"] += 1
            return None, tok_err

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "x-marketplace": CREATORS_MARKETPLACE,
        }
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.post(endpoint, json=payload, headers=headers)
            if resp.status_code == 401 and attempt == 0:
                print("[CREATORS API] 401 received, refreshing LwA token once...", flush=True)
                continue
            if resp.status_code != 200:
                snippet = resp.text[:160].replace("\n", " ")
                print(f"[CREATORS API] HTTP {resp.status_code} ({asin}): {snippet}", flush=True)
                STATS["creators_fail"] += 1
                return None, f"creators_http_{resp.status_code}"

            data = resp.json()
            items = ((data.get("itemsResult") or {}).get("items")) or []
            matched = next(
                (it for it in items if isinstance(it, dict) and str(it.get("asin", "")).upper() == asin.upper()),
                items[0] if items else None,
            )
            if not matched:
                errs = data.get("errors") or []
                err_code = errs[0].get("code", "item_not_found") if (errs and isinstance(errs[0], dict)) else "item_not_found"
                print(f"[CREATORS API] No item for {asin}: {err_code}", flush=True)
                STATS["creators_fail"] += 1
                return None, f"creators_{err_code}"

            fetched_at_ist = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
            card = _parse_creators_item(matched, asin.upper(), fetched_at_ist)
            if not card:
                STATS["creators_fail"] += 1
                return None, "creators_empty_item"

            AMAZON_ITEM_CACHE[asin.upper()] = (card, now)
            STATS["creators_ok"] += 1
            return card, None
        except Exception as e:
            print(f"[CREATORS API] Error ({asin}): {type(e).__name__}: {e}", flush=True)
            STATS["creators_fail"] += 1
            return None, f"creators_err:{type(e).__name__}"

    STATS["creators_fail"] += 1
    return None, "creators_retry_exhausted"


def _build_amazon_card_caption(card: dict, final_url: str, failed_count: int = 0, truncated_count: int = 0):
    """Format an Amazon Creators API product card caption (photo URL passed directly, never stored locally)."""
    title = (card.get("title") or "").strip()
    if len(title) > 180:
        title = title[:177].rstrip() + "..."
    lines = [f"<b>{html.escape(title)}</b>" if title else "<b>Amazon</b>"]

    price_display = (card.get("price_display") or "").strip()
    mrp_display = (card.get("mrp_display") or "").strip()
    savings_pct = card.get("savings_pct")
    if price_display:
        price_line = f"💰 <b>{html.escape(price_display)}</b>"
        extras = []
        if mrp_display and mrp_display != price_display:
            extras.append(f"<s>{html.escape(mrp_display)}</s>")
        if savings_pct:
            extras.append(f"({savings_pct}% off)")
        if extras:
            price_line += " " + " ".join(extras)
        lines.append(price_line)

    avail_type = (card.get("avail_type") or "").upper()
    avail_msg = (card.get("avail_msg") or "").strip()
    if avail_type in ("OUT_OF_STOCK", "UNAVAILABLE", "PREORDER", "IN_STOCK_SCARCE"):
        label = avail_msg or avail_type.replace("_", " ").title()
        lines.append(f"<i>{html.escape(label)}</i>")

    lines.extend(["", html.escape(final_url)])

    if price_display and card.get("fetched_at_ist"):
        lines.extend([
            "",
            f"<i>Price as of {html.escape(card['fetched_at_ist'])} — accurate as of this time &amp; subject to change on Amazon.in.</i>",
        ])

    notes = []
    if failed_count:
        plural = "link" if failed_count == 1 else "links"
        notes.append(f"{failed_count} {plural} couldn't be converted and were skipped.")
    if truncated_count:
        notes.append(f"Converted the first {MAX_LINKS_PER_MESSAGE} links (send the rest in another message).")
    if notes:
        lines.extend(["", f"<i>{html.escape(' '.join(notes))}</i>"])

    if BOT_FOOTER:
        lines.extend(["", html.escape(BOT_FOOTER)])

    caption_html = "\n".join(lines).strip()
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🛒 Go to Product", url=final_url)]])
    return caption_html, kb


async def convert_any_store_url(url: str, include_card: bool = False):
    """Returns (converted_url, store_label, err_code) or 4-tuple with card_dict when include_card=True."""
    orig_url = url
    parsed = urlparse(url)
    orig_host = (parsed.hostname or "").lower()

    def _ret(out_url, store_label, err_code, card=None):
        return (out_url, store_label, err_code, card) if include_card else (out_url, store_label, err_code)

    if is_skip_url(url):
        return _ret(url, None, "skipped_social_link")

    cache_key = orig_url.rstrip("/")
    now = time.monotonic()
    cached = CONVERT_CACHE.get(cache_key)
    if cached and (now - cached[2]) < CACHE_TTL_SECONDS:
        STATS["cache_hits"] += 1
        cached_card = None
        if include_card and cached[1] == "Amazon" and len(cached) >= 4 and cached[3]:
            amz_cached = AMAZON_ITEM_CACHE.get(cached[3])
            if amz_cached and (now - amz_cached[1]) < AMAZON_ITEM_CACHE_TTL_SECONDS:
                cached_card = amz_cached[0]
            elif CREATORS_ENABLE_CARDS:
                fetched_card, _ = await fetch_amazon_creators_item(cached[3])
                cached_card = fetched_card
        return _ret(cached[0], cached[1], None, cached_card)

    if host_matches(orig_host, ALL_SHORTENERS) or not is_canonical_store_product(url):
        prev_fail = STATS["last_fail"]
        STATS["last_fail"] = "none"
        expanded = await expand_short_url(url)
        if expanded:
            url = expanded
            parsed = urlparse(url)
        if STATS["last_fail"] == "none" and prev_fail != "none":
            STATS["last_fail"] = prev_fail
    host = (parsed.hostname or "").lower()

    if is_skip_url(url):
        return _ret(url, None, "skipped_social_link")

    store = detect_store(host) or detect_store(orig_host)

    # Amazon uses direct Associates tagging (optionally enriched via Creators API v3.2)
    if is_amazon_host(host):
        clean_host = host.removeprefix("m.")
        if not clean_host.startswith("www."):
            clean_host = f"www.{clean_host}"
        asin = extract_asin(parsed)
        card = None
        if asin:
            final_amz = f"https://{clean_host}/dp/{asin}?tag={AFFILIATE_TAG}"
            if include_card and CREATORS_ENABLE_CARDS:
                fetched_card, _ = await fetch_amazon_creators_item(asin)
                if fetched_card:
                    card = fetched_card
                    # Use Amazon's unmodified vended detailPageURL per Creators API best practices
                    if card.get("detail_url"):
                        final_amz = card["detail_url"]
        else:
            clean_path = re.sub(r"/ref=[^/?#]*", "", parsed.path)
            raw_query = parse_qs(parsed.query, keep_blank_values=True)
            clean_query = {
                k: v
                for k, v in raw_query.items()
                if k.lower() not in AMAZON_BLOAT_KEYS and not k.lower().startswith(BLOAT_PREFIXES)
            }
            clean_query["tag"] = [AFFILIATE_TAG]
            final_amz = urlunparse(("https", clean_host, clean_path, "", urlencode(clean_query, doseq=True), ""))
        CONVERT_CACHE[cache_key] = (final_amz, "Amazon", now, asin)
        return _ret(final_amz, "Amazon", None, card)

    # Short Amazon link failed to expand to amazon.* (avoid wasting an EarnKaro API call)
    if host_matches(orig_host, SHORT_AMAZON_DOMAINS):
        print(
            f"[AMZ EXPAND FAIL] orig={orig_url} final={url} last_fail={STATS['last_fail']}",
            flush=True,
        )
        return _ret(orig_url, None, "amazon_expand_failed")

    # Reject unsafe/private/invalid non-store URLs before calling EarnKaro
    url_is_safe = await is_safe_public_url(url)
    orig_is_safe = url_is_safe if orig_url == url else await is_safe_public_url(orig_url)
    if not url_is_safe and not orig_is_safe:
        return _ret(orig_url, None, "invalid_or_blocked_url")

    # All non-Amazon store links via EarnKaro
    clean_target = clean_ek_target_url(url) if store else url
    ek_link, err = (None, "invalid_or_blocked_url")
    if url_is_safe:
        ek_link, err = await convert_via_earnkaro(clean_target)
    if (
        not ek_link
        and orig_is_safe
        and err not in TOKEN_ERROR_CODES
        and orig_url.rstrip("/") != clean_target.rstrip("/")
    ):
        ek_link, err2 = await convert_via_earnkaro(orig_url)
        if not ek_link and err in ("earnkaro_unconverted_url", "invalid_or_blocked_url"):
            err = err2

    if ek_link:
        label = store or _fallback_store_label(clean_target)
        CONVERT_CACHE[cache_key] = (ek_link, label, now, None)
        return _ret(ek_link, label, None)

    return _ret(orig_url, None, err)


async def notify_admins_throttled(bot, alert_key: str, text: str):
    if not ADMIN_IDS:
        return
    now = time.monotonic()
    last_ts = LAST_ADMIN_ALERT.get(alert_key, 0.0)
    if last_ts and (now - last_ts) < ADMIN_ALERT_COOLDOWN:
        return
    LAST_ADMIN_ALERT[alert_key] = now
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(chat_id=admin_id, text=text, link_preview_options=NO_PREVIEW)
        except Exception as e:
            print(f"[ADMIN ALERT WARN] {admin_id}: {e}", flush=True)


def _get_log_targets() -> list:
    if not ENABLE_CONVERSION_LOGS:
        return []
    if LOG_CHAT_ID_RAW:
        if LOG_CHAT_ID_RAW.lstrip("-").isdigit():
            return [int(LOG_CHAT_ID_RAW)]
        return [LOG_CHAT_ID_RAW]
    return sorted(ADMIN_IDS)


def _format_user_label(user, fallback_chat_id: int):
    if not user:
        return f"Unknown (ID: {fallback_chat_id})", f"unknown ({fallback_chat_id})"
    full_name = " ".join(
        p for p in (getattr(user, "first_name", "") or "", getattr(user, "last_name", "") or "") if p
    ).strip() or "No Name"
    username = (getattr(user, "username", "") or "").strip().lstrip("@")
    uid = getattr(user, "id", fallback_chat_id)
    uname_html = f"@{html.escape(username)}" if username else "no username"
    uname_plain = f"@{username}" if username else "no username"
    user_html = f'<a href="tg://user?id={uid}">{html.escape(full_name)}</a> ({uname_html} | ID: <code>{uid}</code>)'
    user_plain = f"{full_name} ({uname_plain} | ID: {uid})"
    return user_html, user_plain


async def log_conversion_event(bot, user, chat_id: int, conversions: list, failed_count: int = 0):
    """Send a silent Telegram log (and console log) showing who converted which links."""
    ts_ist = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
    user_html, user_plain = _format_user_label(user, chat_id)

    plain_items = [f"{store}: {orig} -> {conv}" for orig, conv, store in conversions]
    print(f"[CONV] {ts_ist} | {user_plain} | {' ; '.join(plain_items)} | skipped={failed_count}", flush=True)

    targets = _get_log_targets()
    if not targets:
        return

    lines = [
        "📊 <b>Link Converted</b>",
        f"<b>User:</b> {user_html}",
        f"<b>Time:</b> {ts_ist}",
        "",
    ]
    for idx, (orig_url, conv_url, store) in enumerate(conversions, 1):
        prefix = f"{idx}. " if len(conversions) > 1 else ""
        lines.append(f"<b>{prefix}{html.escape(store)}</b>")
        lines.append(f"From: {html.escape(orig_url)}")
        lines.append(f"To: {html.escape(conv_url)}")
        lines.append("")
    if failed_count:
        plural = "link" if failed_count == 1 else "links"
        lines.append(f"<i>({failed_count} {plural} skipped / failed)</i>")

    log_html = "\n".join(lines).strip()
    if len(log_html) > 4000:
        log_html = log_html[:3950].rsplit("\n", 1)[0] + "\n…(truncated)"

    for target in targets:
        try:
            await bot.send_message(
                chat_id=target,
                text=log_html,
                parse_mode=ParseMode.HTML,
                disable_notification=True,
                link_preview_options=NO_PREVIEW,
            )
        except Exception as e:
            print(f"[CONV LOG WARN] target={target}: {type(e).__name__}: {e}", flush=True)


def build_customer_reply(results: list, failed_count: int, truncated_count: int):
    """Build concise reply HTML and inline Go to Product buttons for converted links."""
    lines = []
    buttons = []
    single = len(results) == 1

    for idx, (converted_url, store) in enumerate(results, 1):
        heading = html.escape(store) if single else f"{idx}. {html.escape(store)}"
        lines.append(f"<b>{heading}</b>")
        lines.append("")
        lines.append(html.escape(converted_url))
        lines.append("")
        btn_label = "🛒 Go to Product" if single else f"🛒 Go to Product #{idx}"
        buttons.append([InlineKeyboardButton(btn_label[:60], url=converted_url)])

    notes = []
    if failed_count:
        plural = "link" if failed_count == 1 else "links"
        notes.append(f"{failed_count} {plural} couldn't be converted and were skipped.")
    if truncated_count:
        notes.append(f"Converted the first {MAX_LINKS_PER_MESSAGE} links (send the rest in another message).")

    if notes:
        lines.append(f"<i>{html.escape(' '.join(notes))}</i>")
    if BOT_FOOTER:
        if notes:
            lines.append("")
        lines.append(html.escape(BOT_FOOTER))

    reply_html = "\n".join(lines).strip()

    # Fallback if several ultra-long URLs push past Telegram's 4096-character limit
    if len(reply_html) > 3950:
        compact_lines = ["Here are your converted links — tap a button below to open:"]
        if notes:
            compact_lines.extend(["", f"<i>{html.escape(' '.join(notes))}</i>"])
        if BOT_FOOTER:
            compact_lines.extend(["", html.escape(BOT_FOOTER)])
        reply_html = "\n".join(compact_lines).strip()

    return reply_html, InlineKeyboardMarkup(buttons)


def friendly_error_message(errors: list, only_social: bool) -> str:
    if only_social:
        return (
            "That looks like a Telegram, WhatsApp, or social media link. "
            "Please send a shopping product link from Amazon, Flipkart, Myntra, Ajio, etc."
        )
    if any(e in TOKEN_ERROR_CODES for e in errors):
        return (
            "Sorry, conversion for this store is temporarily unavailable. "
            "Please try again in a little while."
        )
    if "amazon_expand_failed" in errors:
        return (
            "I couldn't open that shortened Amazon link right now. "
            "Please send the full amazon.in product link instead."
        )
    return (
        "Sorry, I couldn't convert that link. "
        "Please make sure it's a direct product page link from a supported shopping app/site "
        "(like Amazon, Flipkart, Myntra, Ajio, Meesho, Nykaa, or Croma)."
    )


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or message.chat.type != "private":
        return
    welcome = (
        "Hi! Send me a product link from Amazon, Flipkart, Myntra, Ajio, Meesho, Nykaa, Croma, "
        "or other supported shopping apps, and I'll reply with a ready-to-open link.\n\n"
        "You can send up to "
        f"{MAX_LINKS_PER_MESSAGE} links per message (or share straight from the shopping app).\n\n"
        "Disclosure (#ad): Links returned by this bot are paid affiliate links. "
        "As an Amazon Associate I earn from qualifying purchases."
    )
    await message.reply_text(welcome, link_preview_options=NO_PREVIEW)


async def handle_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or message.chat.type != "private":
        return
    if not ADMIN_IDS:
        await message.reply_text("ADMIN_ID is not configured on Render.", link_preview_options=NO_PREVIEW)
        return
    if not message.from_user or message.from_user.id not in ADMIN_IDS:
        return
    ek_status = f"set ({len(EARNKARO_API_TOKEN)} chars)" if EARNKARO_API_TOKEN else "MISSING"
    lines = [
        "Balaji Link Converter Status",
        "- Mode: DM Link Converter (channel posting OFF)",
        f"- AFFILIATE_TAG: {AFFILIATE_TAG or 'MISSING'}",
        f"- EARNKARO_API_TOKEN: {ek_status}",
        f"- Creators API: {'ON' if CREATORS_ENABLE_CARDS else 'OFF'} ({CREATORS_MARKETPLACE} | ok={STATS['creators_ok']} fail={STATS['creators_fail']} | token cached={'yes' if (_CREATORS_TOKEN_CACHE['token'] and time.monotonic() < _CREATORS_TOKEN_CACHE['expires_at']) else 'no'})",
        f"- EARNKARO_CONVERTER_URL: {EARNKARO_CONVERTER_URL}",
        f"- Cooldown: {USER_COOLDOWN_SECONDS:.0f}s | Max links/msg: {MAX_LINKS_PER_MESSAGE}",
        f"- Cache: {len(CONVERT_CACHE)} entries (TTL {CACHE_TTL_SECONDS // 60}m)",
        f"- Conversions: {STATS['ok']} ok | {STATS['failed']} failed | {STATS['cache_hits']} cache hits",
        f"- Last fail: {STATS['last_fail']}",
        f"- ADMIN_IDS: {sorted(ADMIN_IDS)}",
        f"- Conversion logs: {'ON' if (ENABLE_CONVERSION_LOGS and _get_log_targets()) else 'OFF'} -> {_get_log_targets() or 'console only'} (log admin: {'yes' if LOG_ADMIN_TESTS else 'no'})",
    ]
    await message.reply_text("\n".join(lines), link_preview_options=NO_PREVIEW)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or message.chat.type != "private":
        return

    raw_text = message.text or message.caption or ""
    urls = extract_urls_from_message(message, raw_text)
    if not urls:
        await message.reply_text(
            "Send me a product link from Amazon, Flipkart, Myntra, Ajio, etc., and I'll convert it for you.",
            link_preview_options=NO_PREVIEW,
        )
        return

    now = time.monotonic()
    _prune_caches(now)
    user_id = message.from_user.id if message.from_user else message.chat_id
    is_admin = bool(ADMIN_IDS and message.from_user and message.from_user.id in ADMIN_IDS)

    if not is_admin and USER_COOLDOWN_SECONDS > 0:
        last_ts = USER_LAST_REQUEST.get(user_id, 0.0)
        if last_ts and (now - last_ts) < USER_COOLDOWN_SECONDS:
            wait_s = max(1, int(USER_COOLDOWN_SECONDS - (now - last_ts) + 0.99))
            await message.reply_text(
                f"Please wait {wait_s}s before sending another link.",
                link_preview_options=NO_PREVIEW,
            )
            return
    USER_LAST_REQUEST[user_id] = now

    try:
        await context.bot.send_chat_action(chat_id=message.chat_id, action=ChatAction.TYPING)
    except Exception:
        pass

    candidate_urls = urls[:MAX_LINKS_PER_MESSAGE]
    truncated_count = max(0, len(urls) - len(candidate_urls))

    results = []
    cards = []
    log_entries = []
    seen_converted = set()
    errors = []
    social_only = True
    failed_count = 0

    for u in candidate_urls:
        converted, store, err, card = await convert_any_store_url(u, include_card=True)
        if err == "skipped_social_link":
            continue
        social_only = False
        if store and converted and not err:
            norm_conv = converted.rstrip("/")
            if norm_conv not in seen_converted:
                seen_converted.add(norm_conv)
                results.append((converted, store))
                cards.append(card)
                log_entries.append((u, converted, store))
                STATS["ok"] += 1
        else:
            failed_count += 1
            STATS["failed"] += 1
            if err:
                errors.append(err)
                if err != "amazon_expand_failed" or STATS["last_fail"] == "none":
                    STATS["last_fail"] = f"{err}:{u[:80]}"

    if any(e in TOKEN_ERROR_CODES for e in errors):
        first_tok_err = next(e for e in errors if e in TOKEN_ERROR_CODES)
        await notify_admins_throttled(
            context.bot,
            "ek_auth",
            f"⚠️ EarnKaro token/API alert in link-converter bot ({first_tok_err}). "
            "Amazon links still work, but please check EARNKARO_API_TOKEN on Render.",
        )

    if not results:
        err_text = friendly_error_message(errors, only_social=social_only)
        if is_admin and not social_only:
            err_text += f"\n\n[Admin debug] {STATS['last_fail']}"
        await message.reply_text(
            err_text,
            link_preview_options=NO_PREVIEW,
        )
        return

    sent_card = False
    if len(results) == 1 and cards[0]:
        card_url = results[0][0]
        caption_html, card_kb = _build_amazon_card_caption(
            cards[0],
            card_url,
            failed_count=failed_count,
            truncated_count=truncated_count,
        )
        img_url = cards[0].get("image_url") or ""
        if img_url and len(caption_html) <= 1024:
            try:
                await message.reply_photo(
                    photo=img_url,
                    caption=caption_html,
                    parse_mode=ParseMode.HTML,
                    reply_markup=card_kb,
                )
                sent_card = True
            except Exception as photo_err:
                print(f"[CREATORS PHOTO WARN] Fallback to text: {type(photo_err).__name__}: {photo_err}", flush=True)
        if not sent_card:
            await message.reply_text(
                caption_html,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW,
                reply_markup=card_kb,
            )
            sent_card = True

    if not sent_card:
        reply_html, keyboard = build_customer_reply(results, failed_count, truncated_count)
        await message.reply_text(
            reply_html,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW,
            reply_markup=keyboard,
        )

    if log_entries and (not is_admin or LOG_ADMIN_TESTS):
        await log_conversion_event(
            context.bot,
            message.from_user,
            message.chat_id,
            log_entries,
            failed_count=failed_count,
        )


class HealthHandler(tornado.web.RequestHandler):
    def get(self):
        self.set_status(200)
        self.write("OK")

    def head(self):
        self.set_status(200)


class TelegramWebhookHandler(tornado.web.RequestHandler):
    def initialize(self, ptb_app, secret_token: str):
        self.ptb_app = ptb_app
        self.secret_token = secret_token

    async def post(self):
        header_secret = self.request.headers.get("X-Telegram-Bot-Api-Secret-Token", "").strip()
        if self.secret_token and header_secret != self.secret_token:
            self.set_status(403)
            self.write("Forbidden")
            return
        try:
            data = json.loads(self.request.body.decode("utf-8"))
            update = Update.de_json(data, self.ptb_app.bot)
            await self.ptb_app.process_update(update)
        except Exception:
            traceback.print_exc()
            sys.stdout.flush()
        self.set_status(200)
        self.write("OK")


async def run_web_server(ptb_app, render_url: str, port: int):
    # Bind port early so Render health checks pass immediately during startup
    web_app = tornado.web.Application([
        (r"/", HealthHandler),
        (r"/health", HealthHandler),
        (r"/webhook", TelegramWebhookHandler, {"ptb_app": ptb_app, "secret_token": WEBHOOK_SECRET}),
    ])
    web_app.listen(port, address="0.0.0.0")
    await ptb_app.initialize()
    await ptb_app.start()
    webhook_url = f"{render_url.rstrip('/')}/webhook"
    await ptb_app.bot.set_webhook(
        url=webhook_url,
        secret_token=WEBHOOK_SECRET,
        allowed_updates=["message"],
        drop_pending_updates=True,
    )
    ek_state = f"ON ({len(EARNKARO_API_TOKEN)} chars)" if EARNKARO_API_TOKEN else "MISSING"
    cr_state = "ON" if CREATORS_ENABLE_CARDS else "OFF"
    print(
        f"DM Link Converter live on port {port} | Webhook: {webhook_url} "
        f"| EarnKaro: {ek_state} | Creators API: {cr_state} | Cooldown: {USER_COOLDOWN_SECONDS:.0f}s | Max links: {MAX_LINKS_PER_MESSAGE}",
        flush=True,
    )
    await asyncio.Event().wait()


def main():
    if not BOT_TOKEN or not AFFILIATE_TAG:
        print("ERROR: BOT_TOKEN or AFFILIATE_TAG is missing.", flush=True)
        sys.exit(1)
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler(["start", "help"], handle_start))
    app.add_handler(CommandHandler("status", handle_status))
    app.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, handle_message))
    render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
    if not render_url and os.environ.get("RENDER_SERVICE_NAME", "").strip():
        render_url = f"https://{os.environ.get('RENDER_SERVICE_NAME', '').strip()}.onrender.com"
    if render_url:
        asyncio.run(run_web_server(app, render_url, int(os.environ.get("PORT", 10000))))
    else:
        app.run_polling(allowed_updates=["message"], drop_pending_updates=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        sys.exit(1)
