import calendar
import difflib
import hashlib
import html
import json
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urljoin

import feedparser
import requests
import trafilatura
from google import genai
from google.genai import types
from pydantic import BaseModel

# --- سهمیه‌بندی روزانه (مجموع ۱۰ پست = ۷۰٪ داخلی + ۳۰٪ خارجی) ---
# اگر روزی ۲۰ پست می‌خواهید، تمام اعداد زیر را دو برابر کنید
DAILY_QUOTAS = {
    "script_iran": 5,         # ۵۰٪ فیلم‌نامه و فیلم کوتاه ایران
    "industry_iran": 2,       # ۲۰٪ اخبار مرجع و صنعت سینمای ایران
    "script_gulf_africa": 1,  # ۱۰٪ فیلم‌نامه حوزه خلیج فارس و آفریقا
    "script_world": 1,        # ۱۰٪ فیلم‌نامه سایر کشورها
    "industry_world": 1,      # ۱۰٪ صنعت فیلم‌سازی و بازیگران خارج از کشور
}

# حداکثر سن مجاز خبر برای هر دسته (به ساعت)
MAX_AGE_HOURS = {
    "script_iran": 168,        # حداکثر ۷ روز (نشریات تخصصی فیلم‌نامه و فیلم کوتاه)
    "industry_iran": 48,       # حداکثر ۲ روز (اخبار روز سینمای ایران)
    "script_gulf_africa": 168, # حداکثر ۷ روز
    "script_world": 168,       # حداکثر ۷ روز
    "industry_world": 48,      # حداکثر ۲ روز
}

# بازه ساعات مجاز انتشار به وقت تهران (۸ صبح تا ۱۱ شب)
ACTIVE_START_HOUR = 8
ACTIVE_END_HOUR = 23

CATEGORY_META = {
    "script_iran": {
        "badge": "✍️ فیلم‌نامه و فیلم کوتاه | ایران",
        "rule": (
            "فقط اخبار، مقالات آموزشی، نقد و تحلیل فیلم‌نامه، اخبار فیلم کوتاه داستانی/مستند/تجربی، "
            "فراخوان‌ها و رویدادهای فیلم‌نامه‌نویسی و اقتباس در ایران پذیرفته است. "
            "تبلیغات، رپورتاژ و اخبار نامرتبط را رد کن."
        ),
    },
    "industry_iran": {
        "badge": "🎥 سینمای ایران | صنعت و اخبار",
        "rule": (
            "اخبار مرجع سینمای ایران شامل تولیدات جدید، بازیگران، کارگردانان، اکران، "
            "مستند، پویانمایی، سریال‌های نمایش خانگی و تلویزیون و جشنواره‌ها پذیرفته است. "
            "رپورتاژ آگهی و حواشی زرد را رد کن."
        ),
    },
    "script_gulf_africa": {
        "badge": "🌍 فیلم‌نامه | خلیج فارس و آفریقا",
        "rule": (
            "فقط مطالب مرتبط با فیلم‌نامه، فیلم‌نامه‌نویسان، توسعه داستان، کارگاه‌های نگارش "
            "و اقتباس در کشورهای حوزه خلیج فارس (عربستان، امارات، قطر، کویت، عمان، بحرین)، "
            "جهان عرب و قاره آفریقا (مصر، مراکش، نالیوود/نیجریه، آفریقای جنوبی و...) پذیرفته است."
        ),
    },
    "script_world": {
        "badge": "🎬 فیلم‌نامه | جهان",
        "rule": (
            "فقط آموزش، تحلیل ساختار فیلم‌نامه، مصاحبه با فیلم‌نامه‌نویسان و اخبار نگارش "
            "در سایر کشورهای جهان (آمریکا، اروپا، آسیای شرقی) پذیرفته است. "
            "مطالب مربوط به تجهیزات سخت‌افزاری مثل دوربین، لنز و نورپردازی را رد کن."
        ),
    },
    "industry_world": {
        "badge": "🌐 صنعت فیلم‌سازی | جهان",
        "rule": (
            "اخبار صنعت فیلم‌سازی خارج از کشور شامل اخبار بازیگران، کارگردانان، پروژه‌های جدید، "
            "استودیوها، پلتفرم‌های استریمینگ، جشنواره‌های بین‌المللی و گیشه جهانی پذیرفته است. "
            "حواشی زرد زندگی شخصی و ورزش/موسیقی نامرتبط را رد کن."
        ),
    },
}


