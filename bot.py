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
from zoneinfo import ZoneInfo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("economic-news-bot")

BASE = Path(__file__).resolve().parent
SOURCES_FILE = BASE / "sources.json"
DB_FILE = BASE / "seen.db"
TIMEOUT = 15
USER_AGENT = "Mozilla/5.0 (compatible; AlkhatibEconomicMonitor/1.0)"
DAMASCUS_TZ = ZoneInfo("Asia/Damascus")
# مهلة حجز الإرسال: بعدها يُعدّ الحجز عالقًا (انهيار قبل تأكيد النتيجة)
# ويمكن استرداده. الإرسال الفاشل صراحة يتحول فورًا إلى failed ولا ينتظرها.
CLAIM_LEASE_MINUTES = 120
# أقصى عمر لخبر فشل إرساله أو علق حجزه حتى يبقى مؤهلًا لإعادة المحاولة
# رغم حارس الحداثة العادي؛ بعدها يحتاج مراجعة يدوية لا إعادة آلية.
RETRY_MAX_AGE_MINUTES = 24 * 60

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
    # درجة قواعد المضمون الاقتصادي وحدها، قبل مكافآت الصلة/المصدر.
    # لا يمر أي خبر، رسميًا كان أم صحفيًا، إذا كانت صفرًا.
    economic_score: int = 0
    reasons: list = field(default_factory=list)
    priority: str = "عادي"
    official: bool = False
    # press افتراضيًا لغير الرسمي؛ other للجهات غير الصحفية صراحة.
    source_kind: str = ""
    # يبقى للتوافق مع sources.json، لكنه لم يعد شرطًا خاصًا:
    # المضمون الاقتصادي الفعلي مطلوب من كل المصادر الرسمية.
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
    economic_score = score
    if economic_score > 0 and any(normalize(t) in hay for t in SYRIA_TERMS):
        score += 2
        reasons.append("صلة مباشرة بسوريا")
    if economic_score > 0 and item.tier == 1:
        score += 1
        reasons.append("مصدر محلي")
    # رسمية المصدر ليست مضمونًا اقتصاديًا: لا مكافأة ولا تمرير
    # لمجرد أن الناشر جهة رسمية. المكافأة ترتيب أولوية فقط بعد
    # ثبوت مضمون اقتصادي فعلي من قواعد التصنيف.
    if item.official and economic_score > 0:
        score += 5
        reasons.append("مصدر رسمي")
    breaking = any(b in hay for b in BREAKING)
    item.economic_score = economic_score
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
    return (item.economic_score > 0 and item.score >= min_score
            and bool(item.reasons) and has_syria_relevance(item))


def source_kind_label(item: Item) -> str:
    if item.official:
        return "رسمي"
    if item.source_kind == "other":
        return "غير ذلك (غير رسمي)"
    return "صحفي (غير رسمي)"


def is_protocol_only(item: Item) -> bool:
    """تهنئة/تعزية/مناسبة بروتوكولية صرفة: تُستبعد إلا إذا حملت مضمونًا
    اقتصاديًا قويًا بذاته (درجة القواعد وحدها مرتفعة)."""
    hay = normalize(item.title + " " + item.summary)
    if not any(normalize(t) in hay for t in PROTOCOL):
        return False
    return item.economic_score < 7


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


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_stale_claim(status: str, claimed_at: str | None,
                    now: datetime | None = None) -> bool:
    if status != "claimed":
        return False
    if not claimed_at:
        return True
    parsed = parse_published(claimed_at)
    if parsed is None:
        return True
    return parsed <= (now or datetime.now(timezone.utc)) - timedelta(
        minutes=CLAIM_LEASE_MINUTES)


def _is_retry_status(status: str | None, claimed_at: str | None = None) -> bool:
    return status == "failed" or _is_stale_claim(status or "", claimed_at)


