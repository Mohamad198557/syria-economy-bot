import tempfile
import unittest
from pathlib import Path

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from bot import (Item, SeenDB, classify, format_message, is_economic,
                 is_fresh, parse_published)


def make(title, link="https://example.com/1", tier=1, summary="",
         official=False, source_kind=""):
    return classify(Item(
        title=title, link=link, source="اختبار", tier=tier, summary=summary,
        official=official, source_kind=source_kind))


class ClassifyTest(unittest.TestCase):
    def test_syrian_economic_high(self):
        item = make("المصرف المركزي يحدد سعر صرف الليرة أمام الدولار")
        self.assertTrue(is_economic(item))
        self.assertGreaterEqual(item.score, 7)
        self.assertTrue(item.reasons)

    def test_non_economic_rejected(self):
        item = make("منتخب سوريا يفوز في مباراة ودية")
        self.assertFalse(is_economic(item))

    def test_breaking_priority(self):
        item = make("عاجل: ارتفاع أسعار المحروقات والكهرباء في سوريا")
        self.assertEqual(item.priority, "عاجل")

    def test_english_economic(self):
        item = make("Oil prices rise as Syria central bank signals interest rate cut", tier=2)
        self.assertTrue(is_economic(item))

    def test_official_non_economic_rejected_without_bonus(self):
        item = make("بيان صادر عن الوزارة بشأن اجتماع إداري وزيارة رسمية",
                    official=True)
        self.assertEqual(item.economic_score, 0)
        self.assertEqual(item.score, 0)
        self.assertNotIn("مصدر رسمي", item.reasons)
        self.assertFalse(is_economic(item))

    def test_official_economic_passes(self):
        item = make("الوزارة تعلن مناقصة لتوريد القمح ورفع الصادرات",
                    official=True)
        self.assertGreater(item.economic_score, 0)
        self.assertIn("مصدر رسمي", item.reasons)
        self.assertTrue(is_economic(item))

    def test_journalistic_economic_passes(self):
        item = make("ارتفاع أسعار الخبز والمحروقات في أسواق دمشق",
                    official=False)
        self.assertGreater(item.economic_score, 0)
        self.assertTrue(is_economic(item))
        self.assertIn("نوع المصدر: صحفي (غير رسمي)", format_message(item))

    def test_message_uses_damascus_time_and_unknown_execution(self):
        item = make("المصرف المركزي يحدد سعر صرف الليرة أمام الدولار",
                    official=True)
        item.published = "2026-12-19T04:30:00+00:00"
        message = format_message(item)
        self.assertIn("نوع المصدر: رسمي", message)
        self.assertIn("وقت النشر: 2026-12-19 07:30 بتوقيت دمشق", message)
        self.assertIn("درجة التنفيذ: غير محددة بعد", message)


class DedupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SeenDB(Path(self.tmp.name) / "seen.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_link_duplicate(self):
        a = make("ارتفاع سعر الدولار في دمشق", "https://example.com/a")
        self.db.mark(a)
        b = make("عنوان مختلف تمامًا", "https://example.com/a")
        self.assertTrue(self.db.is_duplicate(b))

    def test_similar_title_duplicate(self):
        a = make("المصرف المركزي يحدد سعر صرف الليرة السورية", "https://example.com/a")
        self.db.mark(a)
        b = make("المصرف المركزي يحدّد سعر صرف الليرة السورية اليوم", "https://example.com/b")
        self.assertTrue(self.db.is_duplicate(b))

    def test_different_news_not_duplicate(self):
        a = make("ارتفاع أسعار القمح في الأسواق العالمية", "https://example.com/a")
        self.db.mark(a)
        b = make("افتتاح مطار حلب أمام الرحلات الدولية", "https://example.com/b")
        self.assertFalse(self.db.is_duplicate(b))


class FreshnessTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc)

    def item_at(self, minutes_ago):
        it = make("ارتفاع سعر الدولار في دمشق")
        it.published = format_datetime(self.now - timedelta(minutes=minutes_ago))
        return it

    def test_recent_is_fresh(self):
        self.assertTrue(is_fresh(self.item_at(10), self.now, 40))

    def test_old_is_rejected(self):
        # خبر أُرسل في دورة سابقة: عمره تجاوز النافذة فلا يتكرر
        self.assertFalse(is_fresh(self.item_at(90), self.now, 40))

    def test_missing_or_bad_date_rejected(self):
        it = make("ارتفاع سعر الدولار في دمشق")
        it.published = ""
        self.assertFalse(is_fresh(it, self.now, 40))
        it.published = "not a date"
        self.assertFalse(is_fresh(it, self.now, 40))

    def test_far_future_rejected_small_skew_ok(self):
        self.assertTrue(is_fresh(self.item_at(-10), self.now, 40))
        self.assertFalse(is_fresh(self.item_at(-180), self.now, 40))

    def test_zero_disables_guard(self):
        self.assertTrue(is_fresh(self.item_at(10000), self.now, 0))

    def test_parse_iso_and_rfc(self):
        self.assertIsNotNone(parse_published("2026-12-19T00:00:00+03:00"))
        self.assertIsNotNone(parse_published("Sat, 19 Dec 2026 00:00:00 +0300"))
        self.assertIsNone(parse_published(""))