def google_news_rss(query: str, hl: str, gl: str, ceid: str, when: str = "2d") -> str:
    full_query = f"{query} when:{when}"
    return f"https://news.google.com/rss/search?q={quote(full_query)}&hl={hl}&gl={gl}&ceid={ceid}"


RSS_FEEDS = [
    # ==========================================================
    # ۷۰ درصد اخبار داخلی: بخش ۱ (رسانه‌های تخصصی فیلم‌نامه و فیلم کوتاه)
    # ==========================================================
    {
        "name": "ماهنامه فیلم‌نگار",
        "url": "https://filmnegar.ir/feed/",
        "fallback_domain": "filmnegar.ir",
        "fallback_when": "7d",
        "category": "script_iran",
    },
    {
        "name": "فیدان",
        "url": "https://fidanfilm.ir/feed/",
        "fallback_domain": "fidanfilm.ir",
        "fallback_when": "7d",
        "category": "script_iran",
    },
    {
        "name": "درگاه فیلم ایران",
        "url": "https://iranfilmport.com/feed/",
        "fallback_domain": "iranfilmport.com",
        "fallback_when": "7d",
        "category": "script_iran",
    },
    {
        "name": "شبکه فیلمنامه‌نویسان",
        "url": "https://filmnamenevisan.ir/feed/",
        "fallback_domain": "filmnamenevisan.ir",
        "fallback_when": "7d",
        "category": "script_iran",
    },

    # ==========================================================
    # ۷۰ درصد اخبار داخلی: بخش ۲ (پایگاه‌های خبری مرجع سینمای ایران)
    # ==========================================================
    {
        "name": "فیلم‌نیوز",
        "url": "https://filmnews.ir/feed/",
        "fallback_domain": "filmnews.ir",
        "fallback_when": "2d",
        "category": "industry_iran",
    },
    {
        "name": "فوژان نیوز",
        "url": "https://fozhannews.ir/feed/",
        "fallback_domain": "fozhannews.ir",
        "fallback_when": "2d",
        "category": "industry_iran",
    },
    {
        "name": "ژورنال سینما (سینماروزان)",
        "url": "https://cinemajournal.ir/feed/",
        "fallback_domain": "cinemajournal.ir",
        "fallback_when": "2d",
        "category": "industry_iran",
    },

    # ==========================================================
    # ۳۰ درصد اخبار بین‌المللی (خلیج فارس/آفریقا + فیلم‌نامه و صنعت جهان)
    # ==========================================================
    {"name": "BroadcastPro ME", "url": "https://www.broadcastprome.com/feed/", "category": "script_gulf_africa"},
    {"name": "Screen Africa", "url": "https://www.screenafrica.com/feed/", "category": "script_gulf_africa"},
    {
        "name": "رسانه‌های عربی (خلیج فارس و آفریقا)",
        "url": google_news_rss(
            '(سيناريو OR "كاتب سيناريو" OR "كتابة السيناريو") (السعودية OR الإمارات OR الخليج OR قطر OR مصر OR المغرب OR أفريقيا)',
            "ar", "AE", "AE:ar", when="7d",
        ),
        "category": "script_gulf_africa",
    },
    {
        "name": "رسانه‌های بین‌المللی (خلیج فارس و آفریقا)",
        "url": google_news_rss(
            '(screenwriting OR screenwriter OR script OR "writers room") (Saudi OR UAE OR Gulf OR MENA OR Africa OR Nollywood OR "Red Sea Film")',
            "en", "US", "US:en", when="7d",
        ),
        "category": "script_gulf_africa",
    },
    {"name": "Go Into The Story", "url": "https://gointothestory.blcklst.com/feed", "category": "script_world"},
    {"name": "No Film School", "url": "https://nofilmschool.com/rss.xml", "category": "script_world"},
    {"name": "John August", "url": "https://johnaugust.com/feed", "category": "script_world"},
    {"name": "Save the Cat", "url": "https://savethecat.com/feed", "category": "script_world"},
    {"name": "Deadline", "url": "https://deadline.com/feed/", "category": "industry_world"},
    {"name": "Variety Film", "url": "https://variety.com/v/film/feed", "category": "industry_world"},
    {"name": "Variety TV", "url": "https://variety.com/v/tv/feed", "category": "industry_world"},
    {"name": "Hollywood Reporter", "url": "https://www.hollywoodreporter.com/feed/", "category": "industry_world"},
    {"name": "IndieWire", "url": "https://www.indiewire.com/feed/", "category": "industry_world"},
]

