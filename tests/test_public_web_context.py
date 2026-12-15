import unittest
from unittest.mock import patch

from dem_bot.public_web_context import prepare


class PublicWebTests(unittest.TestCase):
    @patch('dem_bot.public_web_context.search_public')
    def test_weather_without_place_asks_before_network(self, search):
        self.assertIn('tỉnh/thành', prepare('Thời tiết hôm nay')['question'])
        search.assert_not_called()

    @patch('dem_bot.public_web_context.search_public')
    def test_ordinary_knowledge_does_not_search(self, search):
        self.assertIsNone(prepare('Giải thích hàm SUM'))
        search.assert_not_called()

    @patch('dem_bot.public_web_context.search_public', return_value=[])
    def test_no_sources_does_not_invent_answer(self, search):
        self.assertIn('Chưa tìm được nguồn', prepare('Thời tiết hôm nay tại Đà Nẵng')['question'])

    @patch('dem_bot.public_web_context.search_public')
    def test_sources_bounded_and_unsafe_links_removed(self, search):
        search.return_value = [
            {'href': 'javascript:alert(1)', 'body': 'bad'},
            {'href': 'https://example.com/weather', 'title': 'Weather', 'body': 'x' * 2000},
        ]
        result = prepare('Thời tiết hôm nay tại Đà Nẵng')
        self.assertEqual(len(result['sources']), 1)
        self.assertEqual(len(result['sources'][0]['snippet']), 800)
        self.assertIn('checked_at', result['context'])
