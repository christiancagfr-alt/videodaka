import unittest
from app.classification import classify


class ClassificationTests(unittest.TestCase):
    def test_testimony_with_possessive(self):
        for title in ('基督徒的經歷見證　第1529期《盡接待本分的那段日子》',
                      '基督徒的经历见证 第1529期'):
            self.assertEqual(classify(title, '全能神教會'), '生命经历')
            self.assertEqual(classify(visual=title), '生命经历')

    def test_cover_and_frame_labels(self):
        for text, expected in [
            ('福 音 電 影《归途》', '电影'), ('基督教福音电影', '电影'),
            ('新時代報導', '新时代报道'), ('教會詩歌', '诗歌舞蹈'),
            ('基督徒經歷見證', '生命经历'), ('信仰求真', '信仰求真'),
            ('福音电影\n精彩片段', '精彩片段'), ('今天看了一部福音电影', ''),
            ('他在唱诗歌', ''), ('电影', '')]:
            with self.subTest(text=text):
                self.assertEqual(classify(visual=text), expected)
        self.assertEqual(classify('福音电影《归途》'), '电影')

    def test_rules(self):
        for title, channel, expected in [
            ('专题', '新時代報道', '新时代报道'),
            ('基督徒經歷見證《我的故事》', '', '生命经历'),
            ('基督徒经历见证 我听了一首诗歌', '', '生命经历'),
            ('教會詩歌', '', '诗歌舞蹈'),
            ('基督教舞蹈', '', '诗歌舞蹈'),
            ('神话语朗诵', '', '朗诵视频'),
            ('新时代的故事', '全能神教會', ''),
            ('第七卷 關於追求真理', '', '')]:
            with self.subTest(title=title):
                self.assertEqual(classify(title, channel), expected)
        self.assertEqual(classify(visual='全 能 神 話 語 朗 衣'), '朗诵视频')
        self.assertEqual(classify(visual='全能神話語'), '')