_DELIVERY_COLUMNS = {
    "status": "TEXT NOT NULL DEFAULT 'sent'",
    "claimed_at": "TEXT",
    "sent_at": "TEXT",
    "attempts": "INTEGER NOT NULL DEFAULT 0",
    "last_error": "TEXT",
    "payload": "TEXT",
}

_CREATE_SEEN_SQL = (
    "CREATE TABLE IF NOT EXISTS seen ("
    "link_hash TEXT PRIMARY KEY, title_norm TEXT, link TEXT, seen_at TEXT, "
    "status TEXT NOT NULL DEFAULT 'sent', claimed_at TEXT, sent_at TEXT, "
    "attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, payload TEXT)"
)

_CLAIM_SQL = (
    "INSERT INTO seen "
    "(link_hash, title_norm, link, seen_at, status, claimed_at, sent_at, "
    "attempts, last_error, payload) VALUES (?,?,?,?, 'claimed', ?, NULL, 1, NULL, ?) "
    "ON CONFLICT(link_hash) DO UPDATE SET "
    "title_norm=excluded.title_norm, link=excluded.link, status='claimed', "
    "claimed_at=excluded.claimed_at, attempts=seen.attempts + 1, "
    "last_error=NULL, payload=excluded.payload "
    "WHERE seen.status='failed' OR (seen.status='claimed' AND "
    "(seen.claimed_at IS NULL OR seen.claimed_at <= ?))"
)

_MARK_SENT_SQL = (
    "INSERT INTO seen "
    "(link_hash, title_norm, link, seen_at, status, claimed_at, sent_at, "
    "attempts, last_error, payload) VALUES (?,?,?,?, 'sent', NULL, ?, 1, NULL, ?) "
    "ON CONFLICT(link_hash) DO UPDATE SET status='sent', "
    "sent_at=excluded.sent_at, last_error=NULL, payload=excluded.payload"
)

_MARK_FAILED_SQL = (
    "INSERT INTO seen "
    "(link_hash, title_norm, link, seen_at, status, claimed_at, sent_at, "
    "attempts, last_error, payload) VALUES (?,?,?,?, 'failed', ?, NULL, 1, ?, ?) "
    "ON CONFLICT(link_hash) DO UPDATE SET status='failed', "
    "last_error=excluded.last_error, payload=excluded.payload"
)



def _item_payload(item: Item) -> str:
    """بيانات كافية لإعادة محاولة التسليم حتى لو اختفى الخبر من المصدر."""
    return json.dumps({
        "title": item.title,
        "link": item.link,
        "source": item.source,
        "tier": item.tier,
        "summary": item.summary,
        "published": item.published,
        "official": item.official,
        "source_kind": item.source_kind,
        "require_economic": item.require_economic,
        "fresh_exempt": item.fresh_exempt,
    }, ensure_ascii=False)


def _item_from_payload(raw: str | None) -> Item | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return Item(
            title=str(data["title"]), link=str(data["link"]),
            source=str(data["source"]), tier=int(data.get("tier", 3)),
            summary=str(data.get("summary", "")),
            published=str(data.get("published", "")),
            official=bool(data.get("official", False)),
            source_kind=str(data.get("source_kind", "")),
            require_economic=bool(data.get("require_economic", False)),
            fresh_exempt=bool(data.get("fresh_exempt", False)))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


