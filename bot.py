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
from telegram.ext import ApplicationBuilder, MessageHandler, CallbackQueryHandler, filters, ContextTypes

URL_REGEX = re.compile(r"https?://\S+")
ASIN_REGEX = re.compile(
    r"/(?:dp|gp/product|gp/aw/d|gp/offer-listing|exec/obidos/ASIN|product|d)/([A-Z0-9]{10})(?:[/?#]|$)",
    re.IGNORECASE,
)
SHORT_AMAZON_DOMAINS = ("amzn.to", "amzn.in", "amzn.eu", "amzn.asia", "amazn.lt", "amazn.in", "amazn.to", "a.co")
AMAZON_DOMAINS = ("amazon.",) + SHORT_AMAZON_DOMAINS

FLIPKART_DOMAINS = ("flipkart.com", "fkrt.it", "fkrt.cc", "fkrt.co", "fkrt.site", "shopsy.in")
MYNTRA_DOMAINS = ("myntra.com", "myntr.it", "myntr.in")
GENERIC_SHORTENERS = ("bitli.in", "bit.ly", "cutt.ly", "tinyurl.com", "extp.in", "clnk.in", "earnkaro.com", "ekaro.in", "wishlink.com", "hypd.store")

META_REFRESH_REGEX = re.compile(r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\'][^"\']*url=([^"\'>\s]+)', re.IGNORECASE)
JS_REDIRECT_REGEX = re.compile(r'(?:window\.location(?:\.href|\.replace)?|location\.href)\s*(?:=|\()\s*["\'](https?://[^"\']+)["\']', re.IGNORECASE)

IMAGE_PATTERNS = (
    re.compile(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](https://[^"\']+)["\']', re.IGNORECASE),
    re.compile(r'<meta[^>]+content=["\'](https://[^"\']+)["\'][^>]+property=["\']og:image["\']', re.IGNORECASE),
    re.compile(r'"hiRes"\s*:\s*"(https://m\.media-amazon\.com/images/I/[^"]+\.(?:jpg|jpeg|png|webp))"', re.IGNORECASE),
    re.compile(r'data-old-hires="(https://m\.media-amazon\.com/images/I/[^"]+\.(?:jpg|jpeg|png|webp))"', re.IGNORECASE),
    re.compile(r'"large"\s*:\s*"(https://m\.media-amazon\.com/images/I/[^"]+\.(?:jpg|jpeg|png|webp))"', re.IGNORECASE),
)
BAD_IMAGE_TERMS = ("sprite", "logo", "icon", "pixel", "captcha", "amazon-avatars", ".gif")

COMPETITOR_TG_LINK_REGEX = re.compile(r"https?://(?:www\.)?(?:t\.me|telegram\.me)/\S+", re.IGNORECASE)
MENTION_REGEX = re.compile(r"(?<!\w)@([A-Za-z0-9_]{3,})")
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
EK_STRIP_KEYS = {"affid", "affextparam1", "affextparam2", "affcmpid", "gclid", "fbclid", "cmpid", "otracker", "otracker1", "cid", "ssid", "q", "marketplace", "sattr", "st"}

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
}
SOCIAL_USER_AGENTS = (
    "WhatsApp/2.24.18.78 A",
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
)
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
AFFILIATE_TAG = os.environ.get("AFFILIATE_TAG", "").strip()
EARNKARO_API_TOKEN = os.environ.get("EARNKARO_API_TOKEN", "").strip()
EARNKARO_CONVERTER_URL = "https://ekaro-api.affiliaters.in/api/converter/public"

RAW_SECRET = os.environ.get("WEBHOOK_SECRET", "myaffiliatebot2026").strip()
WEBHOOK_SECRET = re.sub(r"[^A-Za-z0-9_-]", "", RAW_SECRET) or "myaffiliatebot2026"
RAW_ADMIN_IDS = os.environ.get("ADMIN_ID", "").strip()
ADMIN_IDS = {int(x.strip()) for x in RAW_ADMIN_IDS.split(",") if x.strip().isdigit()}

USER_VOTES = {}
RECENT_WA_POSTS = {}
DEDUP_TTL_SECONDS = 900


def normalize_channel_id(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    raw = re.sub(r"^(https?://)?(www\.)?t\.me/", "", raw, flags=re.IGNORECASE).strip("/")
    return raw if (raw.startswith("@") or raw.lstrip("-").isdigit()) else f"@{raw}"


CHANNEL_ID = normalize_channel_id(os.environ.get("CHANNEL_ID", ""))


def build_reaction_keyboard(c0: int = 0, c1: int = 0, c2: int = 0) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(f"🔥 Loot ({c0})", callback_data=f"vote:0:{c0}:{c1}:{c2}"),
        InlineKeyboardButton(f"👎 Costly ({c1})", callback_data=f"vote:1:{c0}:{c1}:{c2}"),
        InlineKeyboardButton(f"❌ Over ({c2})", callback_data=f"vote:2:{c0}:{c1}:{c2}"),
    ]])


