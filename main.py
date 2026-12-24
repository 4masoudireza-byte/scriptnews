import difflib
import hashlib
import html
import json
import os
import time
from pathlib import Path

import feedparser
import requests
import trafilatura
from google import genai
from google.genai import types
from pydantic import BaseModel

# --- تنظیمات اصلی ---
RSS_FEEDS = [
    {"name": "زومیت", "url": "https://www.zoomit.ir/feed/"},
    {"name": "دیجیاتو", "url": "https://digiato.com/feed"},
    # فیدهای RSS سایت‌های مرجع خود را اینجا اضافه کنید
]

HISTORY_FILE = Path("history.json")
MAX_POSTS_PER_RUN = 3        # سقف انتشار در هر نوبت اجرا (محافظت از سهمیه رایگان)
SIMILARITY_THRESHOLD = 0.65  # آستانه تشخیص خبر مشابه از دو سایت مختلف (۰ تا ۱)
SLEEP_BETWEEN_CALLS = 6      # وقفه بین درخواست‌ها به هوش مصنوعی (ثانیه)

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


# --- مدیریت حافظه و ضدتکرار ---
def load_history() -> dict:
    if not HISTORY_FILE.exists():
        return {"published_hashes": [], "recent_titles": []}
    with HISTORY_FILE.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_history(history: dict) -> None:
    # نگه داشتن ۱۰۰۰ لینک و ۲۰۰ عنوان اخیر برای سبک ماندن فایل
    history["published_hashes"] = history["published_hashes"][-1000:]
    history["recent_titles"] = history["recent_titles"][-200:]
    with HISTORY_FILE.open("w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def get_url_hash(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()


def is_duplicate(url: str, title: str, history: dict) -> bool:
    url_hash = get_url_hash(url)
    if url_hash in history["published_hashes"]:
        return True

    # بررسی شباهت عنوان با اخبار اخیر برای جلوگیری از پوشش تکراری یک رویداد
    clean_title = title.strip()
    for prev_title in history["recent_titles"]:
        ratio = difflib.SequenceMatcher(None, clean_title, prev_title).ratio()
        if ratio >= SIMILARITY_THRESHOLD:
            return True
    return False


# --- استخراج متن کامل مقاله ---
def extract_full_text(url: str, fallback_summary: str) -> str:
    try:
        downloaded = trafilatura.fetch_url(url)
        if downloaded:
            text = trafilatura.extract(downloaded, include_comments=False, include_tables=False)
            if text and len(text) > 150:
                return text[:4000]  # محدودسازی طول ورودی برای صرفه‌جویی در توکن
    except Exception as exc:
        print(f"خطا در استخراج متن کامل ({url}): {exc}")
    return fallback_summary


# --- بازنویسی با Gemini API رایگان ---
def rewrite_with_gemini(
    client: genai.Client, title: str, content: str, source_name: str
) -> NewsOutput | None:
    prompt = f"""
شما سردبیر یک رسانه خبری حرفه‌ای فارسی‌زبان هستید.
خبر زیر را از منبع «{source_name}» بررسی و به‌صورت کاملاً اختصاصی بازنویسی کنید.

قوانین:
1. اگر متن تبلیغاتی، رپورتاژ آگهی یا فاقد ارزش خبری بود، فیلد is_relevant را false بگذارید.
2. تیتر (headline) کوتاه، دقیق، بدون کلیک‌بیت و جذاب باشد.
3. لید (lead) خلاصه خبر در ۱ تا ۲ جمله باشد.
4. بدنه خبر (body) در ۲ تا ۳ پاراگراف روان، بی‌طرف و بدون کپی‌برداری جملات اصلی نوشته شود.
5. بین ۳ تا ۵ برچسب (tags) تک‌کلمه‌ای یا دوکلمه‌ای فارسی (بدون علامت #) پیشنهاد دهید.

عنوان اصلی: {title}
متن منبع:
{content}
"""
    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=NewsOutput,
                temperature=0.4,
            ),
        )
        return NewsOutput.model_validate_json(response.text)
    except Exception as exc:
        print(f"خطا در ارتباط با Gemini API: {exc}")
        return None


