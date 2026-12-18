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
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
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
    ("تجارة واستثمار", 2, ["الاستثمار", "المستثمرين", "الصادرات", "الواردات", "الجمارك", "المنافذ", "التجارة", "investment", "exports", "trade"]),
    ("موازنة وضرائب", 3, ["الموازنة", "الضرائب", "الرسوم", "المالية العامة", "budget", "tax"]),
    ("أسواق", 2, ["البورصة", "الأسهم", "سوق دمشق", "الذهب", "stocks", "gold prices", "markets"]),
    ("زراعة وصناعة", 2, ["القمح", "القطن", "المصانع", "الصناعة", "الزراعة", "المزارعين"]),
    ("إعمار وبنية تحتية", 2, ["إعادة الإعمار", "المشاريع", "المطار", "الموانئ", "الطرق", "الإسكان"]),
    ("عقوبات واقتصاد عام", 2, ["العقوبات", "الاقتصاد", "اقتصادي", "sanctions", "economy", "economic"]),
]
BREAKING = ["عاجل", "breaking", "urgent"]
SYRIA_TERMS = ["سوريا", "سوري", "دمشق", "حلب", "الليرة"]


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


def normalize(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("ـ", "")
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
    breaking = any(b in hay for b in BREAKING)
    item.score, item.reasons = score, reasons
    item.priority = "عاجل" if breaking and score >= 4 else ("عالية" if score >= 7 else "عادي")
    return item


def is_economic(item: Item, min_score: int = 3) -> bool:
    return item.score >= min_score and bool(item.reasons)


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


def _regex_items(text: str, source: dict) -> list:
    items = []
    for block in re.findall(r"<item[ >](.*?)</item>", text, re.S):
        def grab(tag):
            m = re.search(rf"<{tag}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{tag}>", block, re.S)
            return html.unescape(m.group(1)).strip() if m else ""
        title, link = grab("title"), grab("link")
        if title and link:
            items.append(Item(title=title, link=link, source=source["name"],
                              tier=source.get("tier", 3), summary=grab("description"),
                              published=grab("pubDate")))
    log.info("%s: %d خبرًا (احتياطي)", source["name"], len(items))
    return items


def fetch_feed(source: dict) -> list:
    req = urllib.request.Request(source["url"], headers={"User-Agent": USER_AGENT})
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
                              tier=source.get("tier", 3), summary=text("description"),
                              published=text("pubDate")))
    log.info("%s: %d خبرًا", source["name"], len(items))
    return items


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


def load_sources() -> list:
    data = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    return [s for s in data["sources"] if s.get("enabled", True)]


def run(dry_run: bool, min_score: int, limit_per_source: int) -> int:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not dry_run and (not token or not chat_id):
        log.error("ضع TELEGRAM_BOT_TOKEN وTELEGRAM_CHAT_ID في البيئة، أو شغّل --dry-run")
        return 2
    db = SeenDB(DB_FILE)
    sent = skipped_dup = skipped_non_econ = 0
    for source in load_sources():
        for item in fetch_feed(source)[:limit_per_source]:
            classify(item)
            if not is_economic(item, min_score):
                skipped_non_econ += 1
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
            elif send_telegram(message, token, chat_id):
                db.mark(item)
                sent += 1
    log.info("انتهى: أُرسل/طُبع %d، مكرر %d، غير اقتصادي %d", sent, skipped_dup, skipped_non_econ)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="راصد أخبار اقتصادية لمجلة الاقتصادية")
    parser.add_argument("--dry-run", action="store_true", help="اطبع الرسائل بدل إرسالها")
    parser.add_argument("--min-score", type=int, default=3)
    parser.add_argument("--limit-per-source", type=int, default=20)
    args = parser.parse_args()
    return run(args.dry_run, args.min_score, args.limit_per_source)


if __name__ == "__main__":
    sys.exit(main())