def clean_competitor_tags(text: str) -> str:
    def replace_tg_link(match):
        url = match.group(0)
        return url if "balajivaluezone" in url.lower() else ""

    def replace_mention(match):
        handle = match.group(1)
        return f"@{handle}" if handle.lower() in ALLOWED_HANDLES else ""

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
            match = ASIN_REGEX.search(unquote(query[key][0]))
            if match:
                return match.group(1).upper()
    if "asin" in query and query["asin"]:
        candidate = query["asin"][0].strip().upper()
        if re.fullmatch(r"[A-Z0-9]{10}", candidate):
            return candidate
    return None


def detect_store(host: str):
    host = host.lower()
    if any(d in host for d in AMAZON_DOMAINS):
        return "Amazon"
    if any(d in host for d in FLIPKART_DOMAINS):
        return "Flipkart"
    if any(d in host for d in MYNTRA_DOMAINS):
        return "Myntra"
    return None


async def expand_short_url(url: str) -> str:
    current = url
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=10.0, headers=BROWSER_HEADERS) as client:
            for _ in range(7):
                response = await client.get(current)
                location = response.headers.get("location")
                if response.is_redirect and location:
                    current = str(response.url.join(location))
                    parsed = urlparse(current)
                    host = parsed.netloc.lower()
                    if "amazon." in host and extract_asin(parsed):
                        return current
                    if any(d in host for d in ("flipkart.com", "myntra.com", "shopsy.in")):
                        return current
                    continue

                if response.status_code == 200:
                    body = response.text[:15000]
                    meta_match = META_REFRESH_REGEX.search(body)
                    js_match = JS_REDIRECT_REGEX.search(body)
                    next_url = (
                        html.unescape(meta_match.group(1))
                        if meta_match
                        else (html.unescape(js_match.group(1)) if js_match else None)
                    )
                    if next_url:
                        current = str(response.url.join(next_url))
                        continue
                break
    except Exception:
        pass
    return current


