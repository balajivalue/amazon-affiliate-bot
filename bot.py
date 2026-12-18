import asyncio
import hashlib
import html
import json
import os
import re
import sys
import time
import traceback
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse, unquote

import httpx
import tornado.web
from telegram import Update, LinkPreviewOptions, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)

URL_REGEX = re.compile(
    r"(?:https?://|www\.|(?:amzn|amazn|fktr|fkrt|myntr|myntra|ajiio|bitli|spoo|ekaro|extp|clnk|wishlink|cutt|bit)\.[a-z]{2,}/)\S+",
    re.IGNORECASE,
)
ASIN_REGEX = re.compile(
    r"(?:amazon\.[a-z.]+|amzn\.in)/(?:[^?\s]+/)?(?:dp|gp/product|gp/aw/d|gp/offer-listing|product-reviews|exec/obidos/ASIN|product|d)/([A-Z0-9]{10})(?=[/?#]|$)",
    re.IGNORECASE,
)
GENERIC_ASIN_PATH_REGEX = re.compile(
    r"/(?:dp|gp/product|gp/aw/d|gp/offer-listing|exec/obidos/ASIN|product|d)/([A-Z0-9]{10})(?:[/?#]|$)",
    re.IGNORECASE,
)
MYNTRA_ID_REGEX = re.compile(r"/(?:(\d{6,10})/buy|(?:product|reviews|p)/(\d{6,10})|(\d{6,10})/?$)", re.IGNORECASE)
EMBEDDED_TARGET_REGEX = re.compile(
    r"https?://(?:www\.|m\.)?(?:myntra\.com|amazon\.in|amzn\.in|flipkart\.com|shopsy\.in|ajio\.com|meesho\.com|nykaa\.com|nykaafashion\.com|croma\.com|tatacliq\.com|jiomart\.com|reliancedigital\.in|snapdeal\.com|firstcry\.com)[^\s\"'<>\\]+",
    re.IGNORECASE,
)
EMBEDDED_MYNTRA_SCHEME_REGEX = re.compile(
    r"myntra://[^\s\"'<>\\]{0,140}?/(\d{6,10})(?=/|\?|&|$)",
    re.IGNORECASE,
)

SHORT_AMAZON_DOMAINS = (
    "amzn.to", "amzn.in", "amzn.eu", "amzn.asia", "amazn.lt", "amazn.in", "amazn.to", "a.co",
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

IMAGE_PATTERNS = (
    re.compile(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](https://[^"\']+)["\']', re.IGNORECASE),
    re.compile(r'<meta[^>]+content=["\'](https://[^"\']+)["\'][^>]+property=["\']og:image["\']', re.IGNORECASE),
    re.compile(r'"hiRes"\s*:\s*"(https://m\.media-amazon\.com/images/I/[^"]+\.(?:jpg|jpeg|png|webp))"', re.IGNORECASE),
    re.compile(r'data-old-hires="(https://m\.media-amazon\.com/images/I/[^"]+\.(?:jpg|jpeg|png|webp))"', re.IGNORECASE),
)
BAD_IMAGE_TERMS = ("sprite", "logo", "icon", "pixel", "captcha", "amazon-avatars", ".gif")

COMPETITOR_TG_LINK_REGEX = re.compile(r"https?://(?:www\.)?(?:t\.me|telegram\.me)/\S+", re.IGNORECASE)
# Preserves price tags & times (@200, @1499/-, @Rs299, @INR499, @10am) while stripping competitor handles
MENTION_REGEX = re.compile(r"(?<!\w)@(?!(?:rs|inr)\d+\b)([A-Za-z][A-Za-z0-9_]{3,})", re.IGNORECASE)
ALLOWED_HANDLES = {"balajivaluezone", "shreebalaji1"}
EMPTY_PROMO_LINE_REGEX = re.compile(
    r"(?im)^[\s👉👇🔗📢✅🔥💥•\-|:;]*"
    r"(?:join(?:\s+us|\s+now|\s+here|\s+channel)?|follow(?:\s+us)?|subscribe|channel|telegram|via|credit|shared\s+by)"
    r"[\s:;\-👉👇🔗📢•|]*$"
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
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
    },
    {
        "User-Agent": "TelegramBot (like TwitterBot)",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    },
    {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
    },
)
SOCIAL_USER_AGENTS = (
    "WhatsApp/2.24.18.78 A",
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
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

USER_VOTES = {}
RECENT_WA_POSTS = {}
DEDUP_TTL_SECONDS = 900


def normalize_channel_id(raw: str) -> str:
    raw = re.sub(r"^(https?://)?(www\.)?t\.me/", "", raw.strip(), flags=re.IGNORECASE).strip("/")
    if not raw:
        return ""
    return raw if (raw.startswith("@") or raw.lstrip("-").isdigit()) else f"@{raw}"


CHANNEL_ID = normalize_channel_id(os.environ.get("CHANNEL_ID", ""))


def build_reaction_keyboard(c0: int = 0, c1: int = 0, c2: int = 0) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(f"🔥 Loot ({c0})", callback_data=f"vote:0:{c0}:{c1}:{c2}"),
        InlineKeyboardButton(f"👎 Costly ({c1})", callback_data=f"vote:1:{c0}:{c1}:{c2}"),
        InlineKeyboardButton(f"❌ Over ({c2})", callback_data=f"vote:2:{c0}:{c1}:{c2}"),
    ]])


