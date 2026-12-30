import calendar
import difflib
import hashlib
import html
import json
import os
import random
import re
import time
from datetime import date, datetime, timedelta, timezone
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

# قفل سخت‌گیرانه انتشار: فقط اخبار همان روز (به تقویم تهران)
STRICT_TODAY_ONLY = True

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

# کلیدواژه‌های پیش‌فیلتر موضوعی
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

# کلمات پرتکرار غیرتمایزبخش برای تشخیص دقیق هم‌موضوعی دو خبر از دو منبع مختلف
DEDUP_STOPWORDS = {
    "در", "به", "از", "با", "برای", "که", "را", "این", "آن", "یک", "شد", "شود",
    "می", "های", "هایش", "است", "بود", "کرد", "کند", "گفت", "تازه", "جدید",
    "خبر", "گزارش", "فیلم", "سریال", "سینما", "سینمایی", "تلویزیون", "تلویزیونی",
    "فیلمنامه", "اقتباس", "ایران", "ایرانی", "اثر", "آثار", "ساخت", "پخش", "آغاز",
    "برگزاری", "برگزار", "معرفی", "تولید", "نگارش", "نویسنده", "کارگردان",
    "the", "and", "for", "with", "from", "that", "this", "new", "film", "movie",
    "series", "script", "screenplay", "adaptation", "news",
}

JALALI_MONTHS = {
    "فروردین": 1, "اردیبهشت": 2, "خرداد": 3, "تیر": 4, "مرداد": 5, "شهریور": 6,
    "مهر": 7, "آبان": 8, "آذر": 9, "دی": 10, "بهمن": 11, "اسفند": 12,
}
JALALI_MONTH_NAMES = [
    "", "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
]


def google_news_rss(query: str, hl: str, gl: str, ceid: str, when: str = "1d") -> str:
    full_query = f"{query} when:{when}" if when else query
    return f"https://news.google.com/rss/search?q={quote(full_query)}&hl={hl}&gl={gl}&ceid={ceid}"


RSS_FEEDS = [
    # ==========================================================
    # ۷۰ درصد: فیلم‌نامه و اقتباس در ایران
    # اولویت ۱: تلویزیون (medium="tv")
    # ==========================================================
    {
        "name": "پایگاه خبری هفت راه",
        "url": "https://haftrah.ir/",
        "type": "html_archive",
        "try_wp_feed": True,
        "link_pattern": r"haftrah\.ir/(?!category/|tag/|author/|page/|about|contact|wp-)[^/?#]{4,}",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "کانال بله رویا نیوز (@rooya_news)",
        "type": "messenger_channel",
        "handle": "rooya_news",
        "platforms": ["bale"],
        "url": "https://ble.ir/rooya_news",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "کانال صداوسیما آنلاین (@iribonline)",
        "type": "messenger_channel",
        "handle": "iribonline",
        "platforms": ["telegram", "eitaa"],
        "url": "https://t.me/s/iribonline",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "کانال رها پرس (@RahaPressIr)",
        "type": "messenger_channel",
        "handle": "RahaPressIr",
        "platforms": ["telegram", "eitaa"],
        "url": "https://t.me/s/RahaPressIr",
        "category": "iran_script_adapt",
        "medium": "tv",
        "priority": 1,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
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
            "fa", "IR", "IR:fa", when="1d",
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
            "fa", "IR", "IR:fa", when="1d",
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
        "name": "کانال چارسوی فرهنگ (@charsoofarhang)",
        "type": "messenger_channel",
        "handle": "charsoofarhang",
        "platforms": ["telegram", "eitaa"],
        "url": "https://t.me/s/charsoofarhang",
        "category": "iran_script_adapt",
        "medium": "cinema",
        "priority": 2,
        "require_keywords": FA_CINEMA_KEYWORDS,
    },
    {
        "name": "کانال شیرازه (@shirazeh_ir)",
        "type": "messenger_channel",
        "handle": "shirazeh_ir",
        "platforms": ["telegram", "eitaa"],
        "url": "https://t.me/s/shirazeh_ir",
        "category": "iran_script_adapt",
        "medium": "cinema",
        "priority": 2,
        "require_keywords": FA_BOOK_ADAPT_KEYWORDS,
    },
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
            "fa", "IR", "IR:fa", when="1d",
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
            "fa", "IR", "IR:fa", when="1d",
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
            "fa", "IR", "IR:fa", when="1d",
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
            "ar", "EG", "EG:ar", when="1d",
        ),
        "category": "islamic_script_adapt",
        "priority": 1,
    },
    {
        "name": "اخبار فیلم‌نامه و اقتباس آفریقا (انگلیسی)",
        "url": google_news_rss(
            'screenplay OR screenwriter OR adaptation Africa OR Egyptian OR Moroccan OR Tunisian OR Nollywood film OR series',
            "en", "US", "US:en", when="1d",
        ),
        "category": "islamic_script_adapt",
        "priority": 1,
    },
    {
        "name": "اخبار سینمای افغانستان و تاجیکستان (فارسی)",
        "url": google_news_rss(
            'فیلمنامه OR فیلم‌نامه OR اقتباس OR سریال افغانستان OR تاجیکستان',
            "fa", "IR", "IR:fa", when="1d",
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
            "tr", "TR", "TR:tr", when="1d",
        ),
        "category": "islamic_script_adapt",
        "priority": 2,
    },
    {
        "name": "رسانه‌های خلیج فارس",
        "url": google_news_rss(
            'سيناريو السعودية OR الإمارات OR قطر OR "البحر الأحمر السينمائي"',
            "ar", "AE", "AE:ar", when="1d",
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
            "en", "US", "US:en", when="1d",
        ),
        "category": "world_script_adapt",
        "priority": 1,
    },
]