if __name__ == "__main__":
    unittest.main()


from bot import fetch_all, fetch_source, is_protocol_only, parse_telegram_preview

TG_HTML = """
<div class="tgme_widget_message" data-post="SyCBOS/5801">
 <div class="tgme_widget_message_text js-message_text" dir="auto">المصرف المركزي يحدد سعر صرف الليرة<br/>تفاصيل إضافية</div>
 <time datetime="2026-12-19T04:30:00+00:00"></time></div>
<div class="tgme_widget_message" data-post="SyCBOS/5802">
 <div class="tgme_widget_message_text js-message_text" dir="auto">تهنئة بمناسبة عيد الميلاد المجيد</div>
 <time datetime="2026-12-19T04:35:00+00:00"></time></div>
"""


class TelegramSourceTest(unittest.TestCase):
    src = {"name": "مصرف سورية المركزي", "tier": 1, "official": True,
           "type": "telegram", "url": "https://t.me/s/SyCBOS"}

    def test_parse_preview(self):
        items = parse_telegram_preview(TG_HTML, self.src)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].link, "https://t.me/SyCBOS/5801")
        self.assertEqual(items[0].published, "2026-12-19T04:30:00+00:00")
        self.assertTrue(items[0].official)

    def test_official_item_is_economic(self):
        item = classify(parse_telegram_preview(TG_HTML, self.src)[0])
        self.assertTrue(is_economic(item))
        self.assertFalse(is_protocol_only(item))

    def test_protocol_only_excluded(self):
        item = classify(parse_telegram_preview(TG_HTML, self.src)[1])
        self.assertTrue(is_protocol_only(item))

    def test_protocol_with_strong_economics_kept(self):
        item = classify(Item(
            title="تهنئة: المصرف المركزي يخفض سعر صرف الليرة والدولار والفائدة والقروض",
            link="https://t.me/x/1", source="رسمي", tier=1, official=True))
        self.assertFalse(is_protocol_only(item))


class ParallelFetchTest(unittest.TestCase):
    def test_failing_source_isolated(self):
        bad = {"name": "معطوب", "type": "rss", "url": "https://invalid.invalid/feed"}
        with mock.patch("bot.urllib.request.urlopen",
                        side_effect=OSError("offline test double")):
            self.assertEqual(fetch_source(bad), [])
            self.assertEqual(fetch_all([bad, dict(bad, name="معطوب2")]), [])


import io
import json as _json
import os
from unittest import mock

from bot import TursoSeenDB, open_seen_db