# --- انتشار در کانال تلگرام یا بله (Bot API) ---
def publish_to_messenger(news: NewsOutput, source_name: str, source_url: str) -> bool:
    bot_token = os.getenv("BOT_TOKEN")
    chat_id = os.getenv("CHAT_ID")
    # برای تلگرام پیش‌فرض بماند؛ برای پیام‌رسان بله مقدار https://tapi.bale.ai را در Secrets ست کنید
    api_base = os.getenv("BOT_API_BASE", "https://api.telegram.org").rstrip("/")

    if not bot_token or not chat_id:
        return False

    tags_text = " ".join(f"#{tag.strip().replace(' ', '_')}" for tag in news.tags)
    is_bale = "bale.ai" in api_base

    if is_bale:
        message = (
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
            timeout=20,
        )
        resp.raise_for_status()
        return True
    except Exception as exc:
        print(f"خطا در ارسال به پیام‌رسان: {exc}")
        return False


# --- انتشار اختیاری در وردپرس (در صورت تنظیم Secrets وردپرس) ---
def publish_to_wordpress(news: NewsOutput, source_name: str, source_url: str) -> bool:
    wp_url = os.getenv("WP_URL")
    wp_user = os.getenv("WP_USER")
    wp_pass = os.getenv("WP_APP_PASSWORD")

    if not all([wp_url, wp_user, wp_pass]):
        return False

    endpoint = f"{wp_url.rstrip('/')}/wp-json/wp/v2/posts"
    paragraphs = "".join(f"<p>{html.escape(p)}</p>" for p in news.body.split("\n") if p.strip())
    html_content = (
        f"<p><strong>{html.escape(news.lead)}</strong></p>"
        f"{paragraphs}"
        f"<p>منبع: <a href=\"{html.escape(source_url)}\" target=\"_blank\" rel=\"noopener noreferrer\">"
        f"{html.escape(source_name)}</a></p>"
    )

    payload = {
        "title": news.headline,
        "content": html_content,
        "status": "draft",  # پس از اطمینان از کیفیت خروجی، به "publish" تغییر دهید
    }

    try:
        resp = requests.post(
            endpoint,
            json=payload,
            auth=(wp_user, wp_pass),
            timeout=20,
        )
        resp.raise_for_status()
        return True
    except Exception as exc:
        print(f"خطا در انتشار روی وردپرس: {exc}")
        return False


# --- حلقه اجرای اصلی ---
def main() -> None:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("متغیر محیطی GEMINI_API_KEY تنظیم نشده است.")

    client = genai.Client(api_key=api_key)
    history = load_history()
    published_count = 0

    for feed_info in RSS_FEEDS:
        if published_count >= MAX_POSTS_PER_RUN:
            break

        source_name = feed_info["name"]
        try:
            resp = requests.get(feed_info["url"], headers=HEADERS, timeout=30)
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
        except Exception as exc:
            print(f"خطا در خواندن فید {source_name}: {exc}")
            continue

        # بررسی ۵ خبر جدیدتر هر فید
        for entry in feed.entries[:5]:
            if published_count >= MAX_POSTS_PER_RUN:
                break

            url = entry.get("link", "").strip()
            title = entry.get("title", "").strip()
            summary = entry.get("summary", "").strip()

            if not url or not title:
                continue

            if is_duplicate(url, title, history):
                continue

            print(f"در حال پردازش: {title} ({source_name})")
            full_text = extract_full_text(url, summary)
            rewritten = rewrite_with_gemini(client, title, full_text, source_name)

            if not rewritten:
                time.sleep(SLEEP_BETWEEN_CALLS)
                continue

            # ثبت در تاریخچه حتی اگر نامرتبط باشد تا دوباره بررسی نشود
            history["published_hashes"].append(get_url_hash(url))
            history["recent_titles"].append(title)

            if not rewritten.is_relevant:
                print(f"رد شد (نامرتبط/تبلیغاتی): {title}")
                save_history(history)
                time.sleep(SLEEP_BETWEEN_CALLS)
                continue

            sent_msg = publish_to_messenger(rewritten, source_name, url)
            sent_wp = publish_to_wordpress(rewritten, source_name, url)

            if sent_msg or sent_wp:
                published_count += 1
                print(f"منتشر شد: {rewritten.headline}")
            else:
                print("هشدار: هیچ مقصد انتشاری تنظیم نشده یا ارسال ناموفق بود.")

            save_history(history)
            time.sleep(SLEEP_BETWEEN_CALLS)

    print(f"پایان اجرا. تعداد اخبار منتشرشده در این نوبت: {published_count}")


if __name__ == "__main__":
    main()
