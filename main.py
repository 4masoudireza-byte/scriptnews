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
from io import BytesIO
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse

import feedparser
import requests
import trafilatura
import urllib3
from google import genai
from google.genai import types
from pydantic import BaseModel

try:
    from googlenewsdecoder import new_decoderv1
except ImportError:
    new_decoderv1 = None

try:
    from PIL import Image
except ImportError:
    Image = None

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# --- سهمیه‌بندی روزانه (مجموع ۱۵ پست = ۷۰٪ ایران + ۲۰٪ کشورهای اسلامی + ۱۰٪ سایر کشورها) ---
DAILY_QUOTAS = {
    "iran_script_adapt": 11,    # ~۷۳٪ فیلم‌نامه و اقتباس در ایران
    "islamic_script_adapt": 3,  # ۲۰٪ فیلم‌نامه و اقتباس در کشورهای اسلامی
    "world_script_adapt": 1,    # ~۷٪ فیلم‌نامه و اقتباس در سایر کشورها
}

# اولویت‌بندی و هدف‌گذاری داخلی ایران (مجموع = ۱۱ خبر)
# اولویت ۱: تلویزیون | اولویت ۲: سینما | اولویت ۳: وی‌او‌دی | اولویت ۴: سایر (فیلم کوتاه، انیمیشن، مستند اقتباسی)
IRAN_MEDIUM_TARGETS = {
    "tv": 5,
    "cinema": 3,
    "vod": 2,
    "other": 1,
}
IRAN_MEDIUM_PRIORITY = ["tv", "cinema", "vod", "other"]

# حداکثر سن مجاز خبر برای هر دسته (به ساعت)
MAX_AGE_HOURS = {
    "iran_script_adapt": 240,     # حداکثر ۱۰ روز
    "islamic_script_adapt": 240,  # حداکثر ۱۰ روز
    "world_script_adapt": 168,    # حداکثر ۷ روز
}

# بازه ساعات مجاز انتشار به وقت تهران (۸ صبح تا ۲۳ شب = ۱۵ ساعت برای پخش یکنواخت ۱۵ خبر)
ACTIVE_START_HOUR = 8
ACTIVE_END_HOUR = 23

# کنترل نرخ درخواست به گوگل‌نیوز برای جلوگیری از خطای 429
GNEWS_MIN_INTERVAL = 3.5
LAST_GNEWS_TS = 0.0
GOOGLE_NEWS_BLOCKED = False

CATEGORY_META = {
    "iran_script_adapt": {
        "badge": "✍️ فیلم‌نامه و اقتباس | ایران",
        "geo_rule": (
            "مطلب باید مرتبط با ایران (تلویزیون/صداوسیما، سینما، وی‌او‌دی/نمایش خانگی، فیلم کوتاه یا انیمیشن ایران) باشد. "
            "اخبار صرفاً خارجی بدون پیوند با ایران را در این دسته رد کن."
        ),
    },
    "islamic_script_adapt": {
        "badge": "🌙 فیلم‌نامه و اقتباس | کشورهای اسلامی",
        "geo_rule": (
            "مطلب باید مرتبط با کشورهای اسلامی باشد. "
            "اولویت اول با کشورهای آفریقایی (مصر، مراکش، تونس، الجزایر، نیجریه، سودان، آفریقای جنوبی و...)، "
            "سوریه، عراق، مصر، یمن، لبنان، افغانستان و تاجیکستان است و اولویت بعدی سایر کشورهای اسلامی "
            "(ترکیه، اردن، فلسطین، پاکستان، اندونزی، مالزی، حوزه خلیج فارس و...). "
            "اخبار مربوط به ایران یا صرفاً هالیوود/اروپا را در این دسته رد کن."
        ),
    },
    "world_script_adapt": {
        "badge": "🌍 فیلم‌نامه و اقتباس | جهان",
        "geo_rule": (
            "مطلب باید مرتبط با سایر کشورهای جهان (مانند آمریکا، اروپا، کره جنوبی، ژاپن، چین، هند و...) باشد. "
            "اخبار مربوط به ایران یا کشورهای اسلامی را در این دسته رد کن."
        ),
    },
}

# کلیدواژه‌های پیش‌فیلتر موضوعی (گسترش‌یافته برای شکار اخبار تلویزیون، فیلم‌نامه و اقتباس)
FA_CINEMA_KEYWORDS = [
    "فیلمنامه", "فیلم‌نامه", "فیلمنامه‌نویس", "فیلم‌نامه‌نویس",
    "اقتباس", "مقتبس", "برگرفته از", "نگارش", "نویسنده", "نویسندگان",
    "رمان", "داستان", "قصه", "کتاب", "طرح فیلم", "بازنویسی",
    "تله‌فیلم", "تله فیلم", "انیمیشن", "پویانمایی", "فیلم کوتاه",
    "نمایشنامه", "سیمافیلم", "سریال", "مینی‌سریال",
    "تلویزیون", "تلویزیونی", "صداوسیما", "صدا و سیما", "سیما", "نمایش خانگی",
]

FA_BOOK_ADAPT_KEYWORDS = [
    "فیلمنامه", "فیلم‌نامه", "اقتباس", "مقتبس", "سینما", "سینمایی",
    "سریال", "تلویزیون", "تلویزیونی", "تله‌فیلم", "انیمیشن",
    "پویانمایی", "فیلم کوتاه", "نمایش خانگی", "سیمافیلم",
]

EN_SCRIPT_KEYWORDS = [
    "script", "screenplay", "screenwrit", "adapt", "novel", "book",
    "writer", "story", "drama", "series", "animation", "short film", "ip",
]