class SeenDB:
    """حالة تسليم محلية: claimed قبل الإرسال، ثم sent أو failed.

    الصفوف القديمة بلا حالة تُعامل sent افتراضيًا حتى لا يعاد إرسال
    أرشيف كامل بعد الترقية. الفشل الصريح قابل لإعادة المحاولة، والحجز
    العالق قابل للاسترداد بعد مهلة CLAIM_LEASE_MINUTES.
    """

    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path)
        self.conn.execute(_CREATE_SEEN_SQL)
        existing = {row[1] for row in self.conn.execute("PRAGMA table_info(seen)")}
        for column, definition in _DELIVERY_COLUMNS.items():
            if column not in existing:
                self.conn.execute(
                    f"ALTER TABLE seen ADD COLUMN {column} {definition}")
        self.conn.commit()

    @staticmethod
    def _hash(link: str) -> str:
        return hashlib.sha256(link.strip().encode()).hexdigest()

    def _exact_row(self, item: Item):
        return self.conn.execute(
            "SELECT status, claimed_at FROM seen WHERE link_hash=?",
            (self._hash(item.link),)).fetchone()

    def delivery_status(self, item: Item) -> str | None:
        row = self._exact_row(item)
        return row[0] if row else None

    def is_retry(self, item: Item) -> bool:
        row = self._exact_row(item)
        return bool(row and _is_retry_status(row[0], row[1]))

    def is_duplicate(self, item: Item, threshold: float = 0.82) -> bool:
        exact = self._exact_row(item)
        if exact and not _is_retry_status(exact[0], exact[1]):
            return True
        title_norm = normalize(item.title)
        rows = self.conn.execute(
            "SELECT link_hash, title_norm, status, claimed_at FROM seen "
            "ORDER BY seen_at DESC LIMIT 500").fetchall()
        item_hash = self._hash(item.link)
        for link_hash, other_title, status, claimed_at in rows:
            if link_hash == item_hash or _is_retry_status(status, claimed_at):
                continue
            if other_title and difflib.SequenceMatcher(
                    None, title_norm, other_title).ratio() >= threshold:
                return True
        return False

    def claim(self, item: Item) -> bool:
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(minutes=CLAIM_LEASE_MINUTES)).isoformat()
        cur = self.conn.execute(_CLAIM_SQL, (
            self._hash(item.link), normalize(item.title), item.link,
            now.isoformat(), now.isoformat(), _item_payload(item), cutoff))
        self.conn.commit()
        return cur.rowcount > 0

    def mark_sent(self, item: Item) -> None:
        now = _utc_now_iso()
        self.conn.execute(_MARK_SENT_SQL, (
            self._hash(item.link), normalize(item.title), item.link, now, now,
            _item_payload(item)))
        self.conn.commit()

    def mark_failed(self, item: Item, error: str = "telegram_send_failed") -> None:
        now = _utc_now_iso()
        self.conn.execute(_MARK_FAILED_SQL, (
            self._hash(item.link), normalize(item.title), item.link,
            now, now, error, _item_payload(item)))
        self.conn.commit()

    def pending_retries(self, limit: int = 100) -> list:
        rows = self.conn.execute(
            "SELECT payload, status, claimed_at FROM seen "
            "WHERE status IN ('failed', 'claimed') "
            "ORDER BY claimed_at ASC LIMIT ?", (limit,)).fetchall()
        items = []
        for payload, status, claimed_at in rows:
            if not _is_retry_status(status, claimed_at):
                continue
            item = _item_from_payload(payload)
            if item is not None:
                items.append(item)
        return items

    def mark(self, item: Item) -> None:
        """توافق خلفي: mark تعني تسليمًا مؤكدًا، لا مجرد محاولة."""
        self.mark_sent(item)