def host_matches(host: str, domains) -> bool:
    h = host.lower().strip(".")
    return any(h == d or h.endswith("." + d) for d in domains)


def is_amazon_host(host: str) -> bool:
    return bool(re.search(r"(?:^|\.)amazon\.[a-z.]+$", host.lower()))


def is_skip_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return host_matches(host, SKIP_CONVERSION_DOMAINS)


def clean_matched_url(raw_url: str):
    trimmed = raw_url.rstrip(".,;:!?)\"'>]")
    suffix = raw_url[len(trimmed):]
    normalized = trimmed if trimmed.lower().startswith(("http://", "https://")) else f"https://{trimmed}"
    return normalized, suffix


def safe_multi_unquote(val: str) -> str:
    cur = val.strip()
    for _ in range(3):
        nxt = unquote(cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def clean_competitor_tags(text: str) -> str:
    cleaned = COMPETITOR_TG_LINK_REGEX.sub(
        lambda m: m.group(0) if "balajivaluezone" in m.group(0).lower() else "", text
    )
    cleaned = MENTION_REGEX.sub(
        lambda m: f"@{m.group(1)}" if m.group(1).lower() in ALLOWED_HANDLES else "", cleaned
    )
    cleaned = EMPTY_PROMO_LINE_REGEX.sub("", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def attach_hidden_links(message, cleaned: str) -> str:
    if not message:
        return cleaned
    extra_urls = []
    for attr in ("entities", "caption_entities"):
        for ent in getattr(message, attr, None) or []:
            url = getattr(ent, "url", None)
            if isinstance(url, str) and url.strip():
                extra_urls.append(url.strip())
    markup = getattr(message, "reply_markup", None)
    for row in getattr(markup, "inline_keyboard", None) or []:
        for btn in row:
            url = getattr(btn, "url", None)
            if isinstance(url, str) and url.strip():
                extra_urls.append(url.strip())
    for u in extra_urls:
        low = u.lower()
        if ("t.me/" in low or "telegram.me/" in low) and "balajivaluezone" not in low:
            continue
        if u not in cleaned:
            cleaned = f"{cleaned}\n{u}".strip()
    return cleaned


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
    h = host.lower()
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
    host = parsed.netloc.lower()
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
    host = parsed.netloc.lower().removeprefix("www.")
    qs_low = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
    for k in WRAPPER_QUERY_KEYS:
        vals = qs_low.get(k)
        if not vals:
            continue
        candidate = safe_multi_unquote(vals[0])
        if candidate.lower().startswith(("http://", "https://")):
            cand_host = urlparse(candidate).netloc.lower().removeprefix("www.")
            if cand_host and cand_host != host:
                return candidate
        if candidate.lower().startswith("myntra://"):
            sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(candidate)
            if sm:
                return f"https://www.myntra.com/{sm.group(1)}/buy"
    return None


def find_embedded_store_url(body: str):
    cleaned_body = html.unescape(body.replace(r"\/", "/").replace(r"\u0026", "&"))
    for variant in (cleaned_body, safe_multi_unquote(cleaned_body)):
        for m in EMBEDDED_TARGET_REGEX.finditer(variant):
            cand = m.group(0).rstrip(".,;:!?)\"'>]")
            if is_canonical_store_product(cand):
                return cand
        sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(variant)
        if sm:
            return f"https://www.myntra.com/{sm.group(1)}/buy"
    return None


async def expand_short_url(url: str) -> str:
    current = url
    visited = set()
    deadline = time.monotonic() + 14.0
    header_idx = 0

    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=8.0) as client:
            for _ in range(10):
                if time.monotonic() >= deadline or current in visited:
                    break
                visited.add(current)

                if is_canonical_store_product(current):
                    return current

                unwrapped = unwrap_query_redirect(current)
                if unwrapped and unwrapped not in visited:
                    current = unwrapped
                    continue

                if current.lower().startswith("myntra://"):
                    sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(current)
                    if sm:
                        return f"https://www.myntra.com/{sm.group(1)}/buy"
                    break

                headers = HEADER_POOL[header_idx % len(HEADER_POOL)]
                response = await client.get(current, headers=headers)
                if response.is_redirect:
                    location = (response.headers.get("location") or "").strip()
                    if not location:
                        break
                    if location.lower().startswith("intent://"):
                        fb = re.search(r"S\.browser_fallback_url=([^;]+)", location)
                        if fb:
                            location = safe_multi_unquote(fb.group(1))
                        elif "scheme=myntra" in location.lower():
                            sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(
                                "myntra://" + location[len("intent://"):].split("#", 1)[0]
                            )
                            if sm:
                                return f"https://www.myntra.com/{sm.group(1)}/buy"
                            break
                        else:
                            location = "https://" + location[len("intent://"):].split("#", 1)[0]
                    elif location.lower().startswith("myntra://"):
                        sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(location)
                        if sm:
                            return f"https://www.myntra.com/{sm.group(1)}/buy"
                        break
                    current = str(response.url.join(location))
                    continue

                if response.status_code in (403, 406, 429) and header_idx + 1 < len(HEADER_POOL):
                    header_idx += 1
                    visited.discard(current)
                    continue

                ctype = (response.headers.get("content-type") or "").lower()
                host = urlparse(current).netloc.lower()
                if (
                    response.status_code == 200
                    and ("text/html" in ctype or "text/plain" in ctype or not ctype)
                    and not any(s in host for s in STORE_HOST_KEYWORDS)
                ):
                    body = response.text[:65536]
                    embedded = find_embedded_store_url(body)
                    if embedded:
                        return embedded
                    unesc = html.unescape(body.replace(r"\/", "/").replace(r"\u0026", "&"))
                    m = META_REFRESH_REGEX.search(unesc) or JS_REDIRECT_REGEX.search(unesc)
                    if m:
                        target = m.group(1).strip()
                        if not target.lower().startswith(("javascript:", "mailto:", "about:", "#")):
                            next_url = str(response.url.join(target))
                            if next_url not in visited:
                                current = next_url
                                continue
                break
    except Exception as e:
        print(f"[EXPAND WARN] {url} -> {type(e).__name__}: {e}", flush=True)
    return current


def clean_ek_target_url(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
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
        return clean_matched_url(m.group(0))[0] if m else ""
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


async def convert_any_store_url(url: str):
    orig_url = url
    parsed = urlparse(url)
    orig_host = parsed.netloc.lower()

    if is_skip_url(url):
        return url, None, None, None, "skipped_social_link"

    if host_matches(orig_host, ALL_SHORTENERS) or not is_canonical_store_product(url):
        expanded = await expand_short_url(url)
        if expanded:
            url = expanded
            parsed = urlparse(url)
    host = parsed.netloc.lower()

    store = detect_store(host) or detect_store(orig_host)

    # Amazon uses direct Associates tagging (no EarnKaro token needed)
    if is_amazon_host(host):
        clean_host = host.removeprefix("m.")
        if not clean_host.startswith("www."):
            clean_host = f"www.{clean_host}"
        asin = extract_asin(parsed)
        if asin:
            final_amz = f"https://{clean_host}/dp/{asin}?tag={AFFILIATE_TAG}"
            return final_amz, "Amazon", asin, f"https://{clean_host}/dp/{asin}", None
        clean_path = re.sub(r"/ref=[^/?#]*", "", parsed.path)
        raw_query = parse_qs(parsed.query, keep_blank_values=True)
        clean_query = {
            k: v
            for k, v in raw_query.items()
            if k.lower() not in AMAZON_BLOAT_KEYS and not k.lower().startswith(BLOAT_PREFIXES)
        }
        clean_query["tag"] = [AFFILIATE_TAG]
        final_amz = urlunparse(("https", clean_host, clean_path, "", urlencode(clean_query, doseq=True), ""))
        return final_amz, "Amazon", None, final_amz, None

    # All non-Amazon store links (Flipkart, Shopsy, Myntra, Ajio, Meesho, Nykaa, Croma, or any EarnKaro-supported retailer)
    clean_target = clean_ek_target_url(url) if store else url
    ek_link, err = await convert_via_earnkaro(clean_target)
    if (
        not ek_link
        and err not in ("missing_earnkaro_token", "earnkaro_http_401", "earnkaro_http_403")
        and orig_url.rstrip("/") != clean_target.rstrip("/")
    ):
        # Fallback: some shorteners convert better directly if the retailer blocked expansion
        ek_link, err2 = await convert_via_earnkaro(orig_url)
        if not ek_link and err == "earnkaro_unconverted_url":
            err = err2

    if ek_link:
        preview_url = clean_target if is_canonical_store_product(clean_target) else None
        return ek_link, (store or "Deal"), None, preview_url, None

    return orig_url, None, None, None, err


async def fetch_product_image_bytes(asin: str = None, product_url: str = None):
    target_url = f"https://www.amazon.in/dp/{asin}" if asin else product_url
    if not target_url:
        return None, "No product URL"
    image_url = None
    for ua in SOCIAL_USER_AGENTS:
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=8.0,
                headers={"User-Agent": ua, "Accept-Language": "en-IN,en;q=0.9"},
            ) as client:
                response = await client.get(target_url)
                if response.status_code != 200 or "Type the characters you see in this image" in response.text:
                    continue
                for pattern in IMAGE_PATTERNS:
                    match = pattern.search(response.text)
                    if match:
                        candidate = html.unescape(match.group(1)).replace("\\/", "/").strip()
                        if candidate.startswith("https://") and not any(bad in candidate.lower() for bad in BAD_IMAGE_TERMS):
                            image_url = candidate
                            break
                if image_url:
                    break
        except Exception:
            continue
    if not image_url:
        return None, "Store blocked preview fetch"
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=8.0,
            headers={"User-Agent": SOCIAL_USER_AGENTS[0]},
        ) as client:
            img_resp = await client.get(image_url)
            if img_resp.status_code == 200 and len(img_resp.content) > 3000:
                return img_resp.content, "ok"
    except Exception:
        pass
    return None, "Could not download image"