# کلیدواژه‌های تشخیص اولویت مدیوم در اخبار ایران
IRAN_MEDIUM_KEYWORDS = {
    "tv": [
        "تلویزیون", "تلویزیونی", "صداوسیما", "صدا و سیما", "سیمافیلم", "مرکز فیلمنامه",
        "تله‌فیلم", "تله فیلم", "شبکه یک", "شبکه دو", "شبکه سه", "شبکه چهار",
        "شبکه نسیم", "آی‌فیلم", "سیما", "سریال ماه رمضان", "سریال نوروزی",
    ],
    "cinema": [
        "سینمایی", "سینما", "جشنواره فجر", "اکران", "فیلم بلند", "کارگردان سینما",
        "پروانه ساخت", "فارابی", "حوزه هنری",
    ],
    "vod": [
        "نمایش خانگی", "وی‌او‌دی", "وی او دی", "vod", "فیلیمو", "فیلم‌نت", "فیلم نت",
        "نماوا", "شیدا", "تلوبیون پلاس", "پلتفرم", "ساترا",
    ],
    "other": [
        "فیلم کوتاه", "انجمن سینمای جوانان", "انیمیشن", "پویانمایی", "مستند",
    ],
}


def google_news_rss(query: str, hl: str, gl: str, ceid: str, when: str = "7d") -> str:
    full_query = f"{query} when:{when}" if when else query
    return f"https://news.google.com/rss/search?q={quote(full_query)}&hl={hl}&gl={gl}&ceid={ceid}"