class TursoSeenDB:
    """منع تكرار دائم عبر Turso (libSQL) بـ HTTP pipeline API.

    الحجز ذرّي قبل الإرسال لمنع تشغيلين من إرسال الخبر نفسه، لكنه
    لم يعد نهائيًا: نجاح Telegram يحوّله إلى sent، وفشله الصريح إلى
    failed القابل لإعادة المحاولة، والحجز العالق يُسترد بعد مهلة.
    """

    def __init__(self, url: str, token: str, opener=None):
        host = url.strip()
        for prefix in ("libsql://", "https://", "http://"):
            if host.startswith(prefix):
                host = host[len(prefix):]
                break
        self.endpoint = f"https://{host.rstrip('/')}/v2/pipeline"
        self.token = token
        self._opener = opener or urllib.request.urlopen
        self._execute(_CREATE_SEEN_SQL)
        for column, definition in _DELIVERY_COLUMNS.items():
            try:
                self._execute(
                    f"ALTER TABLE seen ADD COLUMN {column} {definition}")
            except RuntimeError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise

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

    @staticmethod
    def _cell(row, index: int) -> str:
        if not row or index >= len(row):
            return ""
        value = row[index]
        if isinstance(value, dict):
            return str(value.get("value") or "")
        return str(value or "")

    def _exact_row(self, item: Item):
        result = self._execute(
            "SELECT status, claimed_at FROM seen WHERE link_hash=?",
            [SeenDB._hash(item.link)])
        rows = result.get("rows", [])
        if not rows:
            return None
        return self._cell(rows[0], 0), self._cell(rows[0], 1) or None

    def delivery_status(self, item: Item) -> str | None:
        row = self._exact_row(item)
        return row[0] if row else None

    def is_retry(self, item: Item) -> bool:
        row = self._exact_row(item)
        return bool(row and _is_retry_status(row[0], row[1]))

    def is_duplicate(self, item: Item, threshold: float = 0.82) -> bool:
        exact = self._exact_row(item)
        if exact and not _is_retry_status(exact[0], exact[1]):
            return True
        result = self._execute(
            "SELECT link_hash, title_norm, status, claimed_at FROM seen "
            "ORDER BY seen_at DESC LIMIT 500")
        title_norm = normalize(item.title)
        item_hash = SeenDB._hash(item.link)
        for row in result.get("rows", []):
            link_hash = self._cell(row, 0)
            other_title = self._cell(row, 1)
            status = self._cell(row, 2)
            claimed_at = self._cell(row, 3) or None
            if link_hash == item_hash or _is_retry_status(status, claimed_at):
                continue
            if other_title and difflib.SequenceMatcher(
                    None, title_norm, other_title).ratio() >= threshold:
                return True
        return False

    def claim(self, item: Item) -> bool:
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(minutes=CLAIM_LEASE_MINUTES)).isoformat()
        result = self._execute(_CLAIM_SQL, [
            SeenDB._hash(item.link), normalize(item.title), item.link,
            now.isoformat(), now.isoformat(), _item_payload(item), cutoff])
        return self._rows_affected(result) > 0

    def mark_sent(self, item: Item) -> None:
        now = _utc_now_iso()
        self._execute(_MARK_SENT_SQL, [
            SeenDB._hash(item.link), normalize(item.title), item.link, now, now,
            _item_payload(item)])

    def mark_failed(self, item: Item, error: str = "telegram_send_failed") -> None:
        now = _utc_now_iso()
        self._execute(_MARK_FAILED_SQL, [
            SeenDB._hash(item.link), normalize(item.title), item.link,
            now, now, error, _item_payload(item)])

    def pending_retries(self, limit: int = 100) -> list:
        result = self._execute(
            "SELECT payload, status, claimed_at FROM seen "
            "WHERE status IN ('failed', 'claimed') "
            "ORDER BY claimed_at ASC LIMIT 100")
        items = []
        for row in result.get("rows", [])[:limit]:
            status = self._cell(row, 1)
            claimed_at = self._cell(row, 2) or None
            if not _is_retry_status(status, claimed_at):
                continue
            item = _item_from_payload(self._cell(row, 0))
            if item is not None:
                items.append(item)
        return items

    def mark(self, item: Item) -> None:
        """توافق خلفي: mark تعني تسليمًا مؤكدًا، لا مجرد حجز."""
        self.mark_sent(item)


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
                              tier=source.get("tier", 3), summary=grab("description"), official=source.get("official", False), source_kind=source.get("source_kind", ""),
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
        raise RuntimeError(f"source_fetch_failed:{source['name']}") from exc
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
                              tier=source.get("tier", 3), summary=text("description"), official=source.get("official", False), source_kind=source.get("source_kind", ""),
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
            official=source.get("official", False), source_kind=source.get("source_kind", ""),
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
        raise RuntimeError(f"source_fetch_failed:{source['name']}") from exc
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
            published=published, official=source.get("official", False), source_kind=source.get("source_kind", ""),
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
        raise RuntimeError(f"source_fetch_failed:{source['name']}") from exc
    items = parse_ssf_html(data, source)
    log.info("%s: %d خبرًا (HTML)", source["name"], len(items))
    return items


