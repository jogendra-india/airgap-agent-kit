import unittest

from prices import apply_discount, total


class PricesTest(unittest.TestCase):
    def test_discount_is_a_percentage(self):
        self.assertEqual(apply_discount(200, 10), 180)

    def test_total(self):
        items = [{"price": 2.5, "qty": 4}, {"price": 10, "qty": 1}]
        self.assertEqual(total(items, discount=50), 10)

    def test_no_discount(self):
        self.assertEqual(total([{"price": 3, "qty": 3}]), 9)


if __name__ == "__main__":
    unittest.main()