HISTORY_FILE = Path("history.json")
MAX_POSTS_PER_RUN = 1
SIMILARITY_THRESHOLD = 0.55
SLEEP_BETWEEN_CALLS = 6
MODEL_NAME = "gemini-3.5-flash-lite"
TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept-Language": "fa,en-US;q=0.9,en;q=0.8",
}


# --- ساختار خروجی هوش مصنوعی (مجهز به کشور اثر و شرح جهان و خط داستان) ---
class NewsOutput(BaseModel):
    is_relevant: bool
    is_duplicate_story: bool  # اگر رویداد/خبر قبلاً از منبع دیگری منتشر شده باشد True
    country: str              # نام دقیق کشور مرتبط با تولید اثر یا رویداد به فارسی (مثلاً: آمریکا، مصر، ترکیه، ایران)
    medium: str               # یکی از: تلویزیون، سینما، وی‌او‌دی، سایر
    format_type: str          # یکی از: سریال، سینمایی، تله‌فیلم، فیلم کوتاه، انیمیشن، مستند اقتباسی، فیلم‌نامه
    headline: str
    lead: str
    body: str
    story_world: str          # شرح روشن و ملموس جهان داستان و خط اصلی قصه در ۱ تا ۲ جمله (برای اخبار بدون اثر مشخص: رشته خالی)
    tags: list[str]


def is_google_news_url(url: str) -> bool:
    return "news.google.com" in (url or "")


# --- تبدیل تاریخ میلادی به شمسی برای راستی‌آزمایی اخبار روز ---
def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        (365 * gy)
        + ((gy2 + 3) // 4)
        - ((gy2 + 99) // 100)
        + ((gy2 + 399) // 400)
        - 80
        + gd
        + g_d_m[gm - 1]
    )
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + (days // 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + ((days - 186) // 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def normalize_digits(text: str) -> str:
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return (text or "").translate(trans)


def normalize_text_for_dedup(text: str) -> str:
    s = normalize_digits(text or "").lower()
    s = s.replace("ي", "ی").replace("ك", "ک").replace("ة", "ه").replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    s = s.replace("\u200c", " ")
    s = re.sub(r"[^\w\s\u0600-\u06FF]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def extract_significant_tokens(text: str) -> set[str]:
    norm = normalize_text_for_dedup(text)
    tokens = set()
    for tok in norm.split():
        if len(tok) >= 3 and tok not in DEDUP_STOPWORDS and not tok.isdigit():
            tokens.add(tok)
    return tokens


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
            "recent_stories": [],
            "daily_counts": default_daily,
        }

    with HISTORY_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)

    data.setdefault("published_hashes", [])
    data.setdefault("rejected_hashes", [])
    data.setdefault("recent_titles", [])
    data.setdefault("recent_stories", [])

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
    history["rejected_hashes"] = history["rejected_hashes"][-2000:]
    history["recent_titles"] = history["recent_titles"][-250:]
    history["recent_stories"] = history["recent_stories"][-80:]
    with HISTORY_FILE.open("w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def get_hash(value: str) -> str:
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()


def is_similar_to_recent_stories(candidate_title: str, candidate_text: str, history: dict) -> bool:
    """بررسی شباهت متنی و هم‌پوشانی کلیدواژه‌ها با خبرهای منتشرشده اخیر (حتی از منابع متفاوت)."""
    norm_title = normalize_text_for_dedup(candidate_title)
    cand_tokens = extract_significant_tokens(f"{candidate_title} {candidate_text[:300]}")

    for prev_title in history.get("recent_titles", []):
        norm_prev = normalize_text_for_dedup(prev_title)
        if not norm_prev:
            continue
        if difflib.SequenceMatcher(None, norm_title, norm_prev).ratio() >= SIMILARITY_THRESHOLD:
            return True
        prev_tokens = extract_significant_tokens(prev_title)
        if len(cand_tokens) >= 3 and len(prev_tokens) >= 3:
            shared = cand_tokens & prev_tokens
            overlap = len(shared) / min(len(cand_tokens), len(prev_tokens))
            if len(shared) >= 3 and overlap >= 0.55:
                return True

    for story in history.get("recent_stories", []):
        prev_headline = story.get("headline", "")
        prev_lead = story.get("lead", "")
        prev_raw = story.get("raw_title", "")

        for ref_title in (prev_headline, prev_raw):
            norm_ref = normalize_text_for_dedup(ref_title)
            if norm_ref and difflib.SequenceMatcher(None, norm_title, norm_ref).ratio() >= SIMILARITY_THRESHOLD:
                return True

        story_tokens = extract_significant_tokens(f"{prev_headline} {prev_lead} {prev_raw}")
        if len(cand_tokens) >= 3 and len(story_tokens) >= 3:
            shared = cand_tokens & story_tokens
            overlap = len(shared) / min(len(cand_tokens), len(story_tokens))
            if len(shared) >= 4 or (len(shared) >= 3 and overlap >= 0.50):
                return True

    return False


def is_duplicate(url: str, title: str, summary: str, category: str, history: dict) -> bool:
    if get_hash(url) in history["published_hashes"]:
        return True
    if get_hash(f"{category}:{url}") in history["rejected_hashes"]:
        return True
    return is_similar_to_recent_stories(title, clean_html_text(summary), history)


def normalize_medium_key(medium_text: str) -> str:
    txt = (medium_text or "").strip().lower()
    if any(k in txt for k in ("تلویزیون", "صداوسیما", "سیما", "tv")):
        return "tv"
    if any(k in txt for k in ("سینما", "cinema")):
        return "cinema"
    if any(k in txt for k in ("وی‌او‌دی", "وی او دی", "نمایش خانگی", "پلتفرم", "vod")):
        return "vod"
    return "other"


# --- بررسی سخت‌گیرانه تاریخ انتشار (فقط اخبار همان روز به تقویم تهران) ---
def get_entry_datetime(entry) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)
    except Exception:
        return None


def is_published_today_tehran(dt_utc: datetime, tehran_now: datetime) -> bool:
    dt_tehran = dt_utc.astimezone(TEHRAN_TZ)
    if STRICT_TODAY_ONLY:
        return dt_tehran.date() == tehran_now.date()
    return (tehran_now - dt_tehran).total_seconds() <= 24 * 3600


def parse_iso_datetime(raw_val: str) -> datetime | None:
    val = normalize_digits((raw_val or "").strip())
    if not val:
        return None
    m = re.search(
        r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:?\d{2})?)?",
        val,
    )
    if not m:
        return None
    try:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if year < 2000 or year > 2100:
            return None
        hour = int(m.group(4)) if m.group(4) else 12
        minute = int(m.group(5)) if m.group(5) else 0
        second = int(m.group(6)) if m.group(6) else 0
        tz_str = m.group(7)
        if tz_str == "Z":
            tzinfo = timezone.utc
        elif tz_str:
            tz_clean = tz_str.replace(":", "")
            sign = 1 if tz_clean[0] == "+" else -1
            tz_h = int(tz_clean[1:3])
            tz_m = int(tz_clean[3:5]) if len(tz_clean) >= 5 else 0
            tzinfo = timezone(timedelta(hours=sign * tz_h, minutes=sign * tz_m))
        else:
            tzinfo = TEHRAN_TZ
        return datetime(year, month, day, hour, minute, second, tzinfo=tzinfo).astimezone(timezone.utc)
    except Exception:
        return None


