import os
import unittest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("CHANNEL_ID", "@test-channel")

import bot


class NewsProcessingTests(unittest.TestCase):
    def test_category_detection(self):
        self.assertEqual(bot.classify({"title": "Нові технології штучного інтелекту", "description": ""}), "Технології")

    def test_urgent_detection(self):
        self.assertTrue(bot.is_urgent({"title": "Повітряна тривога в області", "description": ""}))

    def test_duplicate_similarity(self):
        self.assertGreaterEqual(
            bot.similarity("Україна отримала нову допомогу від партнерів",
                           "Україна отримала нову допомогу від міжнародних партнерів"),
            0.68,
        )

    def test_grouping(self):
        items = [
            {"id": "a", "title": "Україна отримала нову допомогу від партнерів"},
            {"id": "b", "title": "Україна отримала нову допомогу від міжнародних партнерів"},
            {"id": "c", "title": "Зміни погоди очікуються наступного тижня"},
        ]
        groups = bot.group_similar(items)
        self.assertEqual(len(groups), 2)

    def test_group_is_skipped_if_any_member_was_seen(self):
        items = [
            {"id": "already-published", "title": "Однаковий заголовок новини"},
            {"id": "new-feed-copy", "title": "Однаковий заголовок новини"},
            {"id": "brand-new", "title": "Інша зовсім нова подія"},
        ]
        groups = [[items[0], items[1]], [items[2]]]
        seen = {bot.canonical_id(items[0])}
        fresh, duplicates = bot.select_new_groups(groups, seen)
        self.assertEqual(fresh, [[items[2]]])
        self.assertIn(bot.canonical_id(items[1]), seen)
        self.assertGreaterEqual(duplicates, 1)

    def test_duplicate_headline_is_caught_across_different_rss_ids(self):
        old_item = {
            "id": "old-rss-guid",
            "title": "Уряд ухвалив нове рішення щодо підтримки українських фермерів",
        }
        republished_item = {
            "id": "new-rss-guid",
            "title": "Уряд ухвалив нове рішення щодо підтримки фермерів українських",
        }
        fresh, duplicates = bot.select_new_groups(
            [[republished_item]], set(), [old_item["title"]]
        )
        self.assertEqual(fresh, [])
        self.assertGreaterEqual(duplicates, 1)

    def test_different_story_is_not_blocked_by_title_history(self):
        item = {
            "id": "new-story",
            "title": "Збірна України перемогла суперника у фіналі турніру",
        }
        fresh, _ = bot.select_new_groups(
            [[item]], set(),
            ["Уряд ухвалив нове рішення щодо підтримки українських фермерів"],
        )
        self.assertEqual(fresh, [[item]])

    def test_empty_digest_is_not_created(self):
        self.assertIsNone(bot.make_digest([], "2026-12-18"))

    def test_digest_stays_under_telegram_limit(self):
        items = [
            {"title": "Новина " + ("дуже довгий текст " * 80),
             "category": "Україна", "link": "https://example.com/" + ("a" * 700)}
            for _ in range(12)
        ]
        digest = bot.make_digest(items, "2026-12-18")
        self.assertLessEqual(len(digest), 4096)

    def test_news_message_stays_under_telegram_limit(self):
        item = {
            "id": "long",
            "title": "Заголовок " + ("дуже довгий " * 100),
            "description": "Опис " + ("текст новини " * 200),
            "link": "https://example.com/" + ("a" * 2000),
            "source": "Джерело " + ("назва " * 30),
        }
        message = bot.format_news([item])
        self.assertLessEqual(len(message), 4096)


if __name__ == "__main__":
    unittest.main()
