import difflib
import hashlib
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import feedparser
import requests
import trafilatura
from google import genai
from google.genai import types
from pydantic import BaseModel

# --- تنظیمات اصلی و سهمیه‌بندی روزانه (مجموع ۱۰ پست = نسبت دقیق ۴۰/۲۰/۱۰/۱۰/۲۰) ---
# برای ۲۰ پست در روز، اعداد زیر را دو برابر کنید: 8, 4, 2, 2, 4
DAILY_QUOTAS = {
    "script_iran": 4,         # ۴۰٪ فیلم‌نامه ایرانی
    "script_gulf_africa": 2,  # ۲۰٪ فیلم‌نامه حوزه خلیج فارس و آفریقا
    "script_world": 1,        # ۱۰٪ فیلم‌نامه سایر کشورها
    "industry_iran": 1,       # ۱۰٪ صنعت فیلم‌سازی و بازیگران ایران
    "industry_world": 2,      # ۲۰٪ صنعت فیلم‌سازی و بازیگران جهان
}

CATEGORY_META = {
    "script_iran": {
        "badge": "✍️ فیلم‌نامه | ایران",
        "rule": (
            "فقط اخبار، تحلیل‌ها، مصاحبه‌ها، فراخوان‌ها و مطالب مرتبط با فیلم‌نامه، "
            "فیلم‌نامه‌نویسی، اقتباس ادبی و نگارش فیلم و سریال در ایران پذیرفته است. "
            "اخبار صرفاً بازیگری، گیشه یا حواشی را رد کن."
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
    "industry_iran": {
        "badge": "🎥 صنعت فیلم‌سازی | ایران",
        "rule": (
            "اخبار صنعت فیلم‌سازی داخل ایران شامل اخبار بازیگران، کارگردانان، شروع فیلم‌برداری، "
            "تولید فیلم و سریال نمایش خانگی و تلویزیون، جشنواره‌ها و اکران پذیرفته است."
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


def google_news_rss(query: str, hl: str, gl: str, ceid: str) -> str:
    return f"https://news.google.com/rss/search?q={quote(query)}&hl={hl}&gl={gl}&ceid={ceid}"


RSS_FEEDS = [
    # --- ۴۰٪: فیلم‌نامه ایران ---
    {
        "name": "اخبار فیلم‌نامه ایران (گوگل‌نیوز)",
        "url": google_news_rss(
            'فیلمنامه OR فیلمنامه‌نویس OR "فیلمنامه نویسی" OR "نگارش فیلمنامه" OR "اقتباس سینمایی"',
            "fa", "IR", "IR:fa",
        ),
        "category": "script_iran",
    },
    {"name": "سینماسینما", "url": "https://cinemacinema.ir/feed/", "category": "script_iran"},
    {"name": "فیلیموشات", "url": "https://www.filimo.com/shot/feed/", "category": "script_iran"},

    # --- ۲۰٪: فیلم‌نامه حوزه خلیج فارس و آفریقا ---
    {
        "name": "رسانه‌های عربی (خلیج فارس و آفریقا)",
        "url": google_news_rss(
            '(سيناريو OR "كاتب سيناريو" OR "كتابة السيناريو") (السعودية OR الإمارات OR الخليج OR قطر OR مصر OR المغرب OR أفريقيا)',
            "ar", "AE", "AE:ar",
        ),
        "category": "script_gulf_africa",
    },
    {
        "name": "رسانه‌های بین‌المللی (خلیج فارس و آفریقا)",
        "url": google_news_rss(
            '(screenwriting OR screenwriter OR script OR "writers room") (Saudi OR UAE OR Gulf OR MENA OR Africa OR Nollywood OR "Red Sea Film")',
            "en", "US", "US:en",
        ),
        "category": "script_gulf_africa",
    },
    {"name": "BroadcastPro ME", "url": "https://www.broadcastprome.com/feed/", "category": "script_gulf_africa"},
    {"name": "Screen Africa", "url": "https://www.screenafrica.com/feed/", "category": "script_gulf_africa"},

    # --- ۱۰٪: فیلم‌نامه سایر کشورها ---
    {"name": "Go Into The Story", "url": "https://gointothestory.blcklst.com/feed", "category": "script_world"},
    {"name": "No Film School", "url": "https://nofilmschool.com/rss.xml", "category": "script_world"},
    {"name": "John August", "url": "https://johnaugust.com/feed", "category": "script_world"},
    {"name": "Save the Cat", "url": "https://savethecat.com/feed", "category": "script_world"},

    # --- ۱۰٪: صنعت فیلم‌سازی ایران (بازیگران، تولید، اکران) ---
    {
        "name": "اخبار سینمای ایران (گوگل‌نیوز)",
        "url": google_news_rss(
            '"سینمای ایران" OR "فیلمبرداری" فیلم OR "بازیگر" سینما OR "سریال نمایش خانگی"',
            "fa", "IR", "IR:fa",
        ),
        "category": "industry_iran",
    },
    {"name": "سینماسینما", "url": "https://cinemacinema.ir/feed/", "category": "industry_iran"},
    {"name": "فیلیموشات", "url": "https://www.filimo.com/shot/feed/", "category": "industry_iran"},

    # --- ۲۰٪: صنعت فیلم‌سازی خارج از کشور ---
    {"name": "Deadline", "url": "https://deadline.com/feed/", "category": "industry_world"},
    {"name": "Variety Film", "url": "https://variety.com/v/film/feed", "category": "industry_world"},
    {"name": "Variety TV", "url": "https://variety.com/v/tv/feed", "category": "industry_world"},
    {"name": "Hollywood Reporter", "url": "https://www.hollywoodreporter.com/feed/", "category": "industry_world"},
    {"name": "IndieWire", "url": "https://www.indiewire.com/feed/", "category": "industry_world"},
]

HISTORY_FILE = Path("history.json")
MAX_POSTS_PER_RUN = 3        # سقف انتشار در هر اجرای ۳۰ دقیقه‌ای
SIMILARITY_THRESHOLD = 0.65  # آستانه تشخیص خبر مشابه
SLEEP_BETWEEN_CALLS = 6      # وقفه بین درخواست‌ها به هوش مصنوعی (ثانیه)
MODEL_NAME = "gemini-3.5-flash-lite"
TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AutoNewsBot/1.0)"
}


# --- ساختار خروجی اجباری هوش مصنوعی ---
class NewsOutput(BaseModel):
    is_relevant: bool
    headline: str
    lead: str
    body: str
    tags: list[str]


# --- مدیریت حافظه، ضدتکرار و سهمیه روزانه ---
def get_tehran_today() -> str:
    return datetime.now(TEHRAN_TZ).strftime("%Y-%m-%d")


def load_history() -> dict:
    today = get_tehran_today()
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
        ratio = difflib.SequenceMatcher(None, clean_title, prev_title).ratio()
        if ratio >= SIMILARITY_THRESHOLD:
            return True
    return False


# --- استخراج متن تمیز مقاله ---
def clean_html_text(raw: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(no_tags)).strip()


def extract_full_text(url: str, fallback_summary: str) -> str:
    clean_fallback = clean_html_text(fallback_summary)
    if "news.google.com" in url:
        return clean_fallback

    try:
        downloaded = trafilatura.fetch_url(url)
        if downloaded:
            text = trafilatura.extract(downloaded, include_comments=False, include_tables=False)
            if text and len(text) > 150:
                return text[:4000]
    except Exception as exc:
        print(f"خطا در استخراج متن کامل ({url}): {exc}")
    return clean_fallback


# --- ترجمه/بازنویسی تخصصی و فیلتر با Gemini API ---
def rewrite_with_gemini(
    client: genai.Client, title: str, content: str, source_name: str, category: str
) -> NewsOutput | None:
    cat_rule = CATEGORY_META[category]["rule"]
    prompt = f"""
شما سردبیر یک رسانه تخصصی فارسی‌زبان در حوزه «فیلم‌نامه‌نویسی و صنعت فیلم‌سازی» هستید.
مطلب زیر را از منبع «{source_name}» بررسی کنید.

معیار پذیرش این بخش (بسیار مهم):
{cat_rule}
اگر مطلب با معیار بالا همخوانی نداشت یا تبلیغاتی/رپورتاژ بود، حتماً فیلد is_relevant را false بگذارید.

قوانین نگارش فارسی:
1. اگر متن منبع انگلیسی یا عربی بود، آن را به فارسی روان، دقیق و تخصصی ترجمه و بازنویسی کنید.
2. اگر متن منبع فارسی بود، آن را با لحن اختصاصی و بدون کپی‌برداری عینی جملات بازنویسی کنید.
3. از اصطلاحات حرفه‌ای سینما و فیلم‌نامه‌نویسی (پیرنگ، قوس شخصیتی، اقتباس، شورانر، فیلم‌برداری و...) استفاده کنید و نام فیلم‌ها/سریال‌های خارجی را در پرانتز به انگلیسی بیاورید.
4. اگر متن منبع کوتاه و در حد خبر کوتاه یا تیتر بود، هیچ جزئیات جعلی از خودتان اضافه نکنید و بدنه (body) را در یک پاراگراف کوتاه و دقیق بنویسید؛ در غیر این صورت بدنه ۲ تا ۳ پاراگراف روان باشد.
5. تیتر (headline) کوتاه و خبری-تحلیلی و لید (lead) خلاصه جذاب در ۱ تا ۲ جمله باشد.
6. بین ۳ تا ۵ برچسب فارسی مرتبط (بدون علامت #) پیشنهاد دهید.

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


# --- انتشار در کانال تلگرام یا بله ---
def publish_to_messenger(
    news: NewsOutput, source_name: str, source_url: str, category: str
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
        message = (
            f"{badge}\n\n"
            f"📰 {news.headline}\n\n"
            f"{news.lead}\n\n"
            f"{news.body}\n\n"
            f"📌 منبع: {source_name}\n"
            f"🔗 {source_url}\n\n"
            f"{tags_text}"
        )
        payload = {"chat_id": chat_id, "text": message}
    else:
        message = (
            f"<b>{html.escape(badge)}</b>\n\n"
            f"<b>{html.escape(news.headline)}</b>\n\n"
            f"<i>{html.escape(news.lead)}</i>\n\n"
            f"{html.escape(news.body)}\n\n"
            f"📌 منبع: <a href=\"{html.escape(source_url)}\">{html.escape(source_name)}</a>\n\n"
            f"{html.escape(tags_text)}"
        )
        payload = {
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }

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

    payload = {
        "title": news.headline,
        "content": html_content,
        "status": "draft",
    }

    try:
        resp = requests.post(
            endpoint,
            json=payload,
            auth=(wp_user, wp_pass),
            timeout=25,
        )
        if not resp.ok:
            print(f"پاسخ خطای وردپرس ({resp.status_code}): {resp.text}")
            return False
        return True
    except Exception as exc:
        print(f"خطا در انتشار روی وردپرس: {exc}")
        return False


# --- حلقه اجرای اصلی با سهمیه‌بندی روزانه ---
def main() -> None:
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("متغیر محیطی GEMINI_API_KEY تنظیم نشده است.")

    client = genai.Client(api_key=api_key)
    history = load_history()
    daily_counts = history["daily_counts"]["counts"]
    published_this_run = 0

    print(f"وضعیت سهمیه امروز ({history['daily_counts']['date']}): {daily_counts}")

    for feed_info in RSS_FEEDS:
        if published_this_run >= MAX_POSTS_PER_RUN:
            break

        cat = feed_info["category"]
        if daily_counts.get(cat, 0) >= DAILY_QUOTAS[cat]:
            continue

        source_name = feed_info["name"]
        try:
            resp = requests.get(feed_info["url"], headers=HEADERS, timeout=30)
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
        except Exception as exc:
            print(f"خطا در خواندن فید {source_name}: {exc}")
            continue

        for entry in feed.entries[:6]:
            if published_this_run >= MAX_POSTS_PER_RUN:
                break
            if daily_counts.get(cat, 0) >= DAILY_QUOTAS[cat]:
                break

            url = entry.get("link", "").strip()
            title = entry.get("title", "").strip()
            summary = entry.get("summary", "").strip()

            # در گوگل‌نیوز، نام دقیق خبرگزاری در فیلد source وجود دارد
            entry_source = entry.get("source", {}).get("title") or source_name

            if not url or not title:
                continue

            if is_duplicate(url, title, cat, history):
                continue

            print(f"[{cat}] در حال پردازش: {title} ({entry_source})")
            full_text = extract_full_text(url, summary)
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

            sent_msg = publish_to_messenger(rewritten, entry_source, url, cat)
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