async def format_message_html(text: str):
    parts, last_idx, changed = [], 0, False
    first_asin, first_product_url, last_err = None, None, "no_supported_store_link"
    for match in URL_REGEX.finditer(text):
        parts.append(html.escape(text[last_idx:match.start()]))
        raw_url = match.group(0)
        clean_url, suffix = clean_matched_url(raw_url)

        if is_skip_url(clean_url):
            parts.append(html.escape(raw_url))
            last_idx = match.end()
            continue

        converted, store, asin, clean_target, err = await convert_any_store_url(clean_url)
        if err:
            last_err = err
        if asin and not first_asin:
            first_asin = asin
        if clean_target and not first_product_url:
            first_product_url = clean_target

        if store and converted and converted.rstrip("/") != clean_url.rstrip("/"):
            changed = True
            safe_href = html.escape(converted, quote=True)
            if len(converted) > 65:
                parts.append(f'<a href="{safe_href}">👉 Grab Deal on {html.escape(store)}</a>')
            else:
                parts.append(f'<a href="{safe_href}">{html.escape(converted)}</a>')
        else:
            parts.append(html.escape(raw_url[:-len(suffix)] if suffix else raw_url))
        parts.append(html.escape(suffix))
        last_idx = match.end()

    parts.append(html.escape(text[last_idx:]))
    return "".join(parts), changed, first_asin, first_product_url, last_err