RSS_FEEDS = [
    # ==========================================================
    # ۷۰ درصد: فیلم‌نامه و اقتباس در ایران
    # اولویت ۱: تلویزیون (medium="tv") — فیدهای مستقیم خبرگزاری‌ها + رها پرس + فرهیختگان
    # ==========================================================
    {
        "name": "رها پرس",
        "url": "https://rahapress.net/",
        "type": "html_archive",
        "try_wp_feed": True,
        "link_pattern": r"rahapress\.net/(?!category/|tag/|author/|page/|about|contact|ads|wp-)[^/?#]{4,}",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "خبرگزاری ایسنا (فرهنگ و هنر)",
        "url": "https://www.isna.ir/rss/tp/20",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "خبرگزاری مهر (فرهنگ و هنر)",
        "url": "https://www.mehrnews.com/rss/tp/1",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "خبرگزاری ایرنا (فرهنگ و هنر)",
        "url": "https://www.irna.ir/rss/tp/41",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "خبرگزاری تسنیم (فرهنگی)",
        "url": "https://www.tasnimnews.com/fa/rss/feed/0/7/4/%D9%81%D8%B1%D9%87%D9%86%DA%AF%DB%8C",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "خبرگزاری صبا",
        "url": "https://sabakhabar.ir/feed/",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "باشگاه خبرنگاران جوان (فرهنگی هنری)",
        "url": "https://www.yjc.ir/fa/rss/4",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "فرهیختگان آنلاین (فرهنگ و هنر)",
        "url": "https://farhikhteganonline.ir/news-archive/22",
        "type": "html_archive",
        "link_pattern": r"/(?:fa/)?(?:news|content|article)/\d+",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "اخبار سیمافیلم و سریال تلویزیونی (گوگل‌نیوز)",
        "url": google_news_rss(
            'سیمافیلم OR "سریال تلویزیونی" OR "مرکز فیلمنامه" OR تله‌فیلم',
            "fa", "IR", "IR:fa", when="10d",
        ),
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "اخبار فیلم‌نامه تلویزیون و صداوسیما (گوگل‌نیوز)",
        "url": google_news_rss(
            'تلویزیون OR صداوسیما OR سیما فیلمنامه OR فیلم‌نامه OR اقتباس OR نگارش',
            "fa", "IR", "IR:fa", when="10d",
        ),
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },

    # ==========================================================
    # اولویت ۲: سینما و اقتباس ادبی (medium="cinema")
    # ==========================================================
    {
        "name": "خبرآنلاین (فرهنگ و هنر)",
        "url": "https://www.khabaronline.ir/rss/tp/11",
        "category": "iran_script_adapt",
        "medium": "cinema",
        "priority": 2,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "همشهری آنلاین (فرهنگ و هنر)",
        "url": "https://www.hamshahrionline.ir/rss/tp/11",
        "category": "iran_script_adapt",
        "medium": "cinema",
        "priority": 2,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "ژورنال سینما (سینماروزان)",
        "url": "https://cinemajournal.ir/feed/",
        "category": "iran_script_adapt",
        "medium": "cinema",
        "priority": 2,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "فوژان نیوز",
        "url": "https://fozhannews.ir/feed/",
        "category": "iran_script_adapt",
        "medium": "cinema",
        "priority": 2,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "خبرگزاری کتاب ایران (ایبنا)",
        "url": "https://www.ibna.ir/rss",
        "category": "iran_script_adapt",
        "medium": "cinema",
        "priority": 2,
        "require_keywords": FA_BOOK_ADAPT_KEYWORDS,
    },
    {
        "name": "اخبار فیلم‌نامه و اقتباس ایران (گوگل‌نیوز)",
        "url": google_news_rss(
            'فیلمنامه OR فیلم‌نامه OR فیلمنامه‌نویس OR "اقتباس سینمایی" OR "اقتباس ادبی"',
            "fa", "IR", "IR:fa", when="7d",
        ),
        "category": "iran_script_adapt",
        "medium": "cinema",
        "priority": 2,
    },

    # ==========================================================
    # اولویت ۳: وی‌او‌دی / نمایش خانگی (medium="vod")
    # ==========================================================
    {
        "name": "فیلم‌نت نیوز",
        "url": "https://filmnet.ir/news/category/news/feed/",
        "category": "iran_script_adapt",
        "medium": "vod",
        "priority": 3,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "اخبار نمایش خانگی و پلتفرم‌ها (گوگل‌نیوز)",
        "url": google_news_rss(
            '"نمایش خانگی" OR فیلیمو OR فیلم‌نت OR نماوا فیلمنامه OR فیلم‌نامه OR اقتباس',
            "fa", "IR", "IR:fa", when="10d",
        ),
        "category": "iran_script_adapt",
        "medium": "vod",
        "priority": 3,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },

    # ==========================================================
    # اولویت ۴: سایر (فیلم کوتاه، انیمیشن و سایت‌های تخصصی)
    # ==========================================================
    {
        "name": "اخبار فیلم کوتاه و انیمیشن ایران (گوگل‌نیوز)",
        "url": google_news_rss(
            '"فیلم کوتاه" OR انیمیشن OR پویانمایی فیلمنامه OR فیلم‌نامه OR اقتباس',
            "fa", "IR", "IR:fa", when="14d",
        ),
        "category": "iran_script_adapt",
        "medium": "other",
        "priority": 4,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },

    # ==========================================================
    # ۲۰ درصد: فیلم‌نامه و اقتباس در کشورهای اسلامی
    # اولویت ۱: آفریقا، سوریه، عراق، مصر، یمن، لبنان، افغانستان، تاجیکستان
    # ==========================================================
    {
        "name": "Screen Africa",
        "url": "https://www.screenafrica.com/feed/",
        "category": "islamic_script_adapt",
        "priority": 1,
        "require_keywords": EN_SCRIPT_KEYWORDS,
    },
    {
        "name": "رسانه‌های مصر، سوریه، عراق، لبنان و یمن (عربی)",
        "url": google_news_rss(
            'سيناريو مسلسل OR "كاتب سيناريو" OR "مقتبس عن رواية" مصر OR سوريا OR العراق OR لبنان OR اليمن',
            "ar", "EG", "EG:ar", when="10d",
        ),
        "category": "islamic_script_adapt",
        "priority": 1,
    },
    {
        "name": "اخبار فیلم‌نامه و اقتباس آفریقا (انگلیسی)",
        "url": google_news_rss(
            'screenplay OR screenwriter OR adaptation Africa OR Egyptian OR Moroccan OR Tunisian OR Nollywood film OR series',
            "en", "US", "US:en", when="10d",
        ),
        "category": "islamic_script_adapt",
        "priority": 1,
    },
    {
        "name": "اخبار سینمای افغانستان و تاجیکستان (فارسی)",
        "url": google_news_rss(
            'فیلمنامه OR فیلم‌نامه OR اقتباس OR سریال افغانستان OR تاجیکستان',
            "fa", "IR", "IR:fa", when="14d",
        ),
        "category": "islamic_script_adapt",
        "priority": 1,
    },

    # --- اولویت ۲ کشورهای اسلامی (پشتیبان در صورت نبود خبر تازه در اولویت ۱) ---
    {
        "name": "BroadcastPro ME",
        "url": "https://www.broadcastprome.com/feed/",
        "category": "islamic_script_adapt",
        "priority": 2,
        "require_keywords": EN_SCRIPT_KEYWORDS,
    },
    {
        "name": "رسانه‌های ترکیه (سریال و فیلم‌نامه)",
        "url": google_news_rss(
            'senarist OR "romandan uyarlama" OR "senaryosunu" dizi',
            "tr", "TR", "TR:tr", when="7d",
        ),
        "category": "islamic_script_adapt",
        "priority": 2,
    },
    {
        "name": "رسانه‌های خلیج فارس",
        "url": google_news_rss(
            'سيناريو السعودية OR الإمارات OR قطر OR "البحر الأحمر السينمائي"',
            "ar", "AE", "AE:ar", when="10d",
        ),
        "category": "islamic_script_adapt",
        "priority": 2,
    },

    # ==========================================================
    # ۱۰ درصد: فیلم‌نامه و اقتباس در سایر کشورها
    # ==========================================================
    {
        "name": "Go Into The Story",
        "url": "https://gointothestory.blcklst.com/feed",
        "category": "world_script_adapt",
        "priority": 1,
    },
    {
        "name": "Save the Cat",
        "url": "https://savethecat.com/feed",
        "category": "world_script_adapt",
        "priority": 1,
    },
    {
        "name": "John August",
        "url": "https://johnaugust.com/feed",
        "category": "world_script_adapt",
        "priority": 1,
    },
    {
        "name": "ScreenCraft",
        "url": "https://screencraft.org/feed/",
        "category": "world_script_adapt",
        "priority": 1,
    },
    {
        "name": "No Film School",
        "url": "https://nofilmschool.com/rss.xml",
        "category": "world_script_adapt",
        "priority": 1,
        "require_keywords": EN_SCRIPT_KEYWORDS,
    },
    {
        "name": "اخبار اقتباس و فیلم‌نامه جهان (گوگل‌نیوز)",
        "url": google_news_rss(
            '"film adaptation" OR "TV adaptation" OR "spec script" novel OR book',
            "en", "US", "US:en", when="5d",
        ),
        "category": "world_script_adapt",
        "priority": 1,
    },
]

HISTORY_FILE = Path("history.json")
MAX_POSTS_PER_RUN = 1
SIMILARITY_THRESHOLD = 0.65
SLEEP_BETWEEN_CALLS = 6
MODEL_NAME = "gemini-3.5-flash-lite"
TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept-Language": "fa,en-US;q=0.9,en;q=0.8",
}


# --- ساختار خروجی هوش مصنوعی ---
class NewsOutput(BaseModel):
    is_relevant: bool
    medium: str       # یکی از: تلویزیون، سینما، وی‌او‌دی، سایر
    format_type: str  # یکی از: سریال، سینمایی، تله‌فیلم، فیلم کوتاه، انیمیشن، مستند اقتباسی، فیلم‌نامه
    headline: str
    lead: str
    body: str
    tags: list[str]


def is_google_news_url(url: str) -> bool:
    return "news.google.com" in (url or "")


