import tempfile
import unittest
from pathlib import Path

from bot import Item, SeenDB, classify, is_economic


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


if __name__ == "__main__":
    unittest.main()