async def publish_converted_deal(bot, raw_text: str, photo_file_id: str = None, video_file_id: str = None):
    skip_auto_photo = bool(re.search(r"(?i)#nophoto\b", raw_text))
    cleaned_text = clean_competitor_tags(re.sub(r"(?i)\s*#nophoto\b", "", raw_text))
    if not URL_REGEX.search(cleaned_text):
        return {"ok": False, "reason": "no_url"}

    final_html, changed, first_asin, first_product_url, last_err = await format_message_html(cleaned_text)
    if not changed:
        return {"ok": False, "reason": last_err}
    if not CHANNEL_ID:
        return {"ok": False, "reason": "channel_id_missing", "html": final_html}

    keyboard = build_reaction_keyboard(0, 0, 0)
    posted_with_photo, fallback_note = False, ""

    if photo_file_id and len(final_html) <= 1024:
        await bot.send_photo(
            chat_id=CHANNEL_ID, photo=photo_file_id, caption=final_html,
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )
        posted_with_photo = True
    elif video_file_id and len(final_html) <= 1024:
        await bot.send_video(
            chat_id=CHANNEL_ID, video=video_file_id, caption=final_html,
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )
    else:
        if not skip_auto_photo and (first_asin or first_product_url) and len(final_html) <= 1000:
            image_bytes, status = await fetch_product_image_bytes(asin=first_asin, product_url=first_product_url)
            if image_bytes:
                try:
                    await bot.send_photo(
                        chat_id=CHANNEL_ID, photo=image_bytes, caption=final_html,
                        parse_mode=ParseMode.HTML, reply_markup=keyboard,
                    )
                    posted_with_photo = True
                except Exception as photo_err:
                    fallback_note = f" (text only: {photo_err})"
            else:
                fallback_note = f" (text only: {status})"
        if not posted_with_photo:
            await bot.send_message(
                chat_id=CHANNEL_ID, text=final_html, parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW, reply_markup=keyboard,
            )

    return {
        "ok": True, "posted_with_photo": posted_with_photo,
        "fallback_note": fallback_note, "html": final_html, "asin": first_asin,
    }


