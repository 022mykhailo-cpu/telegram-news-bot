import os
import tempfile
import unittest
from unittest.mock import patch
from io import BytesIO

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("CHANNEL_ID", "@test-channel")

import bot


class NewsBotTests(unittest.TestCase):
    def item(self, uid, title, link="https://example.com/story", published=0):
        return {
            "id": uid,
            "title": title,
            "description": "Опис новини",
            "link": link,
            "normalized_link": bot.normalize_url(link),
            "source": "Тестове джерело",
            "published": published,
        }

    def test_clean_text_removes_markup_and_collapses_whitespace(self):
        self.assertEqual(bot.clean_text("<b>Новина</b>   дня"), "Новина дня")

    def test_normalize_url_removes_tracking_and_fragment(self):
        self.assertEqual(
            bot.normalize_url("HTTPS://Example.com/story/?utm_source=x&b=2#top"),
            "https://example.com/story?b=2",
        )

    def test_legacy_guid_is_still_recognized(self):
        item = self.item("old-rss-guid", "Уряд ухвалив нове рішення щодо підтримки фермерів")
        candidates, duplicates = bot.filter_new_groups(
            [[item]], {"old-rss-guid"}, []
        )
        self.assertEqual(candidates, [])
        self.assertEqual(duplicates, [[item]])

    def test_tracking_url_variation_has_same_alias(self):
        first = self.item("guid-a", "Заголовок новини", "https://example.com/story?utm_source=rss")
        second = self.item("guid-b", "Інший заголовок", "https://example.com/story#section")
        self.assertIn(bot.normalize_url(first["link"]), bot.item_aliases(second))

    def test_republished_title_with_new_guid_is_skipped(self):
        item = self.item(
            "new-rss-guid",
            "Уряд ухвалив нове рішення щодо підтримки українських фермерів",
        )
        candidates, duplicates = bot.filter_new_groups(
            [[item]], set(),
            ["Уряд ухвалив нове рішення щодо підтримки українських фермерів"],
        )
        self.assertEqual(candidates, [])
        self.assertEqual(len(duplicates), 1)

    def test_unrelated_story_is_not_skipped_by_title_history(self):
        item = self.item("fresh", "Збірна України перемогла суперника у фіналі турніру")
        candidates, duplicates = bot.filter_new_groups(
            [[item]], set(),
            ["Уряд ухвалив нове рішення щодо підтримки українських фермерів"],
        )
        self.assertEqual(candidates, [[item]])
        self.assertEqual(duplicates, [])

    def test_similar_items_from_different_feeds_are_grouped(self):
        one = self.item("one", "Україна отримала нову допомогу від міжнародних партнерів")
        two = self.item("two", "Україна отримала нову допомогу від партнерів")
        groups = bot.group_similar([one, two])
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 2)

    def test_different_stories_are_not_grouped(self):
        one = self.item("one", "Україна отримала нову допомогу від партнерів")
        two = self.item("two", "Синоптики прогнозують потепління наступного тижня")
        self.assertEqual(len(bot.group_similar([one, two])), 2)

    def test_newest_item_is_first_inside_group(self):
        older = self.item("old", "Україна отримала нову допомогу від партнерів", published=10)
        newer = self.item("new", "Україна отримала нову допомогу від партнерів", published=20)
        group = bot.group_similar([older, newer])[0]
        self.assertEqual(group[0]["id"], "new")

    def test_save_json_replaces_file_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            bot.save_json(path, {"ok": True})
            self.assertEqual(bot.load_json(path, {}), {"ok": True})
            self.assertFalse(os.path.exists(path + ".tmp"))

    def test_parse_rss_feed(self):
        xml = """<?xml version='1.0'?><rss><channel><item>
        <title>Тестова новина</title><link>https://example.com/1</link>
        <guid>guid-1</guid><description>Опис</description>
        <pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate>
        </item></channel></rss>""".encode("utf-8")
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, limit):
                return xml
        with patch("bot.urllib.request.urlopen", return_value=FakeResponse()):
            items = bot.parse_feed("Тест", "https://example.com/rss")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "guid-1")
        self.assertEqual(items[0]["title"], "Тестова новина")
        self.assertGreater(items[0]["published"], 0)


if __name__ == "__main__":
    unittest.main()
