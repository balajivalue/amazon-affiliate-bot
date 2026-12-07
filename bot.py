import html
import os
import re
import sys
import traceback
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse, unquote
import httpx
from telegram import (
    Update,
    LinkPreviewOptions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)

URL_REGEX = re.compile(r"https?://\S+")
ASIN_REGEX = re.compile(
    r"/(?:dp|gp/product|gp/aw/d|gp/offer-listing|exec/obidos/ASIN|product|d)/([A-Z0-9]{10})(?:[/?#]|$)",
    re.IGNORECASE,
)
AMAZON_DOMAINS = ("amazon.", "amzn.to", "amzn.in", "a.co")

IMAGE_PATTERNS = (
    re.compile(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](https://[^"\']+)["\']', re.IGNORECASE),
    re.compile(r'<meta[^>]+content=["\'](https://[^"\']+)["\'][^>]+property=["\']og:image["\']', re.IGNORECASE),
    re.compile(r'"hiRes"\s*:\s*"(https://m\.media-amazon\.com/images/I/[^"]+\.(?:jpg|jpeg|png|webp))"', re.IGNORECASE),
    re.compile(r'data-old-hires="(https://m\.media-amazon\.com/images/I/[^"]+\.(?:jpg|jpeg|png|webp))"', re.IGNORECASE),
    re.compile(r'"large"\s*:\s*"(https://m\.media-amazon\.com/images/I/[^"]+\.(?:jpg|jpeg|png|webp))"', re.IGNORECASE),
    re.compile(r'id="landingImage"[^>]+src="(https://[^"]+\.(?:jpg|jpeg|png|webp))"', re.IGNORECASE),
)
BAD_IMAGE_TERMS = ("sprite", "logo", "icon", "pixel", "captcha", "amazon-avatars", ".gif")

COMPETITOR_TG_LINK_REGEX = re.compile(
    r"https?://(?:www\.)?(?:t\.me|telegram\.me)/\S+",
    re.IGNORECASE,
)
MENTION_REGEX = re.compile(r"(?<!\w)@([A-Za-z0-9_]{3,})")
ALLOWED_HANDLES = {"balajivaluezone", "shreebalaji1"}
EMPTY_PROMO_LINE_REGEX = re.compile(
    r"(?im)^[\s👉👇🔗📢✅🔥💥•\-|:;]*"
    r"(?:join(?:\s+us|\s+now|\s+here|\s+channel)?|follow(?:\s+us)?|subscribe|channel|telegram|via|credit|shared\s+by)"
    r"[\s:;\-👉👇🔗📢•|]*$"
)

BLOAT_PREFIXES = ("pf_rd_", "pd_rd_", "utm_", "hv", "gad_", "mk_")
BLOAT_KEYS = {
    "ref", "ref_", "qid", "sr", "crid", "sprefix", "dib", "dib_tag",
    "content-id", "_encoding", "encoding", "ie", "linkcode", "linkid",
    "camp", "creative", "creativeasin", "ascsubtag", "gclid", "fbclid",
    "social_share", "starsleft", "skiptwisterog", "dchild",
    "nsdoptoutparam", "sbo", "mcid", "hydadcr", "th", "psc",
    "smid", "ufe", "btn_type", "btn_ref",
}

SOCIAL_USER_AGENTS = (
    "WhatsApp/2.24.18.78 A",
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
AFFILIATE_TAG = os.environ.get("AFFILIATE_TAG", "").strip()
RAW_SECRET = os.environ.get("WEBHOOK_SECRET", "myaffiliatebot2026").strip()
WEBHOOK_SECRET = re.sub(r"[^A-Za-z0-9_-]", "", RAW_SECRET) or "myaffiliatebot2026"

RAW_ADMIN_IDS = os.environ.get("ADMIN_ID", "").strip()
ADMIN_IDS = {int(x.strip()) for x in RAW_ADMIN_IDS.split(",") if x.strip().isdigit()}

USER_VOTES = {}


def normalize_channel_id(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    raw = re.sub(r"^(https?://)?(www\.)?t\.me/", "", raw, flags=re.IGNORECASE).strip("/")
    if raw.startswith("@") or raw.lstrip("-").isdigit():
        return raw
    return f"@{raw}"


CHANNEL_ID = normalize_channel_id(os.environ.get("CHANNEL_ID", ""))


def build_reaction_keyboard(c0: int = 0, c1: int = 0, c2: int = 0) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                f"🔥 Loot ({c0})",
                callback_data=f"vote:0:{c0}:{c1}:{c2}",
            ),
            InlineKeyboardButton(
                f"👎 Costly ({c1})",
                callback_data=f"vote:1:{c0}:{c1}:{c2}",
            ),
            InlineKeyboardButton(
                f"❌ Over ({c2})",
                callback_data=f"vote:2:{c0}:{c1}:{c2}",
            ),
        ]
    ])