# --- درخواست HTTP مقاوم در برابر خطای SSL و کنترل نرخ گوگل‌نیوز ---
def safe_get(url: str, timeout: int = 20, extra_headers: dict | None = None) -> requests.Response:
    global LAST_GNEWS_TS
    if is_google_news_url(url):
        elapsed = time.time() - LAST_GNEWS_TS
        if elapsed < GNEWS_MIN_INTERVAL:
            time.sleep(GNEWS_MIN_INTERVAL - elapsed)
        LAST_GNEWS_TS = time.time()

    req_headers = dict(HEADERS)
    if extra_headers:
        req_headers.update(extra_headers)
    try:
        return requests.get(url, headers=req_headers, timeout=timeout, allow_redirects=True)
    except requests.exceptions.SSLError:
        return requests.get(url, headers=req_headers, timeout=timeout, verify=False, allow_redirects=True)


# --- رمزگشایی لینک واسط گوگل‌نیوز به لینک اصلی سایت خبری ---
def resolve_article_url(url: str) -> str:
    if not is_google_news_url(url):
        return url
    if new_decoderv1 is None:
        return url
    try:
        decoded = new_decoderv1(url, interval=1)
        if decoded.get("status") and decoded.get("decoded_url"):
            real_url = decoded["decoded_url"].strip()
            print(f"لینک گوگل‌نیوز رمزگشایی شد -> {real_url}")
            return real_url
    except Exception as exc:
        print(f"رمزگشایی لینک گوگل‌نیوز ناموفق بود: {exc}")
    return url


# --- مدیریت زمان، پخش یکنواخت در طول روز، حافظه و ضدتکرار ---
def get_tehran_now() -> datetime:
    return datetime.now(TEHRAN_TZ)


def get_allowed_posts_so_far(tehran_now: datetime) -> int:
    """محاسبه سقف مجاز انتشار تا ساعت فعلی روز برای جلوگیری از تمام شدن سهمیه در صبح."""
    total_quota = sum(DAILY_QUOTAS.values())
    total_hours = max(1, ACTIVE_END_HOUR - ACTIVE_START_HOUR)
    elapsed_hours = (tehran_now.hour - ACTIVE_START_HOUR) + (tehran_now.minute / 60.0)
    if elapsed_hours < 0:
        return 0
    allowed = int((elapsed_hours / total_hours) * total_quota) + 1
    return min(total_quota, allowed)


def load_history() -> dict:
    today = get_tehran_now().strftime("%Y-%m-%d")
    default_daily = {
        "date": today,
        "counts": {k: 0 for k in DAILY_QUOTAS},
        "iran_mediums": {m: 0 for m in IRAN_MEDIUM_TARGETS},
    }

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
        old_counts = daily.get("counts") or {}
        old_mediums = daily.get("iran_mediums") or {}
        data["daily_counts"] = {
            "date": today,
            "counts": {cat: int(old_counts.get(cat, 0)) for cat in DAILY_QUOTAS},
            "iran_mediums": {m: int(old_mediums.get(m, 0)) for m in IRAN_MEDIUM_TARGETS},
        }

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


def normalize_medium_key(medium_text: str) -> str:
    txt = (medium_text or "").strip().lower()
    if any(k in txt for k in ("تلویزیون", "صداوسیما", "سیما", "tv")):
        return "tv"
    if any(k in txt for k in ("سینما", "cinema")):
        return "cinema"
    if any(k in txt for k in ("وی‌او‌دی", "وی او دی", "نمایش خانگی", "پلتفرم", "vod")):
        return "vod"
    return "other"


# --- بررسی تاریخ، تازگی، پیش‌فیلتر و اولویت‌بندی منابع ---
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


def passes_keyword_prefilter(title: str, summary: str, keywords: list[str] | None) -> bool:
    if not keywords:
        return True
    haystack = f"{title} {clean_html_text(summary)}".lower()
    return any(kw.lower() in haystack for kw in keywords)


def sort_direct_first(group: list[dict]) -> list[dict]:
    """قرار دادن فیدهای مستقیم و آرشیو HTML پیش از فیدهای گوگل‌نیوز برای کاهش فشار 429."""
    direct = [f for f in group if not is_google_news_url(f["url"])]
    gnews = [f for f in group if is_google_news_url(f["url"])]
    random.shuffle(direct)
    random.shuffle(gnews)
    return direct + gnews


def get_ordered_feeds(category: str, iran_mediums: dict) -> tuple[list[dict], str | None]:
    cat_feeds = [f for f in RSS_FEEDS if f["category"] == category]

    if category == "iran_script_adapt":
        ordered_mediums = sorted(
            IRAN_MEDIUM_PRIORITY,
            key=lambda m: (
                iran_mediums.get(m, 0) / IRAN_MEDIUM_TARGETS[m],
                IRAN_MEDIUM_PRIORITY.index(m),
            ),
        )
        preferred_medium = ordered_mediums[0]
        ordered: list[dict] = []
        for medium in ordered_mediums:
            group = [f for f in cat_feeds if f.get("medium") == medium]
            ordered.extend(sort_direct_first(group))
        return ordered, preferred_medium

    ordered = []
    for prio in sorted({f.get("priority", 1) for f in cat_feeds}):
        group = [f for f in cat_feeds if f.get("priority", 1) == prio]
        ordered.extend(sort_direct_first(group))
    return ordered, None


def entry_medium_priority_score(entry, preferred_medium: str | None) -> int:
    if not preferred_medium:
        return 0
    haystack = f"{entry.get('title', '')} {clean_html_text(entry.get('summary', ''))}".lower()
    if any(kw in haystack for kw in IRAN_MEDIUM_KEYWORDS.get(preferred_medium, [])):
        return 2
    if any(kw in haystack for kw in IRAN_MEDIUM_KEYWORDS["tv"]):
        return 1
    return 0


