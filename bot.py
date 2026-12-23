#!/usr/bin/env python3
"""بوت راصد أخبار اقتصادية لمجلة الاقتصادية.

يجلب خلاصات RSS، يصنّف البعد الاقتصادي بقواعد عربية/إنجليزية،
يزيل التكرار بالرابط والعنوان المشابه (SQLite)، ويرسل لتيليغرام
أو يطبع في وضع dry-run. التوكن من متغير بيئة فقط.
"""
import argparse
import difflib
import hashlib
import html
import json
import logging
import os
import re
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("economic-news-bot")

BASE = Path(__file__).resolve().parent
SOURCES_FILE = BASE / "sources.json"
DB_FILE = BASE / "seen.db"
TIMEOUT = 15
USER_AGENT = "Mozilla/5.0 (compatible; AlkhatibEconomicMonitor/1.0)"

# قواعد التصنيف: (التصنيف، الوزن، كلمات)
RULES = [
    ("عملة وصرف", 3, ["سعر الصرف", "الليرة", "الدولار", "اليورو", "exchange rate", "currency", "dollar"]),
    ("طاقة", 3, ["النفط", "الغاز", "الكهرباء", "المحروقات", "الوقود", "oil", "gas prices", "energy"]),
    ("أسعار ومعيشة", 3, ["الأسعار", "التضخم", "الغلاء", "الخبز", "الرواتب", "الأجور", "المعاشات", "inflation", "prices rise"]),
    ("مصارف وتمويل", 3, ["المصرف المركزي", "البنك المركزي", "المصارف", "البنوك", "القروض", "الفائدة", "central bank", "interest rate"]),
    ("تجارة واستثمار", 2, ["الاستثمار", "المستثمرين", "الصادرات", "الواردات", "الجمارك", "المنافذ", "التجارة", "المناقصات", "مناقصة", "طلب عروض", "investment", "exports", "trade"]),
    ("موازنة وضرائب", 3, ["الموازنة", "الضرائب", "الرسوم", "المالية العامة", "budget", "tax"]),
    ("أسواق", 2, ["البورصة", "الأسهم", "سوق دمشق", "الذهب", "stocks", "gold prices", "markets"]),
    ("زراعة وصناعة", 2, ["القمح", "القطن", "المصانع", "الصناعة", "الزراعة", "المزارعين"]),
    ("إعمار وبنية تحتية", 2, ["إعادة الإعمار", "المشاريع", "المطار", "الموانئ", "الطرق", "الإسكان"]),
    ("عقوبات واقتصاد عام", 2, ["العقوبات", "الاقتصاد", "اقتصادي", "sanctions", "economy", "economic"]),
]
BREAKING = ["عاجل", "breaking", "urgent"]
# منشورات بروتوكولية صرفة من الجهات الرسمية تُستبعد رغم صلتها المؤسسية
PROTOCOL = ["تهنئة", "نهنئ", "يتقدم بأحر", "بأسمى آيات", "تعزية", "نعي", "ينعي",
            "ببالغ الحزن", "عيد ميلاد", "بمناسبة عيد", "ذكرى تأسيس", "حفل تكريم",
            "تكريم المتفوقين", "زيارة مجاملة", "وداع رسمي", "استقبال رسمي"]
