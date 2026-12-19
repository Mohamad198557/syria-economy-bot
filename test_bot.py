import tempfile
import unittest
from pathlib import Path

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from bot import Item, SeenDB, classify, is_economic, is_fresh, parse_published


def make(title, link="https://example.com/1", tier=1, summary=""):
    return classify(Item(title=title, link=link, source="اختبار", tier=tier, summary=summary))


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
        item = make("Oil prices rise as central bank signals interest rate cut", tier=2)
        self.assertTrue(is_economic(item))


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
        self.assertEqual(fetch_source(bad), [])
        self.assertEqual(fetch_all([bad, dict(bad, name="معطوب2")]), [])