# --- استخراج مستقیم لیست خبرها از صفحات آرشیو HTML (با کشف خودکار RSS و عیب‌یاب) ---
def discover_rss_url(raw_html: str, base_url: str) -> str | None:
    patterns = [
        r'<link[^>]+type=["\']application/rss\+xml["\'][^>]+href=["\']([^"\']+)["\']',
        r'<link[^>]+href=["\']([^"\']+)["\'][^>]+type=["\']application/rss\+xml["\']',
    ]
    for pattern in patterns:
        match = re.search(pattern, raw_html, re.IGNORECASE)
        if match:
            return urljoin(base_url, html.unescape(match.group(1).strip()))
    return None


def extract_html_archive_entries(raw_html: str, base_url: str, link_pattern: str, source_name: str) -> list[dict]:
    entries: list[dict] = []
    seen_urls: set[str] = set()
    sample_links: list[str] = []
    base_host = urlparse(base_url).netloc.lower()
    anchor_re = re.compile(r'<a\b([^>]*?)href=["\']([^"\']+)["\']([^>]*)>(.*?)</a>', re.IGNORECASE | re.DOTALL)

    for pre_attr, href, post_attr, inner in anchor_re.findall(raw_html):
        href_clean = html.unescape(href.strip())
        if not href_clean or href_clean.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        full_url = urljoin(base_url, href_clean)
        parsed = urlparse(full_url)
        if parsed.netloc.lower() != base_host:
            continue
        if len(sample_links) < 6 and parsed.path not in sample_links:
            sample_links.append(parsed.path)

        if not re.search(link_pattern, full_url, re.IGNORECASE):
            continue
        if full_url in seen_urls:
            continue

        title = clean_html_text(inner)
        if len(title) < 10:
            attr_blob = f"{pre_attr} {post_attr} {inner}"
            m_attr = re.search(r'(?:title|alt)=["\']([^"\']{10,})["\']', attr_blob, re.IGNORECASE)
            if m_attr:
                title = clean_html_text(m_attr.group(1))

        if len(title) < 10:
            continue

        seen_urls.add(full_url)
        entries.append({
            "link": full_url,
            "title": title[:220],
            "summary": "",
            "source": {"title": source_name},
        })

    if not entries:
        print(f"عیب‌یابی آرشیو {source_name}: طول HTML={len(raw_html)} | نمونه مسیرها={sample_links}")
    return entries


# --- خواندن فید (RSS یا صفحه آرشیو HTML) با مدار قطع‌کن 429 گوگل‌نیوز ---
def fetch_feed_entries(feed_info: dict) -> list:
    global GOOGLE_NEWS_BLOCKED
    source_name = feed_info["name"]
    feed_type = feed_info.get("type", "rss")
    url = feed_info["url"]

    if is_google_news_url(url) and GOOGLE_NEWS_BLOCKED:
        return []

    try:
        resp = safe_get(url, timeout=18)
        if resp.status_code == 429 and is_google_news_url(url):
            GOOGLE_NEWS_BLOCKED = True
            print(f"گوگل‌نیوز محدودیت موقت (429) اعمال کرد ({source_name})؛ ادامه اجرا با منابع مستقیم...")
            return []
        resp.raise_for_status()

        if feed_type == "html_archive":
            if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
                resp.encoding = resp.apparent_encoding or "utf-8"

            # اگر داخل صفحه لینک RSS رسمی بود یا فید وردپرس داشت، اولویت با آن است
            rss_candidates: list[str] = []
            discovered = discover_rss_url(resp.text, resp.url or url)
            if discovered:
                rss_candidates.append(discovered)
            if feed_info.get("try_wp_feed"):
                wp_feed = urljoin(resp.url or url, "/feed/")
                if wp_feed not in rss_candidates:
                    rss_candidates.append(wp_feed)

            for rss_url in rss_candidates:
                try:
                    rss_resp = safe_get(rss_url, timeout=15)
                    if rss_resp.ok:
                        parsed_rss = feedparser.parse(rss_resp.content)
                        if parsed_rss.entries:
                            print(f"فید RSS کشف‌شده برای {source_name}: {len(parsed_rss.entries)} مورد.")
                            return parsed_rss.entries
                except Exception:
                    pass

            entries = extract_html_archive_entries(
                resp.text,
                resp.url or url,
                feed_info.get("link_pattern", r"/(?:fa/)?(?:news|content|article)/\d+"),
                source_name,
            )
            print(f"آرشیو {source_name}: {len(entries)} خبر استخراج شد.")
            if entries:
                return entries
        else:
            feed = feedparser.parse(resp.content)
            print(f"فید {source_name}: {len(feed.entries)} مورد دریافت شد.")
            if feed.entries:
                return feed.entries
    except Exception as exc:
        if "429" in str(exc) and is_google_news_url(url):
            GOOGLE_NEWS_BLOCKED = True
            print(f"گوگل‌نیوز محدودیت موقت (429) اعمال کرد ({source_name})؛ ادامه اجرا با منابع مستقیم...")
            return []
        print(f"منبع مستقیم {source_name} در دسترس نبود ({exc})")

    fallback_domain = feed_info.get("fallback_domain")
    if fallback_domain and not GOOGLE_NEWS_BLOCKED:
        when = feed_info.get("fallback_when", "14d")
        query = feed_info.get("fallback_query") or f"site:{fallback_domain}"
        fallback_url = google_news_rss(query, "fa", "IR", "IR:fa", when=when)
        print(f"تلاش از مسیر جایگزین گوگل‌نیوز برای {source_name} ({fallback_domain})...")
        try:
            resp = safe_get(fallback_url, timeout=18)
            if resp.status_code == 429:
                GOOGLE_NEWS_BLOCKED = True
                print("گوگل‌نیوز در مسیر جایگزین محدودیت (429) اعمال کرد؛ توقف درخواست‌های گوگل‌نیوز در این نوبت.")
                return []
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
            print(f"مسیر جایگزین {source_name}: {len(feed.entries)} مورد.")
            return feed.entries
        except Exception as exc:
            print(f"مسیر جایگزین برای {source_name} نیز ناموفق بود: {exc}")

    return []