SYRIA_TERMS = ["سوريا", "سوري", "دمشق", "حلب", "الليرة"]
# فلترة الصلة بسوريا (طلب محمد 2026-12-19، وشُدّدت 2026-12-23):
# خبر سوري فقط. الجهات الرسمية السورية official تمر كما هي بطبيعتها،
# وكل مصدر آخر محليًا غير رسمي أو خارجيًا لا يمر إلا بذكر صريح لسوريا
# أو مدنها أو معابرها. أخبار التأثير المتوقع (نفط/ذهب/عقوبات عالمية بلا
# ذكر سوريا) لم تعد تمر؛ محمد قال إنها تعقّد العملية ولا يحتاجها الآن.
# قائمة محافظة بعبارات مركبة، لا كلمات اقتصادية عامة: «الدولار» وحده
# لا يكفي (خبر دولار مصر لا يمر)، و«معبر» وحده لا يكفي (معابر فلسطين).
SYRIA_EXPLICIT = SYRIA_TERMS + [
    "حمص", "اللاذقية", "طرطوس", "إدلب", "درعا", "حماة", "دير الزور",
    "الرقة", "الحسكة", "القامشلي", "السويداء", "ريف دمشق", "القنيطرة",
    "باب الهوى", "معبر نصيب", "جديدة يابوس", "معبر البوكمال",
    "معبر كسب", "مرفأ اللاذقية", "ميناء طرطوس", "مطار دمشق",
    "قانون قيصر",
    # بالإنجليزية (طلب محمد 2026-12-23): المحافظات الـ14 كلها
    "syria", "syrian", "damascus", "rif dimashq",
    "damascus countryside", "aleppo", "homs", "hama", "latakia",
    "tartus", "tartous", "idlib", "raqqa", "deir ez-zor",
    "deir ezzor", "hasakah", "al-hasakah", "daraa", "sweida",
    "suwayda", "as-suwayda", "quneitra", "qamishli", "qamislo",
    # المعابر البرية والبحرية والجوية كلها (الاسم السوري والمقابل)
    "bab al-hawa", "bab al hawa", "cilvegozu", "bab al-salama",
    "bab al salama", "bab al-salam", "oncupinar", "kasab", "kessab",
    "yayladagi", "al-rai", "cobanbey", "jarablus", "jarabulus",
    "karkamis", "tal abyad", "tell abyad", "akcakale", "ras al-ayn",
    "ras al ain", "ceylanpinar", "nusaybin", "jdeidet yabous",
    "jdaidat yabous", "masnaa", "al-masnaa", "jousieh", "joussieh",
    "al-qaa", "dabousieh", "dabbousieh", "aboudieh", "arida",
    "al-arida", "jisr qamar", "talkalakh", "nasib", "nassib",
    "jaber crossing", "ramtha crossing", "al-bukamal", "abu kamal",
    "al-qaim", "al-yarubiyah", "al-yaroubia", "rabia crossing",
    "semalka", "simalka", "fishkhabur", "al-tanf", "latakia port",
    "tartus port", "tartous port", "baniyas port",
    "damascus international airport", "aleppo international airport",
    # الشخصيات الرسمية (الرئيس والحكومة الانتقالية وحاكم المركزي)
    "ahmed al-sharaa", "ahmad al-sharaa", "al-sharaa",
    "anas khattab", "murhaf abu qasra", "asaad al-shaibani",
    "al-shaibani", "mazhar al-wais", "mohammed abu al-khair shukri",
    "marwan al-halabi", "hind kabawat", "mohammed al-bashir",
    "mohammed yisr barnieh", "mohammad yasir barnieh", "barnieh",
    "mohammad nidal al-shaar", "nidal al-shaar", "musaab al-ali",
    "mohammed anjrani", "raed al-saleh", "abdul salam haykal",
    "abdulsalam haykal", "basel al-suweydan", "basel al-suwaidan",
    "mohammad tarkou", "mustafa abdul razzaq",
    "mohammed yassin saleh", "mohammad sameh hamedh",
    "mazen al-salhani", "mohammad skaf", "yaarub bader",
    "khaled zaarour", "khaled fawaz zaarour", "basel abdul hannan",
    # حاكم المركزي محمد صفوت رسلان (من أيار 2026)؛ حصرية صار مستشارًا
    "mohammad safwat raslan", "mohamed safwat raslan",
    "mohammad safwat arslan", "safwat raslan", "safwat arslan",
    "safwat ruslan", "abdulkader husrieh", "abdulkader husriyeh",
    "husrieh",
    "hussein al-salamah",
]


@dataclass
class Item:
    title: str
    link: str
    source: str
    tier: int
    summary: str = ""
    published: str = ""
    score: int = 0
    reasons: list = field(default_factory=list)
    priority: str = "عادي"
    official: bool = False
    # مصدر رسمي أغلب محتواه غير اقتصادي (الرئاسة، الإمداد والتوريد):
    # لا مكافأة جهة رسمية إلا بمضمون اقتصادي فعلي من القواعد
    require_economic: bool = False
    # مصدر بطيء الإيقاع بتاريخ يومي (الصندوق السيادي): يتجاوز حارس
    # الحداثة فقط حين منع التكرار الدائم Turso مفعّل فعلًا
    fresh_exempt: bool = False