def clean_ek_target_url(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host.startswith("dl.flipkart.com"):
        host = "www.flipkart.com"
    elif host in ("flipkart.com", "myntra.com"):
        host = f"www.{host}"

    raw_query = parse_qs(parsed.query, keep_blank_values=True)
    clean_query = {}
    for k, v in raw_query.items():
        kl = k.lower()
        if kl in EK_STRIP_KEYS or kl.startswith(BLOAT_PREFIXES):
            continue
        clean_query[k] = v

    new_query = urlencode(clean_query, doseq=True)
    return urlunparse(("https", host, parsed.path, "", new_query, ""))


async def convert_via_earnkaro(clean_target_url: str):
    if not EARNKARO_API_TOKEN:
        return None
    headers = {
        "Authorization": f"Bearer {EARNKARO_API_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {"deal": clean_target_url, "convert_option": "convert_only"}
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(EARNKARO_CONVERTER_URL, json=payload, headers=headers)
            if resp.status_code != 200:
                print(f"[EARNKARO] HTTP {resp.status_code}: {resp.text[:200]}", flush=True)
                return None
            data = resp.json()
            raw_out = data.get("data") or data.get("converted_url") or data.get("url") or ""
            if isinstance(raw_out, dict):
                raw_out = raw_out.get("url") or raw_out.get("link") or json.dumps(raw_out)
            match = URL_REGEX.search(str(raw_out))
            if match:
                return match.group(0).rstrip(".,)!?")
    except Exception as e:
        print(f"[EARNKARO] Error: {e}", flush=True)
    return None


async def convert_any_store_url(url: str):
    parsed = urlparse(url)
    host = parsed.netloc.lower()

    if any(d in host for d in SHORT_AMAZON_DOMAINS + GENERIC_SHORTENERS) or host in ("fkrt.it", "fkrt.cc", "fkrt.co", "fkrt.site", "myntr.it", "myntr.in"):
        url = await expand_short_url(url)
        parsed = urlparse(url)
        host = parsed.netloc.lower()

    store = detect_store(host)
    if store == "Amazon" and "amazon." in host:
        clean_host = f"www.{host}" if host.startswith("amazon.") else host
        asin = extract_asin(parsed)
        if asin:
            return f"https://{clean_host}/dp/{asin}?tag={AFFILIATE_TAG}", "Amazon", asin, f"https://{clean_host}/dp/{asin}"
        clean_path = re.sub(r"/ref=[^/?#]*", "", parsed.path)
        raw_query = parse_qs(parsed.query, keep_blank_values=True)
        clean_query = {k: v for k, v in raw_query.items() if k.lower() not in AMAZON_BLOAT_KEYS and not k.lower().startswith(BLOAT_PREFIXES)}
        clean_query["tag"] = [AFFILIATE_TAG]
        final_amz = urlunparse(("https", clean_host, clean_path, "", urlencode(clean_query, doseq=True), ""))
        return final_amz, "Amazon", None, final_amz

    if store in ("Flipkart", "Myntra"):
        clean_target = clean_ek_target_url(url)
        ek_link = await convert_via_earnkaro(clean_target)
        if ek_link:
            return ek_link, store, None, clean_target

    return url, None, None, None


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
                if response.status_code != 200:
                    continue
                page_html = response.text
                if "Type the characters you see in this image" in page_html:
                    continue
                for pattern in IMAGE_PATTERNS:
                    match = pattern.search(page_html)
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
        async with httpx.AsyncClient(follow_redirects=True, timeout=8.0, headers={"User-Agent": SOCIAL_USER_AGENTS[0]}) as client:
            img_resp = await client.get(image_url)
            if img_resp.status_code == 200 and len(img_resp.content) > 3000:
                return img_resp.content, "ok"
    except Exception:
        pass
    return None, "Could not download image"


async def format_message_html(text: str):
    parts = []
    last_idx = 0
    changed = False
    first_asin = None
    first_product_url = None

    for match in URL_REGEX.finditer(text):
        parts.append(html.escape(text[last_idx:match.start()]))
        raw_url = match.group(0)
        clean_url = raw_url.rstrip(".,)!?")
        suffix = raw_url[len(clean_url):]

        converted, store, asin, clean_target = await convert_any_store_url(clean_url)
        if asin and not first_asin:
            first_asin = asin
        if clean_target and not first_product_url:
            first_product_url = clean_target

        if store and converted != clean_url:
            changed = True
            safe_href = html.escape(converted, quote=True)
            if len(converted) > 65:
                parts.append(f'<a href="{safe_href}">👉 Grab Deal on {store}</a>')
            else:
                parts.append(f'<a href="{safe_href}">{html.escape(converted)}</a>')
        else:
            parts.append(html.escape(clean_url))

        parts.append(html.escape(suffix))
        last_idx = match.end()

    parts.append(html.escape(text[last_idx:]))
    return "".join(parts), changed, first_asin, first_product_url


async def publish_converted_deal(bot, raw_text: str, photo_file_id: str = None, video_file_id: str = None):
    skip_auto_photo = bool(re.search(r"(?i)#nophoto\b", raw_text))
    text_no_flags = re.sub(r"(?i)\s*#nophoto\b", "", raw_text)

    cleaned_text = clean_competitor_tags(text_no_flags)
    if not URL_REGEX.search(cleaned_text):
        return {"ok": False, "reason": "no_url"}

    final_html, changed, first_asin, first_product_url = await format_message_html(cleaned_text)
    if not changed:
        return {"ok": False, "reason": "no_supported_store_link"}

    if not CHANNEL_ID:
        return {"ok": False, "reason": "channel_id_missing", "html": final_html}

    keyboard = build_reaction_keyboard(0, 0, 0)
    posted_with_photo = False
    fallback_note = ""

    if photo_file_id:
        await bot.send_photo(chat_id=CHANNEL_ID, photo=photo_file_id, caption=final_html, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        posted_with_photo = True
    elif video_file_id:
        await bot.send_video(chat_id=CHANNEL_ID, video=video_file_id, caption=final_html, parse_mode=ParseMode.HTML, reply_markup=keyboard)
    else:
        if skip_auto_photo:
            fallback_note = " (text only: #nophoto)"
        elif not first_asin and not first_product_url:
            fallback_note = " (text only: no single product page)"
        elif len(final_html) > 1000:
            fallback_note = " (text only: caption over 1000 chars)"
        else:
            image_bytes, status = await fetch_product_image_bytes(asin=first_asin, product_url=first_product_url)
            if image_bytes:
                try:
                    await bot.send_photo(chat_id=CHANNEL_ID, photo=image_bytes, caption=final_html, parse_mode=ParseMode.HTML, reply_markup=keyboard)
                    posted_with_photo = True
                except Exception as photo_err:
                    fallback_note = f" (text only: {photo_err})"
            else:
                fallback_note = f" (text only: {status})"

        if not posted_with_photo:
            await bot.send_message(chat_id=CHANNEL_ID, text=final_html, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW, reply_markup=keyboard)

    return {"ok": True, "posted_with_photo": posted_with_photo, "fallback_note": fallback_note, "html": final_html, "asin": first_asin}


def is_duplicate_whatsapp(text: str) -> bool:
    now = time.time()
    for k in [k for k, ts in RECENT_WA_POSTS.items() if now - ts > DEDUP_TTL_SECONDS]:
        RECENT_WA_POSTS.pop(k, None)
    digest = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    if digest in RECENT_WA_POSTS:
        return True
    RECENT_WA_POSTS[digest] = now
    return False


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
    text = message.text or message.caption
    if not text or not URL_REGEX.search(clean_competitor_tags(re.sub(r"(?i)\s*#nophoto\b", "", text))):
        return

    try:
        result = await publish_converted_deal(
            context.bot,
            text,
            photo_file_id=message.photo[-1].file_id if message.photo else None,
            video_file_id=message.video.file_id if message.video else None,
        )
    except Exception as e:
        await message.reply_text(f"⚠️ Link converted, but could not post to {CHANNEL_ID}.\nReason: {e}")
        return

    if not result.get("ok"):
        if result.get("reason") == "no_supported_store_link":
            await message.reply_text("ℹ️ Could not convert that link (check EARNKARO_API_TOKEN for Flipkart/Myntra or verify the URL is supported).")
        elif result.get("reason") == "channel_id_missing":
            await message.reply_text(result["html"], parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW, reply_markup=build_reaction_keyboard(0, 0, 0))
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
        if self.secret_token and self.request.headers.get("X-Telegram-Bot-Api-Secret-Token", "") != self.secret_token:
            self.set_status(403)
            self.write("Forbidden")
            return
        try:
            update = Update.de_json(json.loads(self.request.body.decode("utf-8")), self.ptb_app.bot)
            await self.ptb_app.process_update(update)
            self.set_status(200)
            self.write("OK")
        except Exception:
            traceback.print_exc()
            sys.stdout.flush()
            self.set_status(500)
            self.write("Error")


class WhatsAppWebhookHandler(tornado.web.RequestHandler):
    def initialize(self, ptb_app):
        self.ptb_app = ptb_app

    def _get_json_body(self) -> dict:
        if not self.request.body:
            return {}
        try:
            parsed = json.loads(self.request.body.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def _param(self, name: str, json_data: dict) -> str:
        val = self.get_argument(name, default=None)
        if val is not None:
            return str(val).strip()
        if name in json_data and json_data[name] is not None:
            return str(json_data[name]).strip()
        return ""

    async def _handle_whatsapp(self):
        json_data = self._get_json_body()
        secret = self._param("secret", json_data) or self.request.headers.get("X-Webhook-Secret", "").strip()
        if WEBHOOK_SECRET and secret != WEBHOOK_SECRET:
            self.set_status(403)
            self.set_header("Content-Type", "application/json")
            self.write(json.dumps({"ok": False, "error": "Invalid secret"}))
            return

        raw_text = self._param("text", json_data)
        self.set_header("Content-Type", "application/json")
        if not raw_text:
            self.set_status(400)
            self.write(json.dumps({"ok": False, "error": "Missing text"}))
            return

        if is_duplicate_whatsapp(raw_text):
            print("[WHATSAPP] Skipped duplicate notification.", flush=True)
            self.set_status(200)
            self.write(json.dumps({"ok": True, "status": "duplicate_skipped"}))
            return

        try:
            result = await publish_converted_deal(self.ptb_app.bot, raw_text)
            if result.get("ok"):
                print(f"[WHATSAPP] Auto-posted to {CHANNEL_ID}", flush=True)
                self.set_status(200)
                self.write(json.dumps({"ok": True, "status": "posted", "asin": result.get("asin"), "with_photo": result.get("posted_with_photo")}))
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
    await ptb_app.bot.set_webhook(url=webhook_url, secret_token=WEBHOOK_SECRET, allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

    web_app = tornado.web.Application([
        (r"/", HealthHandler),
        (r"/health", HealthHandler),
        (r"/webhook", TelegramWebhookHandler, {"ptb_app": ptb_app, "secret_token": WEBHOOK_SECRET}),
        (r"/whatsapp", WhatsAppWebhookHandler, {"ptb_app": ptb_app}),
    ])
    web_app.listen(port, address="0.0.0.0")
    print(f"Server live on port {port} | Telegram: {webhook_url} | WhatsApp: {render_url.rstrip('/')}/whatsapp", flush=True)
    await asyncio.Event().wait()


def main():
    print("Starting bot script...", flush=True)
    if not BOT_TOKEN or not AFFILIATE_TAG:
        print("ERROR: BOT_TOKEN or AFFILIATE_TAG is missing.", flush=True)
        sys.exit(1)

    app = ApplicationBuilder().token(BOT_TOKEN).build()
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