# --- استخراج متن کامل و تصویر شاخص ---
def clean_html_text(raw: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(no_tags)).strip()


def fetch_article_data(url: str, fallback_summary: str) -> tuple[str, str, str]:
    clean_fallback = clean_html_text(fallback_summary)
    real_url = resolve_article_url(url)

    if is_google_news_url(real_url):
        return clean_fallback, "", real_url

    try:
        resp = safe_get(real_url, timeout=15)
        if resp.ok:
            final_url = resp.url or real_url
            if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
                resp.encoding = resp.apparent_encoding or "utf-8"
            raw_html = resp.text
            text = trafilatura.extract(raw_html, include_comments=False, include_tables=False)
            if text and len(text) > 150:
                return text[:3500], raw_html, final_url
            return clean_fallback, raw_html, final_url
    except Exception as exc:
        print(f"خطا در استخراج صفحه ({real_url}): {exc}")
    return clean_fallback, "", real_url


def is_valid_image_url(img_url: str) -> bool:
    if not img_url or img_url.startswith("data:"):
        return False
    lower = img_url.lower()
    blocked = (".svg", ".ico", "favicon", "gravatar", "pixel", "logo", "lh3.googleusercontent.com")
    if any(b in lower for b in blocked):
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
            r'<meta[^>]+property=["\']og:image:secure_url["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
            r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
            r'<meta[^>]+itemprop=["\']image["\'][^>]+content=["\']([^"\']+)["\']',
            r'"image"\s*:\s*\{\s*"@type"\s*:\s*"ImageObject"[^}]*"url"\s*:\s*"([^"]+)"',
        ]
        for pattern in meta_patterns:
            match = re.search(pattern, raw_html, re.IGNORECASE)
            if match:
                candidates.append(html.unescape(match.group(1).strip().replace("\\/", "/")))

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


def normalize_image(img_bytes: bytes, content_type: str) -> tuple[bytes, str]:
    if content_type in ("image/jpeg", "image/jpg", "image/png") and len(img_bytes) <= 4_500_000:
        return img_bytes, content_type
    if Image is None:
        return img_bytes, content_type
    try:
        with Image.open(BytesIO(img_bytes)) as img:
            rgb_img = img.convert("RGB")
            rgb_img.thumbnail((1600, 1600))
            out = BytesIO()
            rgb_img.save(out, format="JPEG", quality=88, optimize=True)
            return out.getvalue(), "image/jpeg"
    except Exception as exc:
        print(f"تبدیل فرمت تصویر ({content_type}) به JPEG ناموفق بود: {exc}")
        return img_bytes, content_type


def download_image(image_url: str, article_url: str) -> tuple[bytes, str] | None:
    parsed = urlparse(article_url)
    referer = f"{parsed.scheme}://{parsed.netloc}/" if parsed.netloc else ""
    extra_headers = {"Accept": "image/jpeg,image/png,image/webp,*/*;q=0.8"}
    if referer:
        extra_headers["Referer"] = referer

    try:
        resp = safe_get(image_url, timeout=15, extra_headers=extra_headers)
        if not resp.ok:
            print(f"دانلود تصویر ناموفق بود (کد {resp.status_code}): {image_url}")
            return None
        content_type = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not content_type.startswith("image/"):
            print(f"محتوای لینک تصویر معتبر نیست ({content_type}): {image_url}")
            return None
        if not (3_000 <= len(resp.content) <= 8_000_000):
            print(f"حجم تصویر خارج از بازه مجاز است ({len(resp.content)} بایت): {image_url}")
            return None
        return normalize_image(resp.content, content_type)
    except Exception as exc:
        print(f"خطا در دانلود تصویر ({image_url}): {exc}")
        return None