HISTORY_FILE = Path("history.json")
MAX_POSTS_PER_RUN = 1        # ۱ پست در هر اجرای ساعتی برای پخش یکنواخت در طول روز
SIMILARITY_THRESHOLD = 0.65
SLEEP_BETWEEN_CALLS = 6
MODEL_NAME = "gemini-3.5-flash-lite"
TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
}


# --- ساختار خروجی هوش مصنوعی ---
class NewsOutput(BaseModel):
    is_relevant: bool
    headline: str
    lead: str
    body: str
    tags: list[str]


# --- مدیریت زمان، حافظه و ضدتکرار ---
def get_tehran_now() -> datetime:
    return datetime.now(TEHRAN_TZ)


def load_history() -> dict:
    today = get_tehran_now().strftime("%Y-%m-%d")
    default_daily = {"date": today, "counts": {k: 0 for k in DAILY_QUOTAS}}

    if not HISTORY_FILE.exists():
        return {
            "published_hashes": [],
            "rejected_hashes": [],
            "recent_titles": [],
            "daily_counts": default_daily,
        }

    with HISTORY_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)

    data.setdefault("published_hashes", [])
    data.setdefault("rejected_hashes", [])
    data.setdefault("recent_titles", [])

    daily = data.get("daily_counts") or {}
    if daily.get("date") != today:
        data["daily_counts"] = default_daily
    else:
        counts = daily.setdefault("counts", {})
        for cat in DAILY_QUOTAS:
            counts.setdefault(cat, 0)

    return data


def save_history(history: dict) -> None:
    history["published_hashes"] = history["published_hashes"][-1000:]
    history["rejected_hashes"] = history["rejected_hashes"][-1500:]
    history["recent_titles"] = history["recent_titles"][-200:]
    with HISTORY_FILE.open("w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def get_hash(value: str) -> str:
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()


def is_duplicate(url: str, title: str, category: str, history: dict) -> bool:
    if get_hash(url) in history["published_hashes"]:
        return True
    if get_hash(f"{category}:{url}") in history["rejected_hashes"]:
        return True

    clean_title = title.strip()
    for prev_title in history["recent_titles"]:
        if difflib.SequenceMatcher(None, clean_title, prev_title).ratio() >= SIMILARITY_THRESHOLD:
            return True
    return False


# --- بررسی تاریخ و تازگی خبر ---
def get_entry_datetime(entry) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)
    except Exception:
        return None


def is_fresh_entry(entry, category: str) -> bool:
    entry_dt = get_entry_datetime(entry)
    if not entry_dt:
        return True
    age_hours = (datetime.now(timezone.utc) - entry_dt).total_seconds() / 3600
    return age_hours <= MAX_AGE_HOURS[category]