def clean_competitor_tags(text: str) -> str:
    def replace_tg_link(match):
        url = match.group(0)
        if "balajivaluezone" in url.lower():
            return url
        return ""

    def replace_mention(match):
        handle = match.group(1)
        if handle.lower() in ALLOWED_HANDLES:
            return f"@{handle}"
        return ""

    cleaned = COMPETITOR_TG_LINK_REGEX.sub(replace_tg_link, text)
    cleaned = MENTION_REGEX.sub(replace_mention, cleaned)
    cleaned = EMPTY_PROMO_LINE_REGEX.sub("", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def extract_asin(parsed):
    match = ASIN_REGEX.search(parsed.path)
    if match:
        return match.group(1).upper()

    query = parse_qs(parsed.query)
    for key in ("url", "redirectUrl", "u"):
        if key in query and query[key]:
            nested = unquote(query[key][0])
            match = ASIN_REGEX.search(nested)
            if match:
                return match.group(1).upper()

    if "asin" in query and query["asin"]:
        candidate = query["asin"][0].strip().upper()
        if re.fullmatch(r"[A-Z0-9]{10}", candidate):
            return candidate

    return None


async def expand_short_url(url: str) -> str:
    current = url
    headers = {"User-Agent": SOCIAL_USER_AGENTS[0]}
    try:
        async with httpx.AsyncClient(
            follow_redirects=False, timeout=10.0, headers=headers
        ) as client:
            for _ in range(5):
                response = await client.get(current)
                location = response.headers.get("location")
                if response.is_redirect and location:
                    current = str(response.url.join(location))
                    parsed = urlparse(current)
                    if "amazon." in parsed.netloc.lower() and extract_asin(parsed):
                        return current
                else:
                    break
    except Exception:
        pass
    return current


async def fetch_amazon_product_image_bytes(asin: str):
    product_url = f"https://www.amazon.in/dp/{asin}"
    image_url = None

    for ua in SOCIAL_USER_AGENTS:
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=8.0,
                headers={"User-Agent": ua, "Accept-Language": "en-IN,en;q=0.9"},
            ) as client:
                response = await client.get(product_url)
                if response.status_code != 200:
                    continue
                page_html = response.text
                if "Type the characters you see in this image" in page_html:
                    continue

                for pattern in IMAGE_PATTERNS:
                    match = pattern.search(page_html)
                    if match:
                        candidate = html.unescape(match.group(1)).replace("\\/", "/").strip()
                        lower_cand = candidate.lower()
                        if candidate.startswith("https://") and not any(
                            bad in lower_cand for bad in BAD_IMAGE_TERMS
                        ):
                            image_url = candidate
                            break
                if image_url:
                    break
        except Exception:
            continue

    if not image_url:
        return None, "Amazon blocked preview fetch"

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

    return None, "Could not download image file"


async def convert_amazon_url(url: str):
    parsed = urlparse(url)
    host = parsed.netloc.lower()

    if not any(domain in host for domain in AMAZON_DOMAINS):
        return url, None

    if any(short in host for short in ("amzn.to", "amzn.in", "a.co")):
        url = await expand_short_url(url)
        parsed = urlparse(url)
        host = parsed.netloc.lower()

    if "amazon." not in host:
        return url, None

    clean_host = f"www.{host}" if host.startswith("amazon.") else host

    asin = extract_asin(parsed)
    if asin:
        return f"https://{clean_host}/dp/{asin}?tag={AFFILIATE_TAG}", asin

    clean_path = re.sub(r"/ref=[^/?#]*", "", parsed.path)
    raw_query = parse_qs(parsed.query, keep_blank_values=True)
    clean_query = {}
    for k, v in raw_query.items():
        kl = k.lower()
        if kl in BLOAT_KEYS or kl.startswith(BLOAT_PREFIXES):
            continue
        clean_query[k] = v

    clean_query["tag"] = [AFFILIATE_TAG]
    new_query = urlencode(clean_query, doseq=True)
    return urlunparse(("https", clean_host, clean_path, "", new_query, "")), None


async def format_message_html(text: str):
    parts = []
    last_idx = 0
    changed = False
    first_asin = None

    for match in URL_REGEX.finditer(text):
        parts.append(html.escape(text[last_idx:match.start()]))
        raw_url = match.group(0)
        clean_url = raw_url.rstrip(".,)!?")
        suffix = raw_url[len(clean_url):]

        converted, asin = await convert_amazon_url(clean_url)
        if asin and not first_asin:
            first_asin = asin

        if converted != clean_url:
            changed = True
            safe_href = html.escape(converted, quote=True)
            if len(converted) > 65:
                parts.append(f'<a href="{safe_href}">👉 Grab Deal on Amazon</a>')
            else:
                parts.append(f'<a href="{safe_href}">{html.escape(converted)}</a>')
        else:
            parts.append(html.escape(clean_url))

        parts.append(html.escape(suffix))
        last_idx = match.end()

    parts.append(html.escape(text[last_idx:]))
    return "".join(parts), changed, first_asin


async def handle_vote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return

    parts = query.data.split(":")
    if len(parts) != 5 or parts[0] != "vote":
        return

    try:
        choice = int(parts[1])
        counts = [int(parts[2]), int(parts[3]), int(parts[4])]
    except ValueError:
        return

    if choice not in (0, 1, 2):
        return

    msg = query.message
    user = query.from_user
    if msg and user:
        if len(USER_VOTES) > 10000:
            USER_VOTES.clear()

        vote_key = (msg.chat_id, msg.message_id, user.id)
        prev_choice = USER_VOTES.get(vote_key)

        if prev_choice == choice:
            await query.answer("You already voted for this!", show_alert=False)
            return

        if prev_choice is not None:
            counts[prev_choice] = max(0, counts[prev_choice] - 1)

        counts[choice] += 1
        USER_VOTES[vote_key] = choice
    else:
        counts[choice] += 1

    try:
        await query.edit_message_reply_markup(
            reply_markup=build_reaction_keyboard(*counts)
        )
    except Exception:
        pass

    await query.answer("Thanks for your feedback!", show_alert=False)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or message.chat.type != "private":
        return

    if ADMIN_IDS:
        sender_id = message.from_user.id if message.from_user else None
        if sender_id not in ADMIN_IDS:
            return

    text = message.text or message.caption
    if not text:
        return

    skip_auto_photo = bool(re.search(r"(?i)#nophoto\b", text))
    text_no_flags = re.sub(r"(?i)\s*#nophoto\b", "", text)

    cleaned_text = clean_competitor_tags(text_no_flags)
    if not URL_REGEX.