class FakeTurso:
    """محاكاة pipeline API وحالات claimed/sent/failed في الذاكرة."""
    def __init__(self):
        self.rows = {}
        self.fail = False

    @staticmethod
    def _result(rows=None, affected=0):
        return {"cols": [], "rows": rows or [],
                "affected_row_count": affected}

    @staticmethod
    def _cells(values):
        return [{"type": "text", "value": value or ""} for value in values]

    def __call__(self, req, timeout=None):
        if self.fail:
            raise OSError("network down")
        payload = _json.loads(req.data)
        stmt = payload["requests"][0]["stmt"]
        sql, args = stmt["sql"], [a["value"] for a in stmt.get("args", [])]
        if sql.startswith(("CREATE TABLE", "ALTER TABLE")):
            result = self._result()
        elif sql.startswith("INSERT INTO seen") and "'claimed'" in sql:
            link_hash, title, link, seen_at, claimed_at, payload, cutoff = args
            row = self.rows.get(link_hash)
            can_claim = (
                row is None or row["status"] == "failed" or
                (row["status"] == "claimed" and
                 (not row["claimed_at"] or row["claimed_at"] <= cutoff)))
            if not can_claim:
                result = self._result(affected=0)
            else:
                attempts = 1 if row is None else row["attempts"] + 1
                self.rows[link_hash] = {
                    "title_norm": title, "link": link, "seen_at": seen_at,
                    "status": "claimed", "claimed_at": claimed_at,
                    "sent_at": None, "attempts": attempts, "last_error": None,
                    "payload": payload,
                }
                result = self._result(affected=1)
        elif sql.startswith("INSERT INTO seen") and "'sent'" in sql:
            link_hash, title, link, seen_at, sent_at, payload = args
            row = self.rows.get(link_hash, {"attempts": 1})
            row.update({
                "title_norm": title, "link": link, "seen_at": seen_at,
                "status": "sent", "sent_at": sent_at, "last_error": None,
                "payload": payload,
            })
            row.setdefault("claimed_at", None)
            self.rows[link_hash] = row
            result = self._result(affected=1)
        elif sql.startswith("INSERT INTO seen") and "'failed'" in sql:
            link_hash, title, link, seen_at, claimed_at, error, payload = args
            row = self.rows.get(link_hash, {"attempts": 1})
            row.update({
                "title_norm": title, "link": link, "seen_at": seen_at,
                "status": "failed", "claimed_at": claimed_at,
                "sent_at": None, "last_error": error, "payload": payload,
            })
            self.rows[link_hash] = row
            result = self._result(affected=1)
        elif sql.startswith("SELECT status, claimed_at"):
            row = self.rows.get(args[0])
            rows = ([self._cells([row["status"], row["claimed_at"]])]
                    if row else [])
            result = self._result(rows=rows)
        elif sql.startswith("SELECT payload, status, claimed_at"):
            rows = [self._cells([row.get("payload"), row["status"],
                                 row["claimed_at"]])
                    for row in self.rows.values()
                    if row["status"] in ("failed", "claimed")]
            result = self._result(rows=rows)
        elif sql.startswith("SELECT link_hash, title_norm, status, claimed_at"):
            rows = [self._cells([link_hash, row["title_norm"], row["status"],
                                 row["claimed_at"]])
                    for link_hash, row in self.rows.items()]
            result = self._result(rows=rows)
        else:
            raise AssertionError(sql)
        body = _json.dumps({"results": [
            {"type": "ok", "response": {"type": "execute", "result": result}},
            {"type": "ok", "response": {"type": "close"}}]}).encode()
        return io.BytesIO(body)


class TursoTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeTurso()
        self.db = TursoSeenDB("libsql://test.turso.io", "fake-token",
                              opener=self.fake)

    def test_claim_then_duplicate_rejected(self):
        item = make("ارتفاع سعر الدولار في دمشق", "https://example.com/a")
        self.assertTrue(self.db.claim(item))
        self.assertFalse(self.db.claim(item))

    def test_similar_title_duplicate(self):
        self.db.claim(make("المصرف المركزي يحدد سعر صرف الليرة السورية",
                           "https://example.com/a"))
        other = make("المصرف المركزي يحدّد سعر صرف الليرة السورية اليوم",
                     "https://example.com/b")
        self.assertTrue(self.db.is_duplicate(other))

    def test_failed_delivery_can_be_retried_then_sent_blocks(self):
        item = make("ارتفاع سعر الدولار في دمشق", "https://example.com/retry")
        self.assertTrue(self.db.claim(item))
        self.db.mark_failed(item)
        self.assertEqual(self.db.delivery_status(item), "failed")
        self.assertTrue(self.db.is_retry(item))
        self.assertFalse(self.db.is_duplicate(item))
        self.assertEqual([pending.link for pending in self.db.pending_retries()],
                         [item.link])
        self.assertTrue(self.db.claim(item))
        self.db.mark_sent(item)
        self.assertEqual(self.db.delivery_status(item), "sent")
        self.assertTrue(self.db.is_duplicate(item))
        self.assertFalse(self.db.claim(item))

    def test_stale_claim_can_be_recovered(self):
        item = make("ارتفاع سعر الدولار في دمشق", "https://example.com/stale")
        self.assertTrue(self.db.claim(item))
        row = next(iter(self.fake.rows.values()))
        row["claimed_at"] = "2026-01-01T00:00:00+00:00"
        self.assertTrue(self.db.is_retry(item))
        self.assertFalse(self.db.is_duplicate(item))
        self.assertTrue(self.db.claim(item))

    def test_fallback_when_env_missing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsInstance(open_seen_db(), SeenDB)

    def test_fallback_when_connection_fails(self):
        env = {"TURSO_DATABASE_URL": "libsql://x.turso.io",
               "TURSO_AUTH_TOKEN": "fake"}
        with mock.patch.dict(os.environ, env), \
                mock.patch("bot.urllib.request.urlopen",
                           side_effect=OSError("down")):
            self.assertIsInstance(open_seen_db(), SeenDB)