def is_duplicate_whatsapp(text: str) -> bool:
    now = time.time()
    for k in [k for k, ts in RECENT_WA_POSTS.items() if now - ts > DEDUP_TTL_SECONDS]:
        RECENT_WA_POSTS.pop(k, None)
    digest = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    if digest in RECENT_WA_POSTS:
        return True
    RECENT_WA_POSTS[digest] = now
    return False


async def handle_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or message.chat.type != "private":
        return
    if ADMIN_IDS and (not message.from_user or message.from_user.id not in ADMIN_IDS):
        return
    ek_status = f"set ({len(EARNKARO_API_TOKEN)} chars)" if EARNKARO_API_TOKEN else "MISSING"
    lines = [
        "Balaji Bot Status",
        f"- CHANNEL_ID: {CHANNEL_ID or 'MISSING'}",
        f"- AFFILIATE_TAG: {AFFILIATE_TAG or 'MISSING'}",
        f"- EARNKARO_API_TOKEN: {ek_status}",
        f"- EARNKARO_CONVERTER_URL: {EARNKARO_CONVERTER_URL}",
        f"- ADMIN_IDS: {sorted(ADMIN_IDS) if ADMIN_IDS else 'open (any DM)'}",
    ]
    await message.reply_text("\n".join(lines), link_preview_options=NO_PREVIEW)