def parse_unix_timestamp(raw_val) -> datetime | None:
    try:
        ts = float(raw_val)
    except (TypeError, ValueError):
        return None
    if ts > 1e12:
        ts /= 1000.0
    if 1_577_836_800 <= ts <= 2_524_608_000:
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    return None


def extract_html_publish_status(raw_html: str, tehran_now: datetime) -> bool | None:
    """
    بررسی تاریخ واقعی انتشار داخل HTML صفحه خبر.
    خروجی:
      True  -> قطعاً متعلق به امروز است
      False -> قطعاً متعلق به روز/هفته‌های قبل است
      None  -> تاریخ مشخصی در HTML یافت نشد
    """
    if not raw_html:
        return None

    meta_patterns = [
        r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']article:published_time["\']',
        r'<meta[^>]+name=["\'](?:pubdate|publish_date|publish-date|DC\.date\.issued)["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+itemprop=["\']datePublished["\'][^>]+content=["\']([^"\']+)["\']',
        r'"datePublished"\s*:\s*"([^"]+)"',
        r'<time\b[^>]*datetime=["\']([^"\']+)["\']',
    ]
    for pattern in meta_patterns:
        match = re.search(pattern, raw_html, re.IGNORECASE)
        if match:
            dt_utc = parse_iso_datetime(html.unescape(match.group(1)))
            if dt_utc:
                return is_published_today_tehran(dt_utc, tehran_now)

    jy_now, jm_now, jd_now = gregorian_to_jalali(tehran_now.year, tehran_now.month, tehran_now.day)
    date_snippets = re.findall(
        r'<(?:time|span|div|p)\b[^>]*(?:date|time|publish|meta)[^>]*>(.*?)</(?:time|span|div|p)>',
        raw_html,
        re.IGNORECASE | re.DOTALL,
    )
    for snippet in date_snippets[:10]:
        clean = normalize_digits(clean_html_text(snippet))
        m_num = re.search(r"(14\d{2})[/\-](\d{1,2})[/\-](\d{1,2})", clean)
        if m_num:
            return (int(m_num.group(1)), int(m_num.group(2)), int(m_num.group(3))) == (jy_now, jm_now, jd_now)
        m_txt = re.search(
            r"(\d{1,2})\s+(فروردین|اردیبهشت|خرداد|تیر|مرداد|شهریور|مهر|آبان|آذر|دی|بهمن|اسفند)\s+(14\d{2})",
            clean,
        )
        if m_txt:
            d_val = int(m_txt.group(1))
            m_val = JALALI_MONTHS[m_txt.group(2)]
            y_val = int(m_txt.group(3))
            return (y_val, m_val, d_val) == (jy_now, jm_now, jd_now)

    return None


def passes_keyword_prefilter(title: str, summary: str, keywords: list[str] | None) -> bool:
    if not keywords:
        return True
    haystack = f"{title} {clean_html_text(summary)}".lower()
    return any(kw.lower() in haystack for kw in keywords)