# --- فیلتر سخت‌گیرانه، ترجمه و بازنویسی با Gemini API ---
def rewrite_with_gemini(
    client: genai.Client, title: str, content: str, source_name: str, category: str
) -> NewsOutput | None:
    geo_rule = CATEGORY_META[category]["geo_rule"]
    prompt = f"""
شما سردبیر یک رسانه کاملاً تخصصی فارسی‌زبان با محوریت انحصاری «فیلم‌نامه و اقتباس» هستید.
مطلب زیر را از منبع «{source_name}» با دقت بسیار بالا ارزیابی کنید.

شروط الزامی پذیرش (اگر حتی یک شرط برقرار نبود، حتماً is_relevant را false بگذارید):
1. محوریت موضوع: مطلب باید مستقیماً درباره «فیلم‌نامه» (نگارش، بازنویسی، ساختار دراماتیک، اتاق نویسندگان، فروش یا فراخوان فیلم‌نامه، جایزه فیلم‌نامه، گفت‌وگوی تخصصی فیلم‌نامه‌نویس) یا «اقتباس» (تبدیل کتاب، رمان، داستان کوتاه، نمایشنامه، کمیک/وب‌تون یا روایت واقعی/مستند به اثر نمایشی) باشد.
   - اخبار عمومی سینما یا کتاب (صرفاً رونمایی کتاب بدون بحث اقتباس، انتخاب بازیگر، اکران، فروش گیشه، تیزر، حواشی شخصی، جایزه غیرمرتبط با فیلم‌نامه، تجهیزات دوربین/نور، تبلیغات و رپورتاژ) را قطعاً رد کن و هرگز به اجبار یک خبر غیرمرتبط را در تیتر به فیلم‌نامه ربط نده.
2. قالب‌های مجاز (فقط آثار داستانی):
   - سریال، تله‌فیلم، فیلم سینمایی، فیلم کوتاه و انیمیشن (پویانمایی).
   - قانون مستند: اخبار معمولی فیلم مستند را رد کن! خبر مربوط به «مستند» فقط و فقط زمانی مجاز است که مستقیماً به حوزه «اقتباس» مرتبط باشد (مثل اقتباس یک اثر داستانی از مستند، یا تبدیل کتاب/داستان به مستند اقتباسی).
3. مرز جغرافیایی این دسته:
   - {geo_rule}

قوانین نگارش فارسی (مناسب برای کپشن عکس کانال):
1. اگر متن منبع انگلیسی، عربی یا ترکی استانبولی بود، به فارسی روان، دقیق و تخصصی ترجمه و بازنویسی کن.
2. از هیچ حرف روسی/سیریلیک یا کاراکتر ترکی در کلمات فارسی استفاده نکن؛ نام اشخاص را کاملاً با الفبای فارسی بنویس.
3. اگر متن منبع فارسی بود، بدون کپی‌برداری عینی جملات، حرفه‌ای و منسجم بازنویسی کن.
4. از اصطلاحات حرفه‌ای فیلم‌نامه‌نویسی و اقتباس (پیرنگ، قوس شخصیتی، اقتباس وفادارانه/آزاد، اتاق نویسندگان، شورانر و...) استفاده کن و نام آثار خارجی را در پرانتز به زبان اصلی/انگلیسی بیاور.
5. فیلد medium را دقیقاً یکی از این ۴ مقدار بگذار: «تلویزیون»، «سینما»، «وی‌او‌دی» یا «سایر».
6. فیلد format_type را دقیقاً یکی از این مقادیر بگذار: «سریال»، «سینمایی»، «تله‌فیلم»، «فیلم کوتاه»، «انیمیشن»، «مستند اقتباسی» یا «فیلم‌نامه».
7. تیتر (headline) کوتاه و تخصصی، لید (lead) خلاصه جذاب در ۱ جمله، و بدنه (body) در ۱ تا ۲ پاراگراف کوتاه (حداکثر ۴۲۰ کاراکتر) و بدون هیچ اطلاعات جعلی باشد.
8. دقیقاً ۳ تا ۴ برچسب فارسی مرتبط (بدون علامت #) پیشنهاد بده.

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
                    temperature=0.3,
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


# --- ساخت هدر و متن پیام با رعایت سقف ۱۰۰۰ کاراکتر برای کپشن عکس ---
def build_header_line(category: str, news: NewsOutput) -> str:
    badge = CATEGORY_META[category]["badge"]
    medium_label = news.medium.strip()
    format_label = news.format_type.strip()

    if category == "iran_script_adapt" and medium_label in ("تلویزیون", "سینما", "وی‌او‌دی"):
        if medium_label == "سینما" and format_label == "سینمایی":
            return f"{badge} | سینمایی"
        return f"{badge} | {medium_label} - {format_label}" if format_label else f"{badge} | {medium_label}"
    return f"{badge} | {format_label}" if format_label else badge


def build_messenger_text(
    news: NewsOutput,
    source_name: str,
    source_url: str,
    category: str,
    is_bale: bool,
    max_plain_len: int | None = None,
) -> tuple[str, int]:
    header_line = build_header_line(category, news)
    tags_text = " ".join(f"#{tag.strip().replace(' ', '_')}" for tag in news.tags)
    body_text = news.body.strip()

    def render(body_val: str) -> tuple[str, int]:
        if is_bale:
            link_line = f"🔗 {source_url}\n" if len(source_url) <= 120 else ""
            msg = (
                f"{header_line}\n\n"
                f"📰 {news.headline}\n\n"
                f"{news.lead}\n\n"
                f"{body_val}\n\n"
                f"📌 منبع: {source_name}\n"
                f"{link_line}\n"
                f"{tags_text}"
            )
            return msg, len(msg)
        msg = (
            f"<b>{html.escape(header_line)}</b>\n\n"
            f"<b>{html.escape(news.headline)}</b>\n\n"
            f"<i>{html.escape(news.lead)}</i>\n\n"
            f"{html.escape(body_val)}\n\n"
            f"📌 منبع: <a href=\"{html.escape(source_url)}\">{html.escape(source_name)}</a>\n\n"
            f"{html.escape(tags_text)}"
        )
        return msg, len(re.sub(r"<[^>]+>", "", msg))

    msg, plain_len = render(body_text)
    if max_plain_len and plain_len > max_plain_len:
        excess = plain_len - max_plain_len + 4
        if len(body_text) > excess + 40:
            trimmed = body_text[:-excess].rsplit(" ", 1)[0].rstrip("،؛:. ") + "..."
            msg, plain_len = render(trimmed)
    return msg, plain_len


# --- انتشار در کانال تلگرام یا بله (اولویت قطعی با پست عکس‌دار) ---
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

    is_bale = "bale.ai" in api_base

    if image_data:
        caption_msg, plain_len = build_messenger_text(
            news, source_name, source_url, category, is_bale, max_plain_len=990
        )
        if plain_len <= 1020:
            img_bytes, content_type = image_data
            ext = content_type.split("/")[-1].replace("jpeg", "jpg")
            data = {"chat_id": chat_id, "caption": caption_msg}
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
        else:
            print(f"کپشن حتی پس از کوتاه‌سازی بلند بود ({plain_len} کاراکتر)؛ ارسال به‌صورت متنی.")
    else:
        print("تصویر معتبری برای این خبر به دست نیامد؛ ارسال به‌صورت متنی.")

    full_msg, _ = build_messenger_text(news, source_name, source_url, category, is_bale)
    payload = {"chat_id": chat_id, "text": full_msg}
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
    header_line = build_header_line(category, news)
    paragraphs = "".join(f"<p>{html.escape(p)}</p>" for p in news.body.split("\n") if p.strip())
    html_content = (
        f"<p><em>{html.escape(header_line)}</em></p>"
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
    force_run = (os.getenv("FORCE_RUN") or "").strip().lower() == "true"

    if not force_run and not (ACTIVE_START_HOUR <= tehran_now.hour < ACTIVE_END_HOUR):
        print(f"خارج از ساعت فعالیت ({tehran_now.strftime('%H:%M')} تهران). توقف تا ساعت {ACTIVE_START_HOUR}:00.")
        return

    history = load_history()
    daily_counts = history["daily_counts"]["counts"]
    iran_mediums = history["daily_counts"]["iran_mediums"]
    total_published_today = sum(daily_counts.values())
    allowed_so_far = get_allowed_posts_so_far(tehran_now)

    print(
        f"زمان تهران: {tehran_now.strftime('%Y-%m-%d %H:%M')} | "
        f"سهمیه امروز: {daily_counts} | تفکیک ایران: {iran_mediums} | "
        f"سقف مجاز تا این ساعت: {allowed_so_far}"
    )

    if not force_run and total_published_today >= allowed_so_far:
        print(
            f"تعداد اخبار منتشرشده امروز ({total_published_today}) به سقف مجاز این ساعت ({allowed_so_far}) رسیده است؛ "
            "انتشار بعدی در ساعت آینده انجام می‌شود."
        )
        return

    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("متغیر محیطی GEMINI_API_KEY تنظیم نشده است.")

    client = genai.Client(api_key=api_key)
    published_this_run = 0
    ai_calls_this_run = 0
    max_ai_calls_per_run = 15

    ordered_categories = sorted(
        DAILY_QUOTAS.keys(),
        key=lambda c: daily_counts.get(c, 0) / DAILY_QUOTAS[c],
    )

    for cat in ordered_categories:
        if published_this_run >= MAX_POSTS_PER_RUN or ai_calls_this_run >= max_ai_calls_per_run:
            break
        if daily_counts.get(cat, 0) >= DAILY_QUOTAS[cat]:
            continue

        cat_feeds, preferred_medium = get_ordered_feeds(cat, iran_mediums)
        if preferred_medium:
            print(f"[iran_script_adapt] اولویت مدیوم این نوبت: {preferred_medium}")

        for feed_info in cat_feeds:
            if published_this_run >= MAX_POSTS_PER_RUN or ai_calls_this_run >= max_ai_calls_per_run:
                break
            if daily_counts.get(cat, 0) >= DAILY_QUOTAS[cat]:
                break

            source_name = feed_info["name"]
            raw_entries = fetch_feed_entries(feed_info)
            if not raw_entries:
                continue

            entries = sorted(
                raw_entries,
                key=lambda e: (
                    entry_medium_priority_score(e, preferred_medium),
                    get_entry_datetime(e) or datetime.min.replace(tzinfo=timezone.utc),
                ),
                reverse=True,
            )

            scan_limit = 40 if feed_info.get("require_keywords") else 12
            skipped_old = 0
            skipped_kw = 0
            skipped_dup = 0
            checked_ai = 0

            for entry in entries[:scan_limit]:
                if published_this_run >= MAX_POSTS_PER_RUN or ai_calls_this_run >= max_ai_calls_per_run:
                    break
                if daily_counts.get(cat, 0) >= DAILY_QUOTAS[cat]:
                    break

                if not is_fresh_entry(entry, cat):
                    skipped_old += 1
                    continue

                url = entry.get("link", "").strip()
                title = entry.get("title", "").strip()
                summary = entry.get("summary", "").strip()
                entry_source = entry.get("source", {}).get("title") or source_name

                if not url or not title:
                    continue

                if not passes_keyword_prefilter(title, summary, feed_info.get("require_keywords")):
                    skipped_kw += 1
                    continue

                if is_duplicate(url, title, cat, history):
                    skipped_dup += 1
                    continue

                checked_ai += 1
                print(f"[{cat}] در حال بررسی تخصصی: {title} ({entry_source})")
                full_text, raw_html, real_url = fetch_article_data(url, summary)
                ai_calls_this_run += 1
                rewritten = rewrite_with_gemini(client, title, full_text, entry_source, cat)

                if not rewritten:
                    time.sleep(SLEEP_BETWEEN_CALLS)
                    continue

                if not rewritten.is_relevant:
                    print(f"[{cat}] رد شد (خارج از معیار فیلم‌نامه/اقتباس یا قالب مجاز): {title}")
                    history["rejected_hashes"].append(get_hash(f"{cat}:{url}"))
                    save_history(history)
                    time.sleep(SLEEP_BETWEEN_CALLS)
                    continue

                image_url = extract_image_url(entry, real_url, raw_html)
                if image_url:
                    print(f"تصویر یافت شد: {image_url}")
                image_data = download_image(image_url, real_url) if image_url else None

                sent_msg = publish_to_messenger(rewritten, entry_source, real_url, cat, image_data)
                sent_wp = publish_to_wordpress(rewritten, entry_source, real_url, cat)

                if sent_msg or sent_wp:
                    published_this_run += 1
                    daily_counts[cat] = daily_counts.get(cat, 0) + 1
                    if cat == "iran_script_adapt":
                        m_key = normalize_medium_key(rewritten.medium)
                        iran_mediums[m_key] = iran_mediums.get(m_key, 0) + 1
                    history["published_hashes"].append(get_hash(url))
                    if real_url != url:
                        history["published_hashes"].append(get_hash(real_url))
                    history["recent_titles"].append(title)
                    save_history(history)
                    print(f"[{cat} | {rewritten.medium} - {rewritten.format_type}] منتشر شد: {rewritten.headline}")
                else:
                    print("هشدار: ارسال به مقصد ناموفق بود.")

                time.sleep(SLEEP_BETWEEN_CALLS)

            if checked_ai == 0:
                print(
                    f"  └─ نتیجه {source_name}: رد پیش‌فیلتر={skipped_kw} | "
                    f"تکراری/قبلاً بررسی‌شده={skipped_dup} | قدیمی={skipped_old}"
                )

    print(
        f"پایان اجرا. منتشرشده در این نوبت: {published_this_run} | "
        f"وضعیت روزانه: {daily_counts} | تفکیک ایران: {iran_mediums}"
    )


if __name__ == "__main__":
    main()