async def handle_vote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return
    parts = query.data.split(":")
    if len(parts) != 5 or parts[0] != "vote":
        return
    try:
        choice, counts = int(parts[1]), [int(parts[2]), int(parts[3]), int(parts[4])]
    except ValueError:
        return
    if choice not in (0, 1, 2):
        return
    msg, user = query.message, query.from_user
    if msg and user:
        if len(USER_VOTES) > 10000:
            USER_VOTES.clear()
        vote_key = (msg.chat_id, msg.message_id, user.id)
        prev = USER_VOTES.get(vote_key)
        if prev == choice:
            await query.answer("You already voted for this!", show_alert=False)
            return
        if prev is not None:
            counts[prev] = max(0, counts[prev] - 1)
        counts[choice] += 1
        USER_VOTES[vote_key] = choice
    else:
        counts[choice] += 1
    try:
        await query.edit_message_reply_markup(reply_markup=build_reaction_keyboard(*counts))
    except Exception:
        pass
    await query.answer("Thanks for your feedback!", show_alert=False)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or message.chat.type != "private":
        return
    if ADMIN_IDS and (not message.from_user or message.from_user.id not in ADMIN_IDS):
        return
    raw_text = message.text or message.caption or ""
    enriched = attach_hidden_links(message, raw_text)
    if not enriched or not URL_REGEX.search(clean_competitor_tags(re.sub(r"(?i)\s*#nophoto\b", "", enriched))):
        return
    try:
        result = await publish_converted_deal(
            context.bot,
            enriched,
            photo_file_id=message.photo[-1].file_id if message.photo else None,
            video_file_id=message.video.file_id if message.video else None,
        )
    except Exception as e:
        await message.reply_text(f"⚠️ Link converted, but could not post to {CHANNEL_ID}.\nReason: {e}")
        return
    if not result.get("ok"):
        await message.reply_text(f"ℹ️ Could not convert link ({result.get('reason')}).")
        return
    status_label = "with photo " if result.get("posted_with_photo") else ""
    await message.reply_text(
        f"✅ Posted {status_label}to {html.escape(CHANNEL_ID)}!{html.escape(result.get('fallback_note', ''))}\n\n{result['html']}",
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW,
    )


class HealthHandler(tornado.web.RequestHandler):
    def get(self):
        self.set_status(200)
        self.write("OK")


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