def _fetch_source_result(source: dict) -> tuple[list, bool]:
    """يجلب مصدرًا واحدًا ويعيد (العناصر، نجح الجلب؟).

    القائمة الفارغة وحدها لا تعني الفشل؛ قد ينجح المصدر ولا ينشر
    جديدًا. لذلك تُحمل حالة الصحة منفصلة عن العناصر.
    """
    try:
        if source.get("type") == "telegram":
            return fetch_telegram(source), True
        if source.get("type") in ("html_ssf", "html"):
            return fetch_html_ssf(source), True
        return fetch_feed(source), True
    except Exception as exc:  # noqa: BLE001 - عزل مقصود لكل مصدر
        log.error("خطأ غير متوقع في مصدر %s: %s", source.get("name"), exc)
        return [], False


def fetch_source(source: dict) -> list:
    """عزل فشل كل مصدر: أي استثناء يعيد قائمة فارغة ولا يوقف الباقي."""
    return _fetch_source_result(source)[0]


def fetch_all_with_health(sources: list, max_workers: int = 10) -> tuple[list, dict]:
    """جلب متوازٍ مع ملخص صحة لا يحتوي أسرارًا."""
    results = []
    failed_sources = []
    sources_ok = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch_source_result, s): s for s in sources}
        for future in as_completed(futures):
            source = futures[future]
            try:
                items, ok = future.result(timeout=TIMEOUT + 5)
            except Exception as exc:  # noqa: BLE001
                log.error("مهلة/خطأ مصدر %s: %s", source.get("name"), exc)
                items, ok = [], False
            if ok:
                sources_ok += 1
                results.extend(items)
            else:
                failed_sources.append(str(source.get("name") or "مصدر بلا اسم"))
    health = {
        "sources_total": len(sources),
        "sources_ok": sources_ok,
        "sources_failed": len(failed_sources),
        "failed_sources": sorted(failed_sources),
        "items_fetched": len(results),
    }
    return results, health


def fetch_all(sources: list, max_workers: int = 10) -> list:
    """توافق خلفي لمن يحتاج العناصر فقط دون ملخص الصحة."""
    return fetch_all_with_health(sources, max_workers=max_workers)[0]


def format_published_damascus(raw: str) -> str:
    published = parse_published(raw)
    if published is None:
        return "غير محدد بدقة"
    return published.astimezone(DAMASCUS_TZ).strftime(
        "%Y-%m-%d %H:%M بتوقيت دمشق")


def format_message(item: Item) -> str:
    icon = "🚨" if item.priority == "عاجل" else ("⭐" if item.priority == "عالية" else "📰")
    lines = [
        f"{icon} <b>رصد اقتصادي — أولوية {item.priority}</b> (درجة {item.score})",
        "",
        html.escape(item.title),
        "",
        f"المصدر: {html.escape(item.source)}",
        f"نوع المصدر: {source_kind_label(item)}",
        f"وقت النشر: {format_published_damascus(item.published)}",
        "درجة التنفيذ: غير محددة بعد",
        "حالة التحقق: رصد أولي للمراجعة، لا اعتماد للنشر",
        "ليش اقتصادي: " + "؛ ".join(item.reasons),
        f'🔗 <a href="{html.escape(item.link, quote=True)}">رابط الخبر</a>',
    ]
    return "\n".join(lines)


