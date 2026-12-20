import unittest

from stock import Request, date, once, prepare, replace


class Cases(unittest.TestCase):
    today = date(2026, 12, 20)
    r = Request(150, ((200, 50),), 8900, True, True, True)

    def msg(self, **kw):
        return prepare(replace(self.r, **kw), self.today)

    def test_full(self):
        self.assertIn("13350,00", self.msg())
        self.assertNotIn("Можете приехать", self.msg())

    def test_partial(self):
        s = self.msg(reels=((200, 100),), pickup_confirmed=True)
        for t in ["100 из 150", "8900,00", "Можете приехать", "50 м уточните"]:
            self.assertIn(t, s)

    def test_zero(self):
        self.assertIn("нет", self.msg(reels=()))

    def test_arrival(self):
        self.assertIn(
            "25.12.2026", self.msg(reels=(), delivery=date(2026, 12, 25), confirmed_incoming=150)
        )

    def test_uncertain_arrival(self):
        self.assertNotIn("Ожидаем", self.msg(reels=(), delivery=date(2026, 12, 25)))

    def test_cut(self):
        self.assertIn("50 из 150", self.msg(reels=((50, 0),) * 3))
        self.assertIn("150 из 150", self.msg(reels=((50, 0),) * 3, continuous=False))

    def test_data(self):
        for kw in [
            dict(fresh=False),
            dict(authorised=False),
            dict(reels=None),
            dict(reels=((1, 2),)),
            dict(unit_price=-1),
        ]:
            self.assertEqual("Менеджеру", self.msg(**kw))

    def test_ambiguous(self):
        self.assertIn("Уточните", self.msg(sku_verified=False))

    def test_flags(self):
        self.assertEqual("Менеджеру", self.msg(authorised="false"))
        self.assertNotIn("Можете приехать", self.msg(pickup_confirmed="false"))

    def test_duplicate(self):
        seen = set()
        for company in ["A", "B"]:
            key = (company, "email", "inbox", "1")
            self.assertTrue(once(seen, key, self.r, self.today))
            self.assertIsNone(once(seen, key, self.r, self.today))