# --- خواندن فید با پشتیبان خودکار گوگل‌نیوز برای سایت‌های داخلی ---
def fetch_feed_entries(feed_info: dict) -> list:
    source_name = feed_info["name"]
    try:
        resp = requests.get(feed_info["url"], headers=HEADERS, timeout=20)
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
        if feed.entries:
            return feed.entries
    except Exception as exc:
        print(f"فید مستقیم {source_name} در دسترس نبود ({exc})")

    fallback_domain = feed_info.get("fallback_domain")
    if fallback_domain:
        when = feed_info.get("fallback_when", "7d")
        fallback_url = google_news_rss(f"site:{fallback_domain}", "fa", "IR", "IR:fa", when=when)
        print(f"تلاش از مسیر جایگزین گوگل‌نیوز برای {source_name} ({fallback_domain})...")
        try:
            resp = requests.get(fallback_url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
            return feed.entries
        except Exception as exc:
            print(f"مسیر جایگزین برای {source_name} نیز ناموفق بود: {exc}")

    return []


# --- استخراج متن کامل و تصویر شاخص ---
def clean_html_text(raw: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(no_tags)).strip()


def fetch_article_data(url: str, fallback_summary: str) -> tuple[str, str]:
    clean_fallback = clean_html_text(fallback_summary)
    if "news.google.com" in url:
        return clean_fallback, ""

    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.ok and resp.text:
            text = trafilatura.extract(resp.text, include_comments=False, include_tables=False)
            if text and len(text) > 150:
                return text[:3500], resp.text
            return clean_fallback, resp.text
    except Exception as exc:
        print(f"خطا در استخراج صفحه ({url}): {exc}")
    return clean_fallback, ""


def is_valid_image_url(img_url: str) -> bool:
    if not img_url or img_url.startswith("data:"):
        return False
    lower = img_url.lower()
    if any(ext in lower for ext in (".svg", ".ico", "favicon", "gravatar", "pixel")):
        return False
    return True


def extract_image_url(entry, article_url: str, raw_html: str) -> str | None:
    candidates: list[str] = []

    for media in entry.get("media_content", []) or []:
        if media.get("url"):
            candidates.append(media["url"])
    for thumb in entry.get("media_thumbnail", []) or []:
        if thumb.get("url"):
            candidates.append(thumb["url"])
    for enc in entry.get("enclosures", []) or []:
        if enc.get("href") and str(enc.get("type", "")).startswith("image"):
            candidates.append(enc["href"])

    if raw_html:
        meta_patterns = [
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
            r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
        ]
        for pattern in meta_patterns:
            match = re.search(pattern, raw_html, re.IGNORECASE)
            if match:
                candidates.append(html.unescape(match.group(1).strip()))

    content_blocks = [entry.get("summary", "")]
    for item in entry.get("content", []) or []:
        content_blocks.append(item.get("value", ""))
    for block in content_blocks:
        match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', block or "", re.IGNORECASE)
        if match:
            candidates.append(html.unescape(match.group(1).strip()))

    for img in candidates:
        full_url = urljoin(article_url, img)
        if is_valid_image_url(full_url):
            return full_url
    return None


def download_image(image_url: str) -> tuple[bytes, str] | None:
    try:
        resp = requests.get(image_url, headers=HEADERS, timeout=15)
        if not resp.ok:
            return None
        content_type = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not content_type.startswith("image/"):
            return None
        if not (3_000 <= len(resp.content) <= 5_000_000):
            return None
        return resp.content, content_type
    except Exception as exc:
        print(f"خطا در دانلود تصویر ({image_url}): {exc}")
        return None


# --- ترجمه/بازنویسی تخصصی با Gemini API ---
def rewrite_with_gemini(
    client: genai.Client, title: str, content: str, source_name: str, category: str
) -> NewsOutput | None:
    cat_rule = CATEGORY_META[category]["rule"]
    prompt = f"""
شما سردبیر یک رسانه تخصصی فارسی‌زبان در حوزه «فیلم‌نامه‌نویسی، فیلم کوتاه و صنعت فیلم‌سازی» هستید.
مطلب زیر را از منبع «{source_name}» بررسی کنید.

معیار پذیرش این بخش (بسیار مهم):
{cat_rule}
اگر مطلب با معیار بالا همخوانی نداشت یا تبلیغاتی/رپورتاژ بود، حتماً فیلد is_relevant را false بگذارید.

قوانین نگارش فارسی (مهم برای نمایش در کپشن عکس کانال):
1. اگر متن منبع انگلیسی یا عربی بود، به فارسی روان و تخصصی ترجمه و بازنویسی کنید.
2. اگر متن منبع فارسی بود، بدون کپی‌برداری عینی جملات، حرفه‌ای بازنویسی کنید.
3. از اصطلاحات درست سینما و فیلم‌نامه‌نویسی استفاده کنید و نام فیلم‌ها/سریال‌های خارجی را در پرانتز به انگلیسی بیاورید.
4. تیتر (headline) کوتاه و خبری-تحلیلی باشد.
5. لید (lead) خلاصه جذاب در ۱ جمله باشد.
6. بدنه (body) مختصر، دقیق و در ۱ تا ۲ پاراگراف کوتاه (حداکثر ۴۵۰ کاراکتر) نوشته شود تا در کپشن عکس پیام‌رسان کامل جا شود و هیچ جزئیات جعلی اضافه نکنید.
7. دقیقاً ۳ تا ۴ برچسب فارسی مرتبط (بدون علامت #) پیشنهاد دهید.

عنوان اصلی: {title}
متن منبع:
{content}
"""
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=MODEL_NAME,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=NewsOutput,
                    temperature=0.35,
                ),
            )
            return NewsOutput.model_validate_json(response.text)
        except Exception as exc:
            error_text = str(exc)
            if ("503" in error_text or "429" in error_text) and attempt < 2:
                print(f"سرور هوش مصنوعی شلوغ است (تلاش {attempt + 1} از ۳)؛ صبر به مدت ۱۰ ثانیه...")
                time.sleep(10)
                continue
            print(f"خطا در ارتباط با Gemini API: {exc}")
            return None
    return None


