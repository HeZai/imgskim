"""多轮示例将各张图片分别编码，再按每轮实际携带次数相加。"""

import unittest

from test_contracts import ROOT


class ReplayEstimateTests(unittest.TestCase):
    def test_both_readmes_use_the_same_binary_and_base64_estimate(self):
        # 前十轮各引入一张新图，其余轮次都保留十张。
        occurrences = sum(min(turn, 10) for turn in range(1, 31))
        self.assertEqual(occurrences, 255)
        for language in ("README.md", "README.zh-CN.md"):
            text = (ROOT / language).read_text()
            with self.subTest(document=language):
                sizes = []
                for kib in (5177, 508):
                    binary = kib * 1024
                    encoded = 4 * ((binary + 2) // 3)
                    sizes.append((binary, encoded))
                    row = f"| {kib:,} KiB | {binary:,} | {encoded:,} | {binary * occurrences / 1e6:,.1f} | {encoded * occurrences / 1e6:,.1f} |"
                    self.assertTrue(row in text, row)
                for original, compressed in zip(*sizes):
                    self.assertIn(f"{original * 10 / 1e6:.1f} → {compressed * 10 / 1e6:.1f} MB", text)
                self.assertIn(f"**{1 - 508 / 5177:.1%}**", text)
                self.assertIn("10 + 245 = 255", text)
