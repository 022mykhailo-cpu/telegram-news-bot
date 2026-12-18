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
            {"title": "Україна отримала нову допомогу від партнерів"},
            {"title": "Україна отримала нову допомогу від міжнародних партнерів"},
            {"title": "Зміни погоди очікуються наступного тижня"},
        ]
        groups = bot.group_similar(items)
        self.assertEqual(len(groups), 2)


if __name__ == "__main__":
    unittest.main()