def emit_health_summary(summary: dict) -> None:
    """ملخص صحة قابل للمراجعة في السجل وGitHub Step Summary.

    لا يضمّن توكنات أو معرّفات وجهات؛ أسماء المصادر الفاشلة فقط.
    """
    log.info("HEALTH_SUMMARY %s", json.dumps(summary, ensure_ascii=False,
                                              sort_keys=True))
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not summary_path:
        return
    lines = [
        "## صحة راصد الاقتصادية",
        "",
        f"- المصادر: {summary.get('sources_ok', 0)}/{summary.get('sources_total', 0)} ناجحة",
        f"- العناصر المجلوبة: {summary.get('items_fetched', 0)}",
        f"- المرشحات: {summary.get('candidates', 0)}",
        f"- أُرسل: {summary.get('sent', 0)}؛ عُاين: {summary.get('previewed', 0)}",
        f"- فشل إرسال: {summary.get('send_failures', 0)}",
        f"- فشل حالة التسليم: {summary.get('delivery_state_failures', 0)}",
        f"- مؤجل لسقف الدورة: {summary.get('deferred_by_cap', 0)}",
    ]
    failed = summary.get("failed_sources") or []
    if failed:
        lines.append("- مصادر فاشلة: " + "، ".join(failed))
    try:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        log.error("تعذر كتابة ملخص الصحة: %s", exc)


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


def _retry_within_window(item: Item, now: datetime) -> bool:
    published = parse_published(item.published)
    if published is None:
        return False
    age = now - published
    return timedelta(minutes=-20) <= age <= timedelta(
        minutes=RETRY_MAX_AGE_MINUTES)