def normalize(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("ـ", "").replace("_", " ")  # هاشتاغات بشرطات سفلية
    text = re.sub(r"[\u064b-\u0652]", "", text)  # تشكيل
    text = re.sub(r"[إأآ]", "ا", text).replace("ة", "ه").replace("ى", "ي")
    return re.sub(r"\s+", " ", text).strip().lower()


def classify(item: Item) -> Item:
    hay = normalize(item.title + " " + item.summary)
    score, reasons = 0, []
    for label, weight, words in RULES:
        hits = [w for w in words if normalize(w) in hay]
        if hits:
            score += weight + min(len(hits) - 1, 2)
            reasons.append(f"{label}: {'، '.join(hits[:3])}")
    if score > 0 and any(normalize(t) in hay for t in SYRIA_TERMS):
        score += 2
        reasons.append("صلة مباشرة بسوريا")
    if score > 0 and item.tier == 1:
        score += 1
        reasons.append("مصدر محلي")
    # مكافآتا سوريا والمصدر المحلي لا تُمنحان إلا إذا درجة القواعد >0،
    # لذا score>0 هنا تعني مضمونًا اقتصاديًا فعليًا
    if item.official and (score > 0 or not item.require_economic):
        score += 5
        reasons.append("جهة رسمية ذات صلة اقتصادية")
    breaking = any(b in hay for b in BREAKING)
    item.score, item.reasons = score, reasons
    item.priority = "عاجل" if breaking and score >= 4 else ("عالية" if score >= 7 else "عادي")
    return item


def has_syria_relevance(item: Item) -> bool:
    """خبر سوري فقط (تشديد محمد 2026-12-23). الجهات الرسمية السورية
    official صلتها بطبيعتها فتمر كما هي؛ كل مصدر آخر، محليًا غير رسمي
    أو خارجيًا، يحتاج ذكرًا صريحًا لسوريا/مدنها/معابرها. أخبار التأثير
    المتوقع بلا ذكر سوريا لا تمر."""
    if item.official:
        return True
    hay = normalize(item.title + " " + item.summary)
    return any(normalize(t) in hay for t in SYRIA_EXPLICIT)


def is_economic(item: Item, min_score: int = 3) -> bool:
    return (item.score >= min_score and bool(item.reasons)
            and has_syria_relevance(item))


def is_protocol_only(item: Item) -> bool:
    """تهنئة/تعزية/مناسبة بروتوكولية صرفة: تُستبعد إلا إذا حملت مضمونًا
    اقتصاديًا قويًا بذاته (درجة القواعد وحدها مرتفعة)."""
    hay = normalize(item.title + " " + item.summary)
    if not any(normalize(t) in hay for t in PROTOCOL):
        return False
    bonus = 5 if "جهة رسمية ذات صلة اقتصادية" in item.reasons else 0
    rule_score = item.score - bonus
    return rule_score < 7


def parse_published(raw: str):
    """يفك تاريخ النشر بصيغ RSS (RFC 822) أو ISO، ويعيد datetime واعيًا بالمنطقة أو None."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        dt = None
    if dt is None:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_fresh(item: Item, now: datetime, max_age_minutes: int) -> bool:
    """حارس ضد التكرار حين لا تستمر قاعدة seen بين تشغيلات Actions:
    لا يُرسل إلا خبر نُشر ضمن نافذة أطول قليلًا من فاصل الجدولة (30 دقيقة).
    max_age_minutes=0 يعطّل الحارس. تاريخ غير قابل للفك أو مستقبلي بعيد يُرفض
    حتى لا يتحول مصدر معطوب التاريخ إلى إغراق متكرر كل دورة."""
    if max_age_minutes <= 0:
        return True
    published = parse_published(item.published)
    if published is None:
        return False
    age = now - published
    return timedelta(minutes=-20) <= age <= timedelta(minutes=max_age_minutes)


EXEMPT_MAX_AGE_MINUTES = 4320  # 3 أيام: حد مطلق لإعفاء fresh_exempt


def passes_freshness(item: Item, db, now: datetime, max_age_minutes: int) -> bool:
    """fresh_exempt يتجاوز حارس الحداثة فقط إذا منع التكرار الدائم Turso
    مفعّل فعلًا؛ عند الرجوع للمحلي يُطبَّق الحارس حتى لا يتكرر الخبر
    البطيء الإيقاع كل دورة. والإعفاء نفسه محدود بحد عمر مطلق 3 أيام
    حتى لا تصل دفعة أرشيفية عند أول تشغيل؛ وبلا تاريخ صالح يُحجب."""
    if item.fresh_exempt and isinstance(db, TursoSeenDB):
        return is_fresh(item, now, EXEMPT_MAX_AGE_MINUTES)
    return is_fresh(item, now, max_age_minutes)


class SeenDB:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS seen (link_hash TEXT PRIMARY KEY, title_norm TEXT, link TEXT, seen_at TEXT)"
        )
        self.conn.commit()

    @staticmethod
    def _hash(link: str) -> str:
        return hashlib.sha256(link.strip().encode()).hexdigest()

    def is_duplicate(self, item: Item, threshold: float = 0.82) -> bool:
        cur = self.conn.execute("SELECT 1 FROM seen WHERE link_hash=?", (self._hash(item.link),))
        if cur.fetchone():
            return True
        title_norm = normalize(item.title)
        rows = self.conn.execute(
            "SELECT title_norm FROM seen ORDER BY seen_at DESC LIMIT 500"
        ).fetchall()
        return any(
            difflib.SequenceMatcher(None, title_norm, r[0]).ratio() >= threshold for r in rows
        )

    def mark(self, item: Item) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO seen VALUES (?,?,?,?)",
            (self._hash(item.link), normalize(item.title), item.link,
             datetime.now(timezone.utc).isoformat()),
        )
        self.conn.commit()


class TursoSeenDB:
    """منع تكرار دائم عبر Turso (libSQL) بـ HTTP pipeline API، مكتبة قياسية فقط.
    الحجز ذرّي: INSERT OR IGNORE قبل الإرسال، فلا يرسل تشغيلان الخبر نفسه."""

    def __init__(self, url: str, token: str, opener=None):
        host = url.strip()
        for prefix in ("libsql://", "https://", "http://"):
            if host.startswith(prefix):
                host = host[len(prefix):]
                break
        self.endpoint = f"https://{host.rstrip('/')}/v2/pipeline"
        self.token = token
        self._opener = opener or urllib.request.urlopen
        self._execute(
            "CREATE TABLE IF NOT EXISTS seen "
            "(link_hash TEXT PRIMARY KEY, title_norm TEXT, link TEXT, seen_at TEXT)")

    def _execute(self, sql: str, args: list | None = None) -> dict:
        stmt = {"sql": sql}
        if args:
            stmt["args"] = [{"type": "text", "value": str(a)} for a in args]
        payload = json.dumps({"requests": [
            {"type": "execute", "stmt": stmt}, {"type": "close"}]}).encode()
        req = urllib.request.Request(
            self.endpoint, data=payload,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.token}"})
        with self._opener(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read())
        result = data["results"][0]
        if result.get("type") == "error":
            raise RuntimeError(f"Turso: {result.get('error')}")
        return result["response"]["result"]

    @staticmethod
    def _rows_affected(result: dict) -> int:
        return int(result.get("affected_row_count",
                              result.get("rows_affected", 0)) or 0)

    def is_duplicate(self, item: Item, threshold: float = 0.82) -> bool:
        result = self._execute(
            "SELECT title_norm FROM seen ORDER BY seen_at DESC LIMIT 500")
        title_norm = normalize(item.title)
        for row in result.get("rows", []):
            value = row[0].get("value", "") if row and isinstance(row[0], dict) else ""
            if value and difflib.SequenceMatcher(
                    None, title_norm, value).ratio() >= threshold:
                return True
        return False

    def claim(self, item: Item) -> bool:
        """حجز ذرّي قبل الإرسال: True إن حجزنا الخبر، False إن كان محجوزًا."""
        result = self._execute(
            "INSERT OR IGNORE INTO seen VALUES (?,?,?,?)",
            [SeenDB._hash(item.link), normalize(item.title), item.link,
             datetime.now(timezone.utc).isoformat()])
        return self._rows_affected(result) > 0

    def mark(self, item: Item) -> None:
        self.claim(item)


def open_seen_db(dry_run: bool = False):
    """Turso إن توفرت البيئة ونجح الاتصال، وإلا SQLite محلي دون تعطيل البوت."""
    url = os.environ.get("TURSO_DATABASE_URL", "")
    token = os.environ.get("TURSO_AUTH_TOKEN", "")
    if url and token and not dry_run:
        try:
            db = TursoSeenDB(url, token)
            log.info("منع التكرار الدائم عبر Turso مفعّل")
            return db
        except Exception as exc:  # noqa: BLE001 - رجوع آمن مقصود
            log.error("فشل الاتصال بـ Turso (%s)، رجوع لـ SQLite محلي", exc)
    return SeenDB(DB_FILE)


def _regex_items(text: str, source: dict) -> list:
    items = []
    for block in re.findall(r"<item[ >](.*?)</item>", text, re.S):
        def grab(tag):
            m = re.search(rf"<{tag}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{tag}>", block, re.S)
            return html.unescape(m.group(1)).strip() if m else ""
        title, link = grab("title"), grab("link")
        if title and link:
            items.append(Item(title=title, link=link, source=source["name"],
                              tier=source.get("tier", 3), summary=grab("description"), official=source.get("official", False),
                              require_economic=source.get("require_economic", False),
                              fresh_exempt=source.get("fresh_exempt", False),
                              published=grab("pubDate")))
    log.info("%s: %d خبرًا (احتياطي)", source["name"], len(items))
    return items


def fetch_feed(source: dict) -> list:
    req = urllib.request.Request(urllib.parse.quote(source["url"], safe=":/?&=%"), headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = resp.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log.error("فشل جلب %s (%s): %s", source["name"], source["url"], exc)
        return []
    # بعض الخلاصات تسبقها وسوم HTML؛ نبدأ من أول إعلان XML أو وسم rss
    start = data.find(b"<?xml")
    if start < 0:
        start = data.find(b"<rss")
    if start > 0:
        data = data[start:]
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        # خلاصات مثل سانا فيها أخطاء XML (سمة مكررة)؛ استخراج احتياطي بالتعبير النمطي
        log.warning("XML غير سليم من %s (%s)، استخراج احتياطي", source["name"], exc)
        return _regex_items(data.decode("utf-8", "ignore"), source)
    items = []
    for node in root.iter("item"):
        def text(tag):
            el = node.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        title, link = text("title"), text("link")
        if title and link:
            items.append(Item(title=title, link=link, source=source["name"],
                              tier=source.get("tier", 3), summary=text("description"), official=source.get("official", False),
                              require_economic=source.get("require_economic", False),
                              fresh_exempt=source.get("fresh_exempt", False),
                              published=text("pubDate")))
    log.info("%s: %d خبرًا", source["name"], len(items))
    return items



def parse_telegram_preview(html_text: str, source: dict) -> list:
    """يحلّل صفحة معاينة قناة تيليغرام العامة t.me/s/<channel>.
    كل رسالة: data-post للرابط والمعرّف، نص الرسالة، وdatetime للنشر."""
    items = []
    blocks = re.split(r'(?=data-post=")', html_text)
    for block in blocks:
        m_post = re.search(r'data-post="([^"]+)"', block)
        if not m_post:
            continue
        m_text = re.search(
            r'tgme_widget_message_text[^>]*>(.*?)</div>', block, re.S)
        if not m_text:
            continue
        raw = re.sub(r"<br\s*/?>", "\n", m_text.group(1))
        text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
        text = re.sub(r"[ \t]+", " ", text).strip()
        if not text:
            continue
        m_time = re.search(r'datetime="([^"]+)"', block)
        title = text.split("\n")[0].strip()
        if len(title) > 160:
            title = title[:157].rstrip() + "…"
        items.append(Item(
            title=title, link=f"https://t.me/{m_post.group(1)}",
            source=source["name"], tier=source.get("tier", 3),
            summary=text, published=m_time.group(1) if m_time else "",
            official=source.get("official", False),
            require_economic=source.get("require_economic", False),
            fresh_exempt=source.get("fresh_exempt", False)))
    return items


def fetch_telegram(source: dict) -> list:
    req = urllib.request.Request(urllib.parse.quote(source["url"], safe=":/?&=%"), headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = resp.read().decode("utf-8", "ignore")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log.error("فشل جلب %s (%s): %s", source["name"], source["url"], exc)
        return []
    items = parse_telegram_preview(data, source)
    log.info("%s: %d منشورًا (تيليغرام)", source["name"], len(items))
    return items


def _strip_tags(fragment: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", fragment or ""))
    return re.sub(r"\s+", " ", text).strip()


def parse_ssf_html(html_text: str, source: dict) -> list:
    """يحلّل المركز الإعلامي للصندوق السيادي السوري ssf.gov.sy/ar/media-center.
    كل خبر بطاقة <a href="/ar/media-center/<slug>"> فيها <time datetime>
    بتاريخ يومي وعنوان h2/h3؛ لا RSS ولا تيليغرام رسميًا للصندوق."""
    items, seen_links = [], set()
    for href, block in re.findall(
            r'<a\b[^>]*href="(/ar/media-center/[^"#?]+)"[^>]*>(.*?)</a>',
            html_text, re.S):
        link = urllib.parse.urljoin(source["url"], href)
        if link in seen_links:
            continue
        m_title = re.search(r"<h[23][^>]*>(.*?)</h[23]>", block, re.S)
        title = _strip_tags(m_title.group(1)) if m_title else ""
        if not title:
            continue
        seen_links.add(link)
        m_time = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        published = m_time.group(1).strip() if m_time else ""
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", published):
            published += "T00:00:00+00:00"
        summary = ""
        if m_title:
            m_p = re.search(r"<p[^>]*>(.*?)</p>", block[m_title.end():], re.S)
            summary = _strip_tags(m_p.group(1)) if m_p else ""
        items.append(Item(
            title=title, link=link, source=source["name"],
            tier=source.get("tier", 3), summary=summary,
            published=published, official=source.get("official", False),
            require_economic=source.get("require_economic", False),
            fresh_exempt=source.get("fresh_exempt", False)))
    return items


def fetch_html_ssf(source: dict) -> list:
    # GET حصرًا: طلب HEAD على ssf.gov.sy يعيد 404 فيبدو الموقع ميتًا
    req = urllib.request.Request(
        urllib.parse.quote(source["url"], safe=":/?&=%"),
        headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = resp.read().decode("utf-8", "ignore")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log.error("فشل جلب %s (%s): %s", source["name"], source["url"], exc)
        return []
    items = parse_ssf_html(data, source)
    log.info("%s: %d خبرًا (HTML)", source["name"], len(items))
    return items


def fetch_source(source: dict) -> list:
    """عزل فشل كل مصدر: أي استثناء يعيد قائمة فارغة ولا يوقف الباقي."""
    try:
        if source.get("type") == "telegram":
            return fetch_telegram(source)
        if source.get("type") in ("html_ssf", "html"):
            return fetch_html_ssf(source)
        return fetch_feed(source)
    except Exception as exc:  # noqa: BLE001 - عزل مقصود لكل مصدر
        log.error("خطأ غير متوقع في مصدر %s: %s", source.get("name"), exc)
        return []


def fetch_all(sources: list, max_workers: int = 10) -> list:
    """جلب متوازٍ لكل المصادر مع مهلة لكل مصدر عبر مهلة الشبكة نفسها."""
    results = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(fetch_source, s): s for s in sources}
        for future in as_completed(futures):
            try:
                results.extend(future.result(timeout=TIMEOUT + 5))
            except Exception as exc:  # noqa: BLE001
                log.error("مهلة/خطأ مصدر %s: %s", futures[future].get("name"), exc)
    return results


def format_message(item: Item) -> str:
    icon = "🚨" if item.priority == "عاجل" else ("⭐" if item.priority == "عالية" else "📰")
    lines = [
        f"{icon} <b>رصد اقتصادي — أولوية {item.priority}</b> (درجة {item.score})",
        "",
        html.escape(item.title),
        "",
        f"المصدر: {html.escape(item.source)}",
    ]
    if item.published:
        lines.append(f"الوقت: {html.escape(item.published)}")
    lines.append("ليش اقتصادي: " + "؛ ".join(item.reasons))
    lines.append(f'🔗 <a href="{html.escape(item.link, quote=True)}">رابط الخبر</a>')
    return "\n".join(lines)


def send_telegram(text: str, token: str, chat_id: str) -> bool:
    payload = json.dumps({"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                          "disable_web_page_preview": False}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=payload,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            ok = json.loads(resp.read()).get("ok", False)
            if not ok:
                log.error("تيليغرام رفض الرسالة")
            return ok
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        log.error("فشل الإرسال لتيليغرام: %s", exc)
        return False


SEND_INTERVAL_SECONDS = 3.0
_last_send_at = 0.0


def _paced_send(text: str, token: str, chat_id: str, already_sent: int) -> bool:
    """إيقاع آمن: رسالة كل 3 ثوانٍ كحد أدنى احترامًا لحدود تيليغرام."""
    global _last_send_at
    if already_sent > 0:
        wait = SEND_INTERVAL_SECONDS - (time.monotonic() - _last_send_at)
        if wait > 0:
            time.sleep(wait)
    ok = send_telegram(text, token, chat_id)
    _last_send_at = time.monotonic()
    return ok


def load_sources() -> list:
    data = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    return [s for s in data["sources"] if s.get("enabled", True)]


def run(dry_run: bool, min_score: int, limit_per_source: int,
        max_age_minutes: int = 40, max_per_run: int = 15) -> int:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not dry_run and (not token or not chat_id):
        log.error("ضع TELEGRAM_BOT_TOKEN وTELEGRAM_CHAT_ID في البيئة، أو شغّل --dry-run")
        return 2
    db = open_seen_db(dry_run)
    now = datetime.now(timezone.utc)
    candidates = []
    skipped_dup = skipped_non_econ = skipped_old = 0
    fetched = fetch_all(load_sources())
    # حد لكل مصدر بعد الجلب المتوازي
    per_source = {}
    limited = []
    for item in fetched:
        per_source[item.source] = per_source.get(item.source, 0) + 1
        if per_source[item.source] <= limit_per_source:
            limited.append(item)
    for item in limited:
        if True:
            classify(item)
            if is_protocol_only(item):
                skipped_non_econ += 1
                continue
            if not is_economic(item, min_score):
                skipped_non_econ += 1
                continue
            if not passes_freshness(item, db, now, max_age_minutes):
                skipped_old += 1
                continue
            try:
                duplicate = db.is_duplicate(item)
            except Exception as exc:  # noqa: BLE001
                log.error("فشل فحص التكرار (%s)، رجوع للمحلي", exc)
                db = SeenDB(DB_FILE)
                # الرجوع للمحلي يلغي إعفاء fresh_exempt: يُعاد فحص الحداثة
                if not passes_freshness(item, db, now, max_age_minutes):
                    skipped_old += 1
                    continue
                duplicate = db.is_duplicate(item)
            if duplicate:
                skipped_dup += 1
                continue
            candidates.append(item)
    # الأعلى أولوية ودرجة أولًا، وسقف لكل دورة حتى لا تُغرق القناة دفعة واحدة
    rank = {"عاجل": 2, "عالية": 1, "عادي": 0}
    candidates.sort(key=lambda i: (rank.get(i.priority, 0), i.score), reverse=True)
    sent = 0
    for item in candidates[:max_per_run]:
        try:
            if db.is_duplicate(item):  # تكرار داخل الدورة نفسها بين المصادر
                skipped_dup += 1
                continue
            # حجز ذرّي قبل الإرسال عند Turso؛ المحلي يعلّم بعد الإرسال
            if isinstance(db, TursoSeenDB) and not db.claim(item):
                skipped_dup += 1
                continue
        except Exception as exc:  # noqa: BLE001 - فشل Turso لا يعطّل البوت
            log.error("فشل منع التكرار الدائم (%s)، رجوع للمحلي", exc)
            db = SeenDB(DB_FILE)
            if not passes_freshness(item, db, now, max_age_minutes):
                skipped_old += 1
                continue
            if db.is_duplicate(item):
                skipped_dup += 1
                continue
        message = format_message(item)
        if dry_run:
            print(message)
            print("-" * 60)
            db.mark(item)
            sent += 1
        elif _paced_send(message, token, chat_id, sent):
            if not isinstance(db, TursoSeenDB):
                db.mark(item)
            sent += 1
    log.info("انتهى: أُرسل/طُبع %d، مكرر %d، قديم/بلا تاريخ صالح %d، غير اقتصادي %d",
             sent, skipped_dup, skipped_old, skipped_non_econ)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="راصد أخبار اقتصادية لمجلة الاقتصادية")
    parser.add_argument("--dry-run", action="store_true", help="اطبع الرسائل بدل إرسالها")
    parser.add_argument("--min-score", type=int, default=3)
    parser.add_argument("--limit-per-source", type=int, default=20)
    parser.add_argument("--max-age-minutes", type=int,
                        default=int(os.environ.get("MAX_AGE_MINUTES", "40")),
                        help="لا ترسل خبرًا أقدم من هذا (0 لتعطيل حارس الحداثة)")
    parser.add_argument("--max-per-run", type=int, default=15)
    args = parser.parse_args()
    return run(args.dry_run, args.min_score, args.limit_per_source,
               args.max_age_minutes, args.max_per_run)


if __name__ == "__main__":
    sys.exit(main())