# --- انتشار در کانال تلگرام یا بله (پست عکس‌دار با پشتیبانی بازگشت به متن) ---
def publish_to_messenger(
    news: NewsOutput,
    source_name: str,
    source_url: str,
    category: str,
    image_data: tuple[bytes, str] | None,
) -> bool:
    bot_token = (os.getenv("BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("CHAT_ID") or "").strip()
    api_base = (os.getenv("BOT_API_BASE") or "https://api.telegram.org").strip().rstrip("/")

    if not bot_token or not chat_id:
        return False

    if not api_base.startswith(("http://", "https://")):
        api_base = f"https://{api_base}"

    badge = CATEGORY_META[category]["badge"]
    tags_text = " ".join(f"#{tag.strip().replace(' ', '_')}" for tag in news.tags)
    is_bale = "bale.ai" in api_base

    if is_bale:
        link_line = f"🔗 {source_url}\n" if len(source_url) <= 120 else ""
        message = (
            f"{badge}\n\n"
            f"📰 {news.headline}\n\n"
            f"{news.lead}\n\n"
            f"{news.body}\n\n"
            f"📌 منبع: {source_name}\n"
            f"{link_line}\n"
            f"{tags_text}"
        )
        plain_len = len(message)
    else:
        message = (
            f"<b>{html.escape(badge)}</b>\n\n"
            f"<b>{html.escape(news.headline)}</b>\n\n"
            f"<i>{html.escape(news.lead)}</i>\n\n"
            f"{html.escape(news.body)}\n\n"
            f"📌 منبع: <a href=\"{html.escape(source_url)}\">{html.escape(source_name)}</a>\n\n"
            f"{html.escape(tags_text)}"
        )
        plain_len = len(re.sub(r"<[^>]+>", "", message))

    if image_data and plain_len <= 1000:
        img_bytes, content_type = image_data
        ext = content_type.split("/")[-1].replace("jpeg", "jpg")
        data = {"chat_id": chat_id, "caption": message}
        if not is_bale:
            data["parse_mode"] = "HTML"

        try:
            resp = requests.post(
                f"{api_base}/bot{bot_token}/sendPhoto",
                data=data,
                files={"photo": (f"news.{ext}", img_bytes, content_type)},
                timeout=30,
            )
            if resp.ok:
                print("ارسال با تصویر (sendPhoto) موفق بود.")
                return True
            print(f"خطای sendPhoto ({resp.status_code})؛ بازگشت به ارسال متنی: {resp.text}")
        except Exception as exc:
            print(f"خطا در sendPhoto؛ بازگشت به ارسال متنی: {exc}")

    payload = {"chat_id": chat_id, "text": message}
    if not is_bale:
        payload["parse_mode"] = "HTML"
        payload["disable_web_page_preview"] = False

    try:
        resp = requests.post(
            f"{api_base}/bot{bot_token}/sendMessage",
            json=payload,
            timeout=25,
        )
        if not resp.ok:
            print(f"پاسخ خطای پیام‌رسان ({resp.status_code}): {resp.text}")
            return False
        return True
    except Exception as exc:
        print(f"خطا در ارسال به پیام‌رسان: {exc}")
        return False


# --- انتشار اختیاری در وردپرس ---
def publish_to_wordpress(
    news: NewsOutput, source_name: str, source_url: str, category: str
) -> bool:
    wp_url = (os.getenv("WP_URL") or "").strip()
    wp_user = (os.getenv("WP_USER") or "").strip()
    wp_pass = (os.getenv("WP_APP_PASSWORD") or "").strip()

    if not all([wp_url, wp_user, wp_pass]):
        return False

    endpoint = f"{wp_url.rstrip('/')}/wp-json/wp/v2/posts"
    badge = CATEGORY_META[category]["badge"]
    paragraphs = "".join(f"<p>{html.escape(p)}</p>" for p in news.body.split("\n") if p.strip())
    html_content = (
        f"<p><em>{html.escape(badge)}</em></p>"
        f"<p><strong>{html.escape(news.lead)}</strong></p>"
        f"{paragraphs}"
        f"<p>منبع: <a href=\"{html.escape(source_url)}\" target=\"_blank\" rel=\"noopener noreferrer\">"
        f"{html.escape(source_name)}</a></p>"
    )

    payload = {"title": news.headline, "content": html_content, "status": "draft"}

    try:
        resp = requests.post(endpoint, json=payload, auth=(wp_user, wp_pass), timeout=25)
        if not resp.ok:
            print(f"پاسخ خطای وردپرس ({resp.status_code}): {resp.text}")
            return False
        return True
    except Exception as exc:
        print(f"خطا در انتشار روی وردپرس: {exc}")
        return False


# --- حلقه اجرای اصلی ---
def main() -> None:
    tehran_now = get_tehran_now()
    is_manual = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"

    if not is_manual and not (ACTIVE_START_HOUR <= tehran_now.hour < ACTIVE_END_HOUR):
        print(f"خارج از ساعت فعالیت ({tehran_now.strftime('%H:%M')} تهران). توقف تا ساعت {ACTIVE_START_HOUR}:00.")
        return

    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("متغیر محیطی GEMINI_API_KEY تنظیم نشده است.")

    client = genai.Client(api_key=api_key)
    history = load_history()
    daily_counts = history["daily_counts"]["counts"]
    published_this_run = 0

    print(f"زمان تهران: {tehran_now.strftime('%Y-%m-%d %H:%M')} | سهمیه امروز: {daily_counts}")

    ordered_categories = sorted(
        DAILY_QUOTAS.keys(),
        key=lambda c: daily_counts.get(c, 0) / DAILY_QUOTAS[c],
    )

    for cat in ordered_categories:
        if published_this_run >= MAX_POSTS_PER_RUN:
            break
        if daily_counts.get(cat, 0) >= DAILY_QUOTAS[cat]:
            continue

        cat_feeds = [f for f in RSS_FEEDS if f["category"] == cat]
        random.shuffle(cat_feeds)

        for feed_info in cat_feeds:
            if published_this_run >= MAX_POSTS_PER_RUN:
                break
            if daily_counts.get(cat, 0) >= DAILY_QUOTAS[cat]:
                break

            source_name = feed_info["name"]
            raw_entries = fetch_feed_entries(feed_info)
            if not raw_entries:
                continue

            entries = sorted(
                raw_entries,
                key=lambda e: get_entry_datetime(e) or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True,
            )

            for entry in entries[:6]:
                if published_this_run >= MAX_POSTS_PER_RUN:
                    break
                if daily_counts.get(cat, 0) >= DAILY_QUOTAS[cat]:
                    break

                if not is_fresh_entry(entry, cat):
                    continue

                url = entry.get("link", "").strip()
                title = entry.get("title", "").strip()
                summary = entry.get("summary", "").strip()
                entry_source = entry.get("source", {}).get("title") or source_name

                if not url or not title:
                    continue

                if is_duplicate(url, title, cat, history):
                    continue

                print(f"[{cat}] در حال پردازش: {title} ({entry_source})")
                full_text, raw_html = fetch_article_data(url, summary)
                rewritten = rewrite_with_gemini(client, title, full_text, entry_source, cat)

                if not rewritten:
                    time.sleep(SLEEP_BETWEEN_CALLS)
                    continue

                if not rewritten.is_relevant:
                    print(f"[{cat}] رد شد (خارج از معیار دسته): {title}")
                    history["rejected_hashes"].append(get_hash(f"{cat}:{url}"))
                    save_history(history)
                    time.sleep(SLEEP_BETWEEN_CALLS)
                    continue

                image_url = extract_image_url(entry, url, raw_html)
                image_data = download_image(image_url) if image_url else None

                sent_msg = publish_to_messenger(rewritten, entry_source, url, cat, image_data)
                sent_wp = publish_to_wordpress(rewritten, entry_source, url, cat)

                if sent_msg or sent_wp:
                    published_this_run += 1
                    daily_counts[cat] = daily_counts.get(cat, 0) + 1
                    history["published_hashes"].append(get_hash(url))
                    history["recent_titles"].append(title)
                    save_history(history)
                    print(f"[{cat}] منتشر شد: {rewritten.headline}")
                else:
                    print("هشدار: ارسال به مقصد ناموفق بود.")

                time.sleep(SLEEP_BETWEEN_CALLS)

    print(f"پایان اجرا. منتشرشده در این نوبت: {published_this_run} | وضعیت روزانه: {daily_counts}")


if __name__ == "__main__":
    main()
