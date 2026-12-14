"""网格与"左上贪心"落位的基础测试。"""

import unittest

from nte_auction.auction.grid import Grid


class GridTest(unittest.TestCase):
    def test_row_major_first_fit(self):
        g = Grid(4, 4)
        g.place(1, 3)                              # 占 (0,0)-(0,2)
        self.assertEqual(g.first_fit(2, 2), (1, 0))  # 第 0 行放不下 2 行 → 到第 1 行
        g.place(2, 2)                              # 占 (1,0)-(2,1)
        self.assertEqual(g.first_fit(1, 1), (0, 3))

    def test_full_grid(self):
        g = Grid(2, 2)
        for _ in range(4):
            self.assertIsNotNone(g.place(1, 1))
        self.assertIsNone(g.place(1, 1))
        self.assertEqual(g.free_cells, 0)

    def test_out_of_bounds(self):
        g = Grid(4, 4)
        self.assertIsNone(g.place(3, 5))  # 宽超过列数
        self.assertEqual(g.first_fit(2, 4), (0, 0))


if __name__ == "__main__":
    unittest.main()