def sort_direct_first(group: list[dict]) -> list[dict]:
    """قرار دادن کانال‌ها، فیدهای مستقیم و آرشیوها پیش از فیدهای گوگل‌نیوز برای کاهش فشار 429."""
    direct = [f for f in group if not is_google_news_url(f.get("url", ""))]
    gnews = [f for f in group if is_google_news_url(f.get("url", ""))]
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


# --- استخراج پست‌های کانال عمومی تلگرام (t.me/s)، ایتا (eitaa.com) و بله (ble.ir) ---
def extract_balanced_div(html_chunk: str, class_keyword: str) -> str:
    m = re.search(
        rf'<div\b[^>]*class=["\'][^"\']*{re.escape(class_keyword)}[^"\']*["\'][^>]*>',
        html_chunk,
        re.IGNORECASE,
    )
    if not m:
        return ""
    start = m.end()
    depth = 1
    for tag_m in re.finditer(r"<(/?)div\b[^>]*>", html_chunk[start:], re.IGNORECASE):
        if tag_m.group(1) == "/":
            depth -= 1
            if depth == 0:
                return html_chunk[start : start + tag_m.start()]
        else:
            depth += 1
    return ""


def parse_channel_messages(raw_html: str, base_url: str, source_name: str, platform: str) -> list[dict]:
    entries: list[dict] = []
    matches = list(re.finditer(r'data-post=["\']([^"\']+/\d+)["\']', raw_html, re.IGNORECASE))
    if not matches:
        return entries

    for idx, match in enumerate(matches):
        post_id = match.group(1).strip()
        block_start = match.start()
        block_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw_html)
        block = raw_html[block_start:block_end]

        text_html = extract_balanced_div(block, "widget_message_text")
        if not text_html:
            continue

        text_with_nl = re.sub(r"<br\s*/?>|</p>", "\n", text_html, flags=re.IGNORECASE)
        text_with_nl = re.sub(r"<[^>]+>", " ", text_with_nl)
        text_with_nl = html.unescape(text_with_nl)
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in text_with_nl.splitlines()]
        lines = [ln for ln in lines if ln]
        full_text = "\n".join(lines).strip()
        if len(full_text) < 50:
            continue

        title_candidates = [ln for ln in lines if not ln.startswith(("#", "@", "http"))]
        title = (title_candidates[0] if title_candidates else lines[0])[:160]

        if platform == "telegram":
            post_url = f"https://t.me/{post_id}"
        elif platform == "eitaa":
            post_url = f"https://eitaa.com/{post_id}"
        else:
            post_url = f"https://ble.ir/{post_id}"

        published_parsed = None
        dt_match = re.search(r'<time\b[^>]*datetime=["\']([^"\']+)["\']', block, re.IGNORECASE)
        if dt_match:
            try:
                dt_obj = datetime.fromisoformat(dt_match.group(1).strip().replace("Z", "+00:00"))
                if dt_obj.tzinfo is None:
                    dt_obj = dt_obj.replace(tzinfo=timezone.utc)
                published_parsed = dt_obj.astimezone(timezone.utc).utctimetuple()
            except Exception:
                published_parsed = None

        media_content: list[dict] = []
        photo_match = re.search(
            r'widget_message_photo_wrap[^>]*style=["\'][^"\']*background-image\s*:\s*url\((["\']?)([^)"\']+)\1\)',
            block,
            re.IGNORECASE,
        )
        if photo_match:
            img_url = urljoin(base_url, html.unescape(photo_match.group(2).strip()))
            if is_valid_image_url(img_url):
                media_content.append({"url": img_url})
        else:
            for img_m in re.finditer(r'<img\b([^>]*?)src=["\']([^"\']+)["\']([^>]*)>', block, re.IGNORECASE):
                tag_attrs = f"{img_m.group(1)} {img_m.group(3)}".lower()
                if any(skip in tag_attrs for skip in ("emoji", "sticker", "avatar", "user_photo")):
                    continue
                img_url = urljoin(base_url, html.unescape(img_m.group(2).strip()))
                if is_valid_image_url(img_url):
                    media_content.append({"url": img_url})
                    break

        entry_obj = {
            "link": post_url,
            "title": title,
            "summary": full_text[:3500],
            "source": {"title": source_name},
            "media_content": media_content,
        }
        if published_parsed:
            entry_obj["published_parsed"] = published_parsed
        entries.append(entry_obj)

    entries.reverse()
    return entries