class WhatsAppWebhookHandler(tornado.web.RequestHandler):
    def initialize(self, ptb_app):
        self.ptb_app = ptb_app

    def _param(self, name: str, json_data: dict) -> str:
        val = self.get_argument(name, default=None)
        if val is not None:
            return str(val).strip()
        return str(json_data[name]).strip() if (name in json_data and json_data[name] is not None) else ""

    async def _handle_whatsapp(self):
        raw_body = self.request.body.decode("utf-8", errors="ignore").strip() if self.request.body else ""
        try:
            json_data = json.loads(raw_body) if raw_body.startswith("{") else {}
            if not isinstance(json_data, dict):
                json_data = {}
        except Exception:
            json_data = {}

        secret = self._param("secret", json_data) or self.request.headers.get("X-Webhook-Secret", "").strip()
        self.set_header("Content-Type", "application/json")
        if WEBHOOK_SECRET and secret != WEBHOOK_SECRET:
            self.set_status(403)
            self.write(json.dumps({"ok": False, "error": "Invalid secret"}))
            return

        raw_text = (
            self._param("text", json_data)
            or self._param("msg", json_data)
            or self._param("message", json_data)
            or (raw_body if raw_body and not raw_body.startswith("{") else "")
        )
        if not raw_text:
            self.set_status(400)
            self.write(json.dumps({"ok": False, "error": "Missing text"}))
            return

        if is_duplicate_whatsapp(raw_text):
            self.set_status(200)
            self.write(json.dumps({"ok": True, "status": "duplicate_skipped"}))
            return

        try:
            result = await publish_converted_deal(self.ptb_app.bot, raw_text)
            if result.get("ok"):
                print(f"[WHATSAPP] Auto-posted to {CHANNEL_ID}", flush=True)
                self.set_status(200)
                self.write(json.dumps({
                    "ok": True,
                    "status": "posted",
                    "asin": result.get("asin"),
                    "with_photo": result.get("posted_with_photo"),
                }))
            else:
                print(f"[WHATSAPP] Skipped: {result.get('reason')}", flush=True)
                self.set_status(200)
                self.write(json.dumps({"ok": True, "status": "skipped", "reason": result.get("reason")}))
        except Exception as e:
            traceback.print_exc()
            sys.stdout.flush()
            self.set_status(500)
            self.write(json.dumps({"ok": False, "error": str(e)}))

    async def get(self):
        await self._handle_whatsapp()

    async def post(self):
        await self._handle_whatsapp()


async def run_web_server(ptb_app, render_url: str, port: int):
    await ptb_app.initialize()
    await ptb_app.start()
    webhook_url = f"{render_url.rstrip('/')}/webhook"
    await ptb_app.bot.set_webhook(
        url=webhook_url,
        secret_token=WEBHOOK_SECRET,
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )
    web_app = tornado.web.Application([
        (r"/", HealthHandler),
        (r"/health", HealthHandler),
        (r"/webhook", TelegramWebhookHandler, {"ptb_app": ptb_app, "secret_token": WEBHOOK_SECRET}),
        (r"/whatsapp", WhatsAppWebhookHandler, {"ptb_app": ptb_app}),
    ])
    web_app.listen(port, address="0.0.0.0")
    ek_state = f"ON ({len(EARNKARO_API_TOKEN)} chars)" if EARNKARO_API_TOKEN else "MISSING"
    print(
        f"Server live on port {port} | Telegram: {webhook_url} | WhatsApp: {render_url.rstrip('/')}/whatsapp "
        f"| Channel: {CHANNEL_ID} | EarnKaro Token: {ek_state}",
        flush=True,
    )
    await asyncio.Event().wait()


def main():
    if not BOT_TOKEN or not AFFILIATE_TAG:
        print("ERROR: BOT_TOKEN or AFFILIATE_TAG is missing.", flush=True)
        sys.exit(1)
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("status", handle_status))
    app.add_handler(CallbackQueryHandler(handle_vote, pattern=r"^vote:"))
    app.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, handle_message))
    render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
    if not render_url and os.environ.get("RENDER_SERVICE_NAME", "").strip():
        render_url = f"https://{os.environ.get('RENDER_SERVICE_NAME', '').strip()}.onrender.com"
    if render_url:
        asyncio.run(run_web_server(app, render_url, int(os.environ.get("PORT", 10000))))
    else:
        app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        sys.exit(1)