from bot import parse_ssf_html, passes_freshness


class RequireEconomicTest(unittest.TestCase):
    def presidency(self, title, summary=""):
        return classify(Item(
            title=title, link="https://t.me/SyPresidency/1",
            source="رئاسة الجمهورية العربية السورية", tier=1,
            summary=summary, official=True, require_economic=True))

    def test_purely_political_presidency_rejected(self):
        item = self.presidency(
            "استقبل السيد الرئيس أحمد الشرع اليوم في قصر الشعب بدمشق "
            "وزيرة الخارجية والشؤون الأوروبية")
        self.assertEqual(item.score, 0)
        self.assertFalse(is_economic(item))

    def test_economic_presidency_passes(self):
        item = self.presidency(
            "ترأس السيد الرئيس اجتماع المجلس الأعلى للتنمية الاقتصادية "
            "لمناقشة الاستثمار والطاقة والصناعة")
        self.assertTrue(is_economic(item))
        self.assertIn("مصدر رسمي", item.reasons)

    def test_tender_announcement_passes(self):
        item = classify(Item(
            title="#إعلان_مناقصة_داخلية_بالسرعة_الكلية",
            link="https://t.me/SyrianGASP/1",
            source="المؤسسة العامة للإمداد والتوريد", tier=1,
            summary="تعلن المؤسسة عن تلقي عروض من الشركات والموردين",
            official=True, require_economic=True))
        self.assertTrue(is_economic(item))

    def test_official_without_flag_still_requires_economic_content(self):
        item = classify(Item(
            title="بيان صادر عن الوزارة", link="https://t.me/x/2",
            source="وزارة", tier=1, official=True))
        self.assertEqual(item.economic_score, 0)
        self.assertFalse(is_economic(item))


SSF_HTML = """
<section><a class="mc-feature" href="/ar/media-center/jahez-27-youth-employment">
 <div><p class="meta"><time datetime="2026-12-13">13 كانون الأول 2026</time></p>
 <h2>الصندوق السيادي السوري يطلق «جاهز 27» لتعزيز جاهزية الشباب لسوق العمل</h2>
 <p class="lead">أطلق الصندوق مبادرة جاهز 27 بالتعاون مع مؤسسة سند.</p></div></a>
<div class="mc-grid">
 <a class="mc-card" href="/ar/media-center/daraya-national-hospital-rehabilitation">
  <p class="meta"><span class="cat">اتفاقيات</span>
  <time datetime="2026-12-06">6 كانون الأول 2026</time></p>
  <h3>الصندوق السيادي السوري يباشر أعمال تطوير وتأهيل مستشفى داريا الوطني</h3>
  <p>باشر الصندوق عبر قطاعه الطبي أعمال التأهيل.</p></a>
 <a class="mc-card" href="/ar/media-center/daraya-national-hospital-rehabilitation">
  <h3>تكرار يجب أن يُحذف</h3></a>
 <a href="/ar/media-center">المركز الإعلامي</a>
</div></section>
"""


class SsfParseTest(unittest.TestCase):
    src = {"name": "الصندوق السيادي السوري", "tier": 1, "official": True,
           "type": "html_ssf", "fresh_exempt": True,
           "url": "https://www.ssf.gov.sy/ar/media-center"}

    def test_parse_cards(self):
        items = parse_ssf_html(SSF_HTML, self.src)
        self.assertEqual(len(items), 2)
        self.assertEqual(
            items[0].link,
            "https://www.ssf.gov.sy/ar/media-center/jahez-27-youth-employment")
        self.assertEqual(items[0].published, "2026-12-13T00:00:00+00:00")
        self.assertIn("جاهز 27", items[0].title)
        self.assertIn("مؤسسة سند", items[0].summary)
        self.assertTrue(items[0].official)
        self.assertTrue(items[0].fresh_exempt)
        self.assertEqual(items[1].published, "2026-12-06T00:00:00+00:00")


class FreshExemptTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
        self.item = classify(Item(
            title="الصندوق السيادي السوري يطلق مبادرة استثمار جديدة",
            link="https://www.ssf.gov.sy/ar/media-center/x",
            source="الصندوق السيادي السوري", tier=1, official=True,
            fresh_exempt=True, published="2026-12-17T12:00:00+00:00"))
        self.tmp = tempfile.TemporaryDirectory()
        self.local = SeenDB(Path(self.tmp.name) / "seen.db")
        self.turso = TursoSeenDB("libsql://test.turso.io", "fake-token",
                                 opener=FakeTurso())

    def tearDown(self):
        self.tmp.cleanup()

    def test_exempt_only_with_turso(self):
        # خبر معفى عمره يومان: يمر مع Turso (منع تكرار دائم) ويُحجب مع المحلي
        self.assertTrue(passes_freshness(self.item, self.turso, self.now, 40))
        self.assertFalse(passes_freshness(self.item, self.local, self.now, 40))

    def test_exempt_archive_blocked_even_with_turso(self):
        # خبر معفى عمره 6 أيام يتجاوز حد الإعفاء المطلق (3 أيام): يُحجب
        # حتى مع Turso، وبلا تاريخ صالح يُحجب أيضًا
        self.item.published = "2026-12-13T12:00:00+00:00"
        self.assertFalse(passes_freshness(self.item, self.turso, self.now, 40))
        self.item.published = ""
        self.assertFalse(passes_freshness(self.item, self.turso, self.now, 40))

    def test_non_exempt_old_blocked_even_with_turso(self):
        self.item.fresh_exempt = False
        self.assertFalse(passes_freshness(self.item, self.turso, self.now, 40))


from bot import has_syria_relevance


class SyriaRelevanceTest(unittest.TestCase):
    """خبر سوري فقط (تشديد 2026-12-23): الرسمي يمر كما هو، وكل مصدر
    آخر يحتاج ذكرًا صريحًا لسوريا؛ التأثير المتوقع وحده لا يكفي."""

    def test_foreign_egypt_news_rejected(self):
        item = make("البنك المركزي المصري يثبت أسعار الفائدة وسعر الدولار "
                    "أمام الجنيه في القاهرة", tier=2)
        self.assertGreaterEqual(item.score, 3)  # اقتصادي فعلًا
        self.assertFalse(has_syria_relevance(item))
        self.assertFalse(is_economic(item))

    def test_foreign_iran_economy_rejected(self):
        item = make("اقتصاد إيران ينكمش 10.8% والتضخم يرتفع في طهران",
                    tier=2)
        self.assertFalse(is_economic(item))

    def test_foreign_mentioning_syria_passes(self):
        item = make("اتفاق تجاري جديد يفتح أسواق العراق أمام الصادرات "
                    "السورية عبر معبر البوكمال", tier=2)
        self.assertTrue(has_syria_relevance(item))
        self.assertTrue(is_economic(item))

    def test_global_oil_and_gold_without_syria_rejected(self):
        # تشديد محمد 2026-12-23: أخبار التأثير المتوقع بلا ذكر سوريا لا تمر
        oil = make("أسعار النفط ترتفع وخام برنت يتجاوز 90 دولارًا "
                   "وسط مخاوف الإمدادات", tier=2)
        gold = make("أسعار الذهب تسجل مستوى قياسيًا جديدًا عند 2700 من الدولار للأوقية",
                    tier=2)
        sanctions = make("عقوبات جديدة على قطاع الطاقة وارتفاع أسعار الغاز",
                         tier=2)
        self.assertFalse(has_syria_relevance(oil))
        self.assertFalse(is_economic(oil))
        self.assertFalse(is_economic(gold))
        self.assertFalse(is_economic(sanctions))

    def test_global_news_mentioning_syria_passes(self):
        item = make("أسعار النفط ترتفع مع مخاوف الإمدادات عبر سوريا "
                    "وخام برنت يتجاوز 90 دولارًا", tier=2)
        self.assertTrue(has_syria_relevance(item))
        self.assertTrue(is_economic(item))

    def test_local_tier1_unchanged(self):
        # مصدر محلي غير رسمي يذكر الليرة (صلة صريحة) يمر
        item = make("المصرف المركزي يحدد سعر صرف الليرة أمام الدولار",
                    tier=1)
        self.assertTrue(has_syria_relevance(item))
        self.assertTrue(is_economic(item))

    def test_local_non_official_egypt_news_rejected(self):
        # بزنس2بزنس محلي غير رسمي: خبر مصر/البحر الأحمر بلا صلة يُرفض
        item = make("خسائر مصر من تراجع إيرادات قناة السويس والشحن "
                    "في البحر الأحمر تتجاوز 7 مليارات دولار", tier=1)
        self.assertFalse(has_syria_relevance(item))
        self.assertFalse(is_economic(item))
        egypt = make("البورصة المصرية ترتفع والأسهم القيادية تقود "
                     "المكاسب في القاهرة", tier=1)
        self.assertFalse(has_syria_relevance(egypt))
        self.assertFalse(is_economic(egypt))

    def test_local_non_official_syria_news_passes(self):
        item = make("أسعار الخبز والمحروقات ترتفع في أسواق دمشق وحلب",
                    tier=1)
        self.assertTrue(has_syria_relevance(item))
        self.assertTrue(is_economic(item))

    def test_official_passes_without_explicit_mention(self):
        # جهة رسمية سورية: تمر بطبيعتها ولو بلا ذكر صريح لسوريا
        item = classify(Item(
            title="إعلان مناقصة لتوريد القمح إلى المطاحن العامة",
            link="https://example.com/official", source="وزارة",
            tier=1, official=True))
        self.assertTrue(has_syria_relevance(item))
        self.assertTrue(is_economic(item))