def extract_bale_json_messages(node, handle: str, source_name: str, found: list[dict], seen_ids: set[str]) -> None:
    """جستجوی بازگشتی برای استخراج پیام‌های کانال از داده‌های JSON جاسازی‌شده در صفحه ble.ir."""
    if isinstance(node, list):
        for item in node:
            extract_bale_json_messages(item, handle, source_name, found, seen_ids)
        return
    if not isinstance(node, dict):
        return

    text_val = ""
    for key in ("text", "caption", "message", "body", "content"):
        val = node.get(key)
        if isinstance(val, str) and len(val.strip()) >= 50:
            text_val = val.strip()
            break
        if isinstance(val, dict):
            nested = val.get("text") or val.get("caption")
            if isinstance(nested, str) and len(nested.strip()) >= 50:
                text_val = nested.strip()
                break

    if text_val:
        raw_id = node.get("id") or node.get("message_id") or node.get("rid") or node.get("randomId") or ""
        id_str = str(raw_id).strip()
        dedup_key = id_str or get_hash(text_val[:120])
        if dedup_key not in seen_ids:
            seen_ids.add(dedup_key)
            lines = [re.sub(r"\s+", " ", ln).strip() for ln in text_val.splitlines()]
            lines = [ln for ln in lines if ln]
            if lines:
                title_candidates = [ln for ln in lines if not ln.startswith(("#", "@", "http"))]
                title = (title_candidates[0] if title_candidates else lines[0])[:160]
                post_url = f"https://ble.ir/{handle}/{id_str}" if id_str.isdigit() else f"https://ble.ir/{handle}#{dedup_key[:12]}"

                dt_utc = None
                for dkey in ("date", "created_at", "createdAt", "timestamp", "time", "sent_at"):
                    dval = node.get(dkey)
                    if dval is None:
                        continue
                    dt_utc = parse_unix_timestamp(dval) or (parse_iso_datetime(dval) if isinstance(dval, str) else None)
                    if dt_utc:
                        break

                media_content: list[dict] = []
                for mkey in ("image", "photo", "thumbnail", "fileUrl", "url"):
                    mval = node.get(mkey)
                    if isinstance(mval, str) and mval.startswith("http") and is_valid_image_url(mval):
                        media_content.append({"url": mval})
                        break

                entry_obj = {
                    "link": post_url,
                    "title": title,
                    "summary": "\n".join(lines)[:3500],
                    "source": {"title": source_name},
                    "media_content": media_content,
                }
                if dt_utc:
                    entry_obj["published_parsed"] = dt_utc.utctimetuple()
                found.append(entry_obj)

    for v in node.values():
        if isinstance(v, (dict, list)):
            extract_bale_json_messages(v, handle, source_name, found, seen_ids)


def parse_bale_messages(raw_html: str, base_url: str, handle: str, source_name: str) -> list[dict]:
    # روش ۱: اگر ساختار مشابه ویجت‌های data-post باشد
    entries = parse_channel_messages(raw_html, base_url, source_name, "bale")
    if entries:
        return entries

    # روش ۲: استخراج از __NEXT_DATA__ یا JSONهای جاسازی‌شده در صفحه ble.ir
    seen_ids: set[str] = set()
    next_match = re.search(
        r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        raw_html,
        re.IGNORECASE | re.DOTALL,
    )
    if next_match:
        try:
            payload = json.loads(html.unescape(next_match.group(1).strip()))
            extract_bale_json_messages(payload, handle, source_name, entries, seen_ids)
        except Exception as exc:
            print(f"خطا در پردازش __NEXT_DATA__ کانال بله ({handle}): {exc}")

    if not entries:
        has_next = bool(next_match)
        has_app_root = bool(re.search(r'id=["\'](?:root|__next|app)["\']', raw_html, re.IGNORECASE))
        print(
            f"عیب‌یابی کانال بله {source_name}: طول HTML={len(raw_html)} | "
            f"NEXT_DATA={has_next} | SPA={has_app_root} (ممکن است صفحه بله برای نمایش پست‌ها نیازمند رندر جاوااسکریپت/Playwright باشد)"
        )
    return entries


def fetch_channel_entries(feed_info: dict) -> list:
    source_name = feed_info["name"]
    handle = feed_info["handle"].lstrip("@").strip()
    platforms = feed_info.get("platforms") or ["telegram", "eitaa"]

    for platform in platforms:
        if platform == "telegram":
            url = f"https://t.me/s/{handle}"
        elif platform == "eitaa":
            url = f"https://eitaa.com/{handle}"
        elif platform == "bale":
            url = f"https://ble.ir/{handle}"
        else:
            continue

        try:
            resp = safe_get(url, timeout=18)
            if not resp.ok:
                print(f"کانال {source_name} روی {platform} در دسترس نبود (کد {resp.status_code}).")
                continue
            if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
                resp.encoding = resp.apparent_encoding or "utf-8"

            if platform == "bale":
                entries = parse_bale_messages(resp.text, resp.url or url, handle, source_name)
            else:
                entries = parse_channel_messages(resp.text, resp.url or url, source_name, platform)

            print(f"کانال {source_name} ({platform}): {len(entries)} پست دریافت شد.")
            if entries:
                return entries
        except Exception as exc:
            print(f"خطا در خواندن کانال {source_name} روی {platform}: {exc}")

    return []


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


# --- خواندن فید (RSS، کانال پیام‌رسان یا آرشیو HTML) با مدار قطع‌کن 429 گوگل‌نیوز ---
def fetch_feed_entries(feed_info: dict) -> list:
    global GOOGLE_NEWS_BLOCKED
    source_name = feed_info["name"]
    feed_type = feed_info.get("type", "rss")

    if feed_type == "messenger_channel":
        return fetch_channel_entries(feed_info)

    url = feed_info.get("url", "")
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
        when = feed_info.get("fallback_when", "1d")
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

    if is_google_news_url(real_url) or any(host in real_url for host in ("t.me/", "eitaa.com/", "ble.ir/")):
        return clean_fallback[:3500], "", real_url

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


# --- فیلتر سخت‌گیرانه، ضدتکرار معنایی بین منابع و بازنویسی با Gemini API ---
def format_recent_stories_for_prompt(history: dict) -> str:
    stories = history.get("recent_stories", [])[-35:]
    if not stories:
        titles = history.get("recent_titles", [])[-25:]
        if not titles:
            return "هنوز خبری منتشر نشده است."
        return "\n".join(f"- {t}" for t in titles)

    lines = []
    for st in stories:
        headline = st.get("headline") or st.get("raw_title") or ""
        lead = st.get("lead") or ""
        if headline:
            lines.append(f"- {headline} ({lead[:110]})" if lead else f"- {headline}")
    return "\n".join(lines) if lines else "هنوز خبری منتشر نشده است."