def run(dry_run: bool, min_score: int, limit_per_source: int,
        max_age_minutes: int = 40, max_per_run: int = 15) -> int:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    summary = {
        "sources_total": 0, "sources_ok": 0, "sources_failed": 0,
        "failed_sources": [], "items_fetched": 0, "candidates": 0,
        "sent": 0, "previewed": 0, "send_failures": 0,
        "delivery_state_failures": 0, "deferred_by_cap": 0,
        "duplicates_skipped": 0, "old_skipped": 0,
        "non_economic_skipped": 0, "dry_run": dry_run,
    }
    if not dry_run and (not token or not chat_id):
        log.error("ضع TELEGRAM_BOT_TOKEN وTELEGRAM_CHAT_ID في البيئة، أو شغّل --dry-run")
        summary["error"] = "missing_telegram_environment"
        emit_health_summary(summary)
        return 2

    turso_configured = bool(os.environ.get("TURSO_DATABASE_URL")
                            and os.environ.get("TURSO_AUTH_TOKEN"))
    db = open_seen_db(dry_run)
    if turso_configured and not dry_run and not isinstance(db, TursoSeenDB):
        # الرجوع الصامت للمحلي قد يكرر إرسالًا سابقًا؛ الفشل الواضح أسلم.
        log.error("Turso مهيأ لكن الاتصال به فشل؛ أُوقف الرصد بدل الرجوع الصامت للمحلي")
        summary["error"] = "turso_configured_but_unavailable"
        emit_health_summary(summary)
        return 1

    now = datetime.now(timezone.utc)
    sources = load_sources()
    fetched, health = fetch_all_with_health(sources)
    summary.update(health)
    state_failures = 0
    pending = []
    if not dry_run:
        try:
            pending = db.pending_retries()
        except Exception as exc:  # noqa: BLE001
            log.error("فشل تحميل إعادة محاولات التسليم (%s)", exc)
            state_failures += 1
    summary["pending_retries"] = len(pending)
    all_sources_failed = not sources or health["sources_ok"] == 0
    if all_sources_failed:
        log.error("فشلت كل المصادر أو لا توجد مصادر مفعّلة")
        summary["error"] = "all_sources_failed"
        if not pending:
            summary["delivery_state_failures"] = state_failures
            emit_health_summary(summary)
            return 1

    candidates = []
    skipped_dup = skipped_non_econ = skipped_old = 0
    # حد لكل مصدر بعد الجلب المتوازي
    per_source = {}
    limited = []
    for item in fetched:
        per_source[item.source] = per_source.get(item.source, 0) + 1
        if per_source[item.source] <= limit_per_source:
            limited.append(item)
    # أعد محاولة الفاشل/العالق حتى لو اختفى من خلاصة المصدر.
    limited_links = {item.link for item in limited}
    limited.extend(item for item in pending if item.link not in limited_links)

    for item in limited:
        classify(item)
        if is_protocol_only(item) or not is_economic(item, min_score):
            skipped_non_econ += 1
            continue
        try:
            is_retry = db.is_retry(item)
        except Exception as exc:  # noqa: BLE001
            log.error("فشل قراءة حالة التسليم (%s)؛ تُرك الخبر دون إرسال", exc)
            state_failures += 1
            continue
        fresh = passes_freshness(item, db, now, max_age_minutes)
        if not fresh and not (is_retry and _retry_within_window(item, now)):
            skipped_old += 1
            continue
        try:
            duplicate = db.is_duplicate(item)
        except Exception as exc:  # noqa: BLE001
            log.error("فشل فحص التكرار (%s)؛ تُرك الخبر دون إرسال", exc)
            state_failures += 1
            continue
        if duplicate:
            skipped_dup += 1
            continue
        candidates.append((item, is_retry))

    # إعادة المحاولات أولًا حتى لا تضيع، ثم الأعلى أولوية ودرجة.
    rank = {"عاجل": 2, "عالية": 1, "عادي": 0}
    candidates.sort(
        key=lambda pair: (pair[1], rank.get(pair[0].priority, 0), pair[0].score),
        reverse=True)
    summary["candidates"] = len(candidates)
    summary["deferred_by_cap"] = max(0, len(candidates) - max_per_run)

    sent = previewed = send_failures = attempted = 0
    for item, _is_retry in candidates[:max_per_run]:
        message = format_message(item)
        if dry_run:
            # المعاينة لا تحجز ولا تعلّم، حتى لا تحجب إرسالًا حقيقيًا لاحقًا.
            print(message)
            print("-" * 60)
            previewed += 1
            continue
        try:
            if db.is_duplicate(item):
                skipped_dup += 1
                continue
            if not db.claim(item):
                skipped_dup += 1
                continue
        except Exception as exc:  # noqa: BLE001
            log.error("فشل حجز حالة التسليم (%s)؛ لم يُرسل الخبر", exc)
            state_failures += 1
            continue

        delivered = _paced_send(message, token, chat_id, attempted)
        attempted += 1
        if delivered:
            sent += 1
            try:
                db.mark_sent(item)
            except Exception as exc:  # noqa: BLE001
                # وصلت الرسالة لكن تأكيد الحالة فشل؛ قد يعاد بعد مهلة
                # الحجز، لذا يجب أن يظهر التشغيل كفاشل لا ناجح صامت.
                log.error("أُرسل الخبر وفشل تأكيد حالة sent (%s)", exc)
                state_failures += 1
        else:
            send_failures += 1
            try:
                db.mark_failed(item)
            except Exception as exc:  # noqa: BLE001
                log.error("فشل الإرسال وفشل تسجيل حالة failed (%s)", exc)
                state_failures += 1

    summary.update({
        "sent": sent,
        "previewed": previewed,
        "send_failures": send_failures,
        "delivery_state_failures": state_failures,
        "duplicates_skipped": skipped_dup,
        "old_skipped": skipped_old,
        "non_economic_skipped": skipped_non_econ,
    })
    emit_health_summary(summary)
    log.info("انتهى: أُرسل %d، عُاين %d، فشل إرسال %d، مكرر %d، "
             "قديم/بلا تاريخ صالح %d، غير اقتصادي %d",
             sent, previewed, send_failures, skipped_dup, skipped_old,
             skipped_non_econ)
    return 1 if send_failures or state_failures or all_sources_failed else 0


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