from bot import run


class RunHealthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SeenDB(Path(self.tmp.name) / "seen.db")
        self.env = {
            "TELEGRAM_BOT_TOKEN": "test-token",
            "TELEGRAM_CHAT_ID": "test-chat",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def health(self, ok=1, failed=0):
        return {
            "sources_total": ok + failed,
            "sources_ok": ok,
            "sources_failed": failed,
            "failed_sources": ["معطوب"] if failed else [],
            "items_fetched": 1 if ok else 0,
        }

    def fresh_item(self, hours_ago=0):
        item = make("ارتفاع أسعار الخبز والمحروقات في أسواق دمشق",
                    "https://example.com/run-health")
        item.published = (
            datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        ).isoformat()
        return item

    def test_all_sources_failed_returns_failure(self):
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch("bot.load_sources", return_value=[{"name": "معطوب"}]), \
                mock.patch("bot.fetch_all_with_health",
                           return_value=([], self.health(ok=0, failed=1))), \
                mock.patch("bot.open_seen_db", return_value=self.db):
            self.assertEqual(run(False, 3, 20), 1)

    def test_send_failure_is_failed_state_and_retry_bypasses_freshness(self):
        item = self.fresh_item()
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch("bot.load_sources", return_value=[{"name": "مصدر"}]), \
                mock.patch("bot.fetch_all_with_health",
                           return_value=([item], self.health())), \
                mock.patch("bot.open_seen_db", return_value=self.db), \
                mock.patch("bot._paced_send", return_value=False):
            self.assertEqual(run(False, 3, 20), 1)
        self.assertEqual(self.db.delivery_status(item), "failed")

        # بعد ساعتين كان حارس الحداثة سيحجبه، لكن failed يبقى مؤهلًا
        # لإعادة المحاولة ضمن نافذة 24 ساعة.
        item.published = (
            datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        # المصدر لم يعد يعيد الخبر؛ payload المحفوظ يكفي لإعادة المحاولة.
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch("bot.load_sources", return_value=[{"name": "مصدر"}]), \
                mock.patch("bot.fetch_all_with_health",
                           return_value=([], self.health())), \
                mock.patch("bot.open_seen_db", return_value=self.db), \
                mock.patch("bot._paced_send", return_value=True) as send:
            self.assertEqual(run(False, 3, 20), 0)
            send.assert_called_once()
        self.assertEqual(self.db.delivery_status(item), "sent")

    def test_dry_run_does_not_mark_delivery_state(self):
        item = self.fresh_item()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("bot.load_sources", return_value=[{"name": "مصدر"}]), \
                mock.patch("bot.fetch_all_with_health",
                           return_value=([item], self.health())), \
                mock.patch("bot.open_seen_db", return_value=self.db):
            self.assertEqual(run(True, 3, 20), 0)
        self.assertIsNone(self.db.delivery_status(item))