def rewrite_with_gemini(
    client: genai.Client,
    title: str,
    content: str,
    source_name: str,
    category: str,
    tehran_now: datetime,
    history: dict,
) -> NewsOutput | None:
    geo_rule = CATEGORY_META[category]["geo_rule"]
    jy, jm, jd = gregorian_to_jalali(tehran_now.year, tehran_now.month, tehran_now.day)
    today_label = f"{jd} {JALALI_MONTH_NAMES[jm]} {jy} (معادل {tehran_now.strftime('%Y-%m-%d')})"
    recent_block = format_recent_stories_for_prompt(history)

    prompt = f"""
شما سردبیر یک رسانه کاملاً تخصصی فارسی‌زبان با محوریت انحصاری «فیلم‌نامه و اقتباس» هستید.
تاریخ امروز: {today_label}

مطلب زیر را از منبع «{source_name}» با دقت بسیار بالا ارزیابی کنید.

شروط الزامی پذیرش (اگر حتی یک شرط برقرار نبود، حتماً is_relevant را false بگذارید):
1. ضدتکرار معنایی میان منابع مختلف (بسیار مهم):
   فهرست خبرهایی که اخیراً در کانال منتشر شده این است:
{recent_block}
   - اگر مطلب فعلی (حتی از یک رسانه یا زبان کاملاً متفاوت و با تیتر متفاوت) درباره همان رویداد، همان دوره یا کارگاه فیلم‌نامه‌نویسی، همان فراخوان، همان سریال/فیلم یا همان مصاحبه‌ای است که در فهرست بالا آمده، حتماً `is_duplicate_story` را `true` و `is_relevant` را `false` بگذار.
2. به‌روز بودن خبر (فقط خبر امروز):
   - اگر در متن خبر مشخص است که این خبر، فراخوان، مهلت ثبت‌نام یا دوره آموزشی مربوط به روزها یا هفته‌های گذشته است و امروز اتفاق نیفتاده، حتماً `is_relevant` را `false` بگذار.
3. محوریت موضوع: مطلب باید مستقیماً درباره «فیلم‌نامه» (نگارش، بازنویسی، ساختار دراماتیک، اتاق نویسندگان، فروش یا فراخوان فیلم‌نامه، جایزه فیلم‌نامه، گفت‌وگوی تخصصی فیلم‌نامه‌نویس) یا «اقتباس» (تبدیل کتاب، رمان، داستان کوتاه، نمایشنامه، کمیک/وب‌تون یا روایت واقعی/مستند به اثر نمایشی) باشد.
   - اخبار عمومی سینما یا کتاب (صرفاً رونمایی کتاب بدون بحث اقتباس، انتخاب بازیگر، اکران، فروش گیشه، تیزر، حواشی شخصی، جایزه غیرمرتبط با فیلم‌نامه، تجهیزات دوربین/نور، تبلیغات و رپورتاژ) را قطعاً رد کن و هرگز به اجبار یک خبر غیرمرتبط را در تیتر به فیلم‌نامه ربط نده.
4. قالب‌های مجاز (فقط آثار داستانی):
   - سریال، تله‌فیلم، فیلم سینمایی، فیلم کوتاه و انیمیشن (پویانمایی).
   - قانون مستند: اخبار معمولی فیلم مستند را رد کن! خبر مربوط به «مستند» فقط و فقط زمانی مجاز است که مستقیماً به حوزه «اقتباس» مرتبط باشد.
5. مرز جغرافیایی این دسته:
   - {geo_rule}

قوانین نگارش فارسی و فیلدهای الزامی (مناسب برای کپشن عکس کانال):
1. فیلد `country` (الزامی): نام دقیق کشور اصلی تولیدکننده اثر یا محل وقوع رویداد را به فارسی بنویس (مثلاً «آمریکا»، «بریتانیا»، «مصر»، «ترکیه»، «کره جنوبی»، «ایران»، یا در تولید مشترک مثلاً «آمریکا و کانادا»). دقت کن: معیار، کشورِ خودِ اثر/رویداد است نه کشورِ سایت بازنشرکننده (مثلاً برای فیلم «تل‌ماسه» حتی اگر منبع روزنامه Dawn پاکستان باشد، کشور اثر «آمریکا» است).
2. فیلد `story_world` (جهان و خط داستان — بسیار مهم):
   - اگر خبر درباره یک فیلم، سریال، انیمیشن، فیلم کوتاه یا کتابِ در حال اقتباس است، در ۱ تا ۲ جمله کوتاه، دقیق و تصویری (حداکثر ۲۲۰ کاراکتر) توضیح بده: «قصه دقیقاً درباره چیست، شخصیت یا کشمکش اصلی کیست و جهانِ داستان (زمان، مکان و اتمسفر/ژانر) چگونه است؟»
   - برای آثار یا رمان‌های شناخته‌شده (مانند تل‌ماسه، هری پاتر، رمان‌های کلاسیک و...) حتی اگر در متن کوتاه خبر خلاصه داستان نیامده بود، حتماً از دانش قطعی و معتبر درباره هسته داستان و جهان همان اثر استفاده کن تا مخاطب بداند ماجرا درباره چیست.
   - برای آثار جدیدی که در متن خبر توضیحی درباره قصه‌شان آمده، دقیقاً همان خط داستان را روشن و ملموس بنویس و هرگز به جملات مبهم و کلیشه‌ای مثل «پیرنگ پیچیده» یا «داستان جذاب» اکتفا نکن.
   - فقط اگر خبر درباره یک اثر داستانی مشخص نیست (مثلاً صرفاً خبر فراخوان، کارگاه فیلم‌نامه‌نویسی یا مصاحبه تئوریک عمومی است)، این فیلد را کاملاً خالی (`""`) بگذار.
3. اگر متن منبع انگلیسی، عربی یا ترکی استانبولی بود، به فارسی روان، دقیق و تخصصی ترجمه و بازنویسی کن و از هیچ حرف روسی/سیریلیک یا کاراکتر ترکی در کلمات فارسی استفاده نکن.
4. اگر متن منبع فارسی بود، بدون کپی‌برداری عینی جملات، حرفه‌ای و منسجم بازنویسی کن. نام آثار خارجی را در پرانتز به زبان اصلی/انگلیسی بیاور.
5. فیلد `medium` را دقیقاً یکی از این ۴ مقدار بگذار: «تلویزیون»، «سینما»، «وی‌او‌دی» یا «سایر».
6. فیلد `format_type` را دقیقاً یکی از این مقادیر بگذار: «سریال»، «سینمایی»، «تله‌فیلم»، «فیلم کوتاه»، «انیمیشن»، «مستند اقتباسی» یا «فیلم‌نامه».
7. تیتر (`headline`) کوتاه و تخصصی، لید (`lead`) خلاصه جذاب در ۱ جمله، و بدنه خبر (`body`) در ۱ پاراگراف کوتاه و متمرکز بر اصل خبر (حداکثر ۳۱۰ کاراکتر) باشد و تکرارِ `story_world` نباشد.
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
                    temperature=0.25,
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


# --- ساخت هدر (با نام دقیق کشور) و متن پیام با رعایت سقف ۱۰۰۰ کاراکتر برای کپشن عکس ---
def clean_country_label(country: str) -> str:
    val = (country or "").strip()
    if not val or val in ("نامشخص", "ندارد", "جهان", "کشورهای اسلامی", "-", "none", "unknown"):
        return ""
    return val[:40]


def clean_story_world(story_world: str) -> str:
    val = re.sub(r"\s+", " ", (story_world or "")).strip()
    if len(val) < 15 or val in ("ندارد", "نامشخص", "-", "none"):
        return ""
    return val


def build_header_line(category: str, news: NewsOutput) -> str:
    badge = CATEGORY_META[category]["badge"]
    country_label = clean_country_label(news.country)
    medium_label = news.medium.strip()
    format_label = news.format_type.strip()

    if category == "iran_script_adapt":
        if medium_label in ("تلویزیون", "سینما", "وی‌او‌دی"):
            if medium_label == "سینما" and format_label == "سینمایی":
                return f"{badge} | سینمایی"
            return f"{badge} | {medium_label} - {format_label}" if format_label else f"{badge} | {medium_label}"
        return f"{badge} | {format_label}" if format_label else badge

    geo_badge = f"{badge} ({country_label})" if country_label else badge
    return f"{geo_badge} | {format_label}" if format_label else geo_badge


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
    story_text = clean_story_world(news.story_world)

    def render(body_val: str, story_val: str) -> tuple[str, int]:
        if is_bale:
            story_block = f"\n\n🎬 جهان و خط داستان: {story_val}" if story_val else ""
            link_line = f"🔗 {source_url}\n" if len(source_url) <= 120 else ""
            msg = (
                f"{header_line}\n\n"
                f"📰 {news.headline}\n\n"
                f"{news.lead}\n\n"
                f"{body_val}"
                f"{story_block}\n\n"
                f"📌 منبع: {source_name}\n"
                f"{link_line}\n"
                f"{tags_text}"
            )
            return msg, len(msg)

        story_block = (
            f"\n\n<b>🎬 جهان و خط داستان:</b> {html.escape(story_val)}"
            if story_val
            else ""
        )
        msg = (
            f"<b>{html.escape(header_line)}</b>\n\n"
            f"<b>{html.escape(news.headline)}</b>\n\n"
            f"<i>{html.escape(news.lead)}</i>\n\n"
            f"{html.escape(body_val)}"
            f"{story_block}\n\n"
            f"📌 منبع: <a href=\"{html.escape(source_url)}\">{html.escape(source_name)}</a>\n\n"
            f"{html.escape(tags_text)}"
        )
        return msg, len(re.sub(r"<[^>]+>", "", msg))

    msg, plain_len = render(body_text, story_text)
    if max_plain_len and plain_len > max_plain_len:
        excess = plain_len - max_plain_len + 4
        if len(body_text) > excess + 60:
            trimmed_body = body_text[:-excess].rsplit(" ", 1)[0].rstrip("،؛:. ") + "..."
            msg, plain_len = render(trimmed_body, story_text)
        elif story_text and len(story_text) > excess + 60:
            trimmed_story = story_text[:-excess].rsplit(" ", 1)[0].rstrip("،؛:. ") + "..."
            msg, plain_len = render(body_text, trimmed_story)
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
    story_text = clean_story_world(news.story_world)
    story_html = f"<p><strong>جهان و خط داستان:</strong> {html.escape(story_text)}</p>" if story_text else ""
    html_content = (
        f"<p><em>{html.escape(header_line)}</em></p>"
        f"<p><strong>{html.escape(news.lead)}</strong></p>"
        f"{paragraphs}"
        f"{story_html}"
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
    jy, jm, jd = gregorian_to_jalali(tehran_now.year, tehran_now.month, tehran_now.day)

    print(
        f"زمان تهران: {tehran_now.strftime('%Y-%m-%d %H:%M')} ({jy}/{jm:02d}/{jd:02d}) | "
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

            scan_limit = 40 if feed_info.get("require_keywords") else 15
            skipped_old = 0
            skipped_kw = 0
            skipped_dup = 0
            checked_ai = 0

            for entry in entries[:scan_limit]:
                if published_this_run >= MAX_POSTS_PER_RUN or ai_calls_this_run >= max_ai_calls_per_run:
                    break
                if daily_counts.get(cat, 0) >= DAILY_QUOTAS[cat]:
                    break

                url = entry.get("link", "").strip()
                title = entry.get("title", "").strip()
                summary = entry.get("summary", "").strip()
                entry_source = entry.get("source", {}).get("title") or source_name

                if not url or not title:
                    continue

                feed_dt = get_entry_datetime(entry)
                if feed_dt is not None and not is_published_today_tehran(feed_dt, tehran_now):
                    skipped_old += 1
                    continue

                if not passes_keyword_prefilter(title, summary, feed_info.get("require_keywords")):
                    skipped_kw += 1
                    continue

                if is_duplicate(url, title, summary, cat, history):
                    skipped_dup += 1
                    continue

                full_text, raw_html, real_url = fetch_article_data(url, summary)
                if real_url != url and is_duplicate(real_url, title, full_text, cat, history):
                    skipped_dup += 1
                    continue

                html_today_status = extract_html_publish_status(raw_html, tehran_now)
                if html_today_status is False:
                    print(f"[{cat}] رد شد (تاریخ واقعی صفحه خبر مربوط به امروز نیست): {title}")
                    history["rejected_hashes"].append(get_hash(f"{cat}:{url}"))
                    save_history(history)
                    skipped_old += 1
                    continue

                if feed_dt is None and html_today_status is not True:
                    print(f"[{cat}] رد شد (تاریخ انتشار امروز قابل احراز نیست): {title}")
                    skipped_old += 1
                    continue

                checked_ai += 1
                print(f"[{cat}] در حال بررسی تخصصی: {title} ({entry_source})")
                ai_calls_this_run += 1
                rewritten = rewrite_with_gemini(
                    client, title, full_text, entry_source, cat, tehran_now, history
                )

                if not rewritten:
                    time.sleep(SLEEP_BETWEEN_CALLS)
                    continue

                if rewritten.is_duplicate_story:
                    print(f"[{cat}] رد شد (خبر تکراری از منبع دیگر): {title}")
                    history["rejected_hashes"].append(get_hash(f"{cat}:{url}"))
                    if real_url != url:
                        history["rejected_hashes"].append(get_hash(f"{cat}:{real_url}"))
                    save_history(history)
                    skipped_dup += 1
                    time.sleep(SLEEP_BETWEEN_CALLS)
                    continue

                if not rewritten.is_relevant:
                    print(f"[{cat}] رد شد (خارج از معیار فیلم‌نامه/اقتباس یا خبر قدیمی): {title}")
                    history["rejected_hashes"].append(get_hash(f"{cat}:{url}"))
                    if real_url != url:
                        history["rejected_hashes"].append(get_hash(f"{cat}:{real_url}"))
                    save_history(history)
                    time.sleep(SLEEP_BETWEEN_CALLS)
                    continue

                if is_similar_to_recent_stories(rewritten.headline, rewritten.lead, history):
                    print(f"[{cat}] رد شد (شباهت بالای خروجی بازنویسی‌شده با خبر اخیر): {rewritten.headline}")
                    history["rejected_hashes"].append(get_hash(f"{cat}:{url}"))
                    if real_url != url:
                        history["rejected_hashes"].append(get_hash(f"{cat}:{real_url}"))
                    save_history(history)
                    skipped_dup += 1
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
                    history["recent_stories"].append({
                        "date": tehran_now.strftime("%Y-%m-%d"),
                        "headline": rewritten.headline,
                        "lead": rewritten.lead,
                        "raw_title": title,
                    })
                    save_history(history)
                    print(
                        f"[{cat} | {rewritten.country} | {rewritten.medium} - {rewritten.format_type}] "
                        f"منتشر شد: {rewritten.headline}"
                    )
                else:
                    print("هشدار: ارسال به مقصد ناموفق بود.")

                time.sleep(SLEEP_BETWEEN_CALLS)

            if checked_ai == 0:
                print(
                    f"  └─ نتیجه {source_name}: رد پیش‌فیلتر={skipped_kw} | "
                    f"تکراری/قبلاً بررسی‌شده={skipped_dup} | قدیمی/بی‌تاریخ={skipped_old}"
                )

    print(
        f"پایان اجرا. منتشرشده در این نوبت: {published_this_run} | "
        f"وضعیت روزانه: {daily_counts} | تفکیک ایران: {iran_mediums}"
    )


if __name__ == "__main__":
    main()
