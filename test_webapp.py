import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import webapp as app


class SettlementTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "test.sqlite3"
        app.initialize(self.db)

    def test_calendar_boundaries(self):
        for close, expected in (
            ("2026-10-01", 400000), ("2026-10-21", 400000),
            ("2026-11-30", 200000), ("2026-12-31", 0),
        ):
            with self.subTest(close=close), closing(app.connect(self.db)) as conn:
                self.assertEqual(app.prepare(conn, "SUB-001", close)["refund_kopecks"], expected)

    def test_invalid_calendar_and_fractional_kopecks(self):
        for sid, start, end, close, price in (
            ("SUB-001", "2026-10-01", "2026-12-31", "2026-09-30", 1200000),
            ("SUB-001", "2026-10-02", "2026-12-31", "2026-10-21", 1200000),
            ("SUB-001", "2026-10-01", "2026-12-31", "2026-10-21", 1200001),
        ):
            with self.subTest(start=start, close=close, price=price), self.assertRaises(ValueError):
                app.calculate(sid, start, end, close, price)

    def test_preview_and_post(self):
        status, body = app.application(self.db, None, "test", "GET", "/calculate", {"id": "SUB-001"})
        self.assertEqual(status, 200)
        self.assertIn("К возврату 4 000,00", body)
        with closing(app.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM settlement").fetchone()[0], 0)
        data = {"csrf": "test", "id": "SUB-001", "date": "2026-10-21"}
        self.assertEqual(app.application(self.db, None, "test", "POST", "/post", data)[0], 303)
        with self.assertRaisesRegex(ValueError, "уже есть"):
            app.application(self.db, None, "test", "POST", "/post", data)

    def test_concurrent_post_is_unique(self):
        def attempt(_):
            try:
                app.post(self.db, "SUB-001", "2026-10-21")
            except ValueError as exc:
                self.assertIn("уже есть", str(exc))
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(attempt, range(2))), 1)
        with closing(app.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM settlement").fetchone()[0], 1)

    def test_explanation_and_model_unavailable(self):
        saved = app.post(self.db, "SUB-001", "2026-10-21")
        with closing(app.connect(self.db)) as conn:
            s = json.loads(conn.execute("SELECT payload FROM settlement").fetchone()[0])
        self.assertEqual(s, saved)
        with patch("webapp.request.urlopen", side_effect=TimeoutError):
            result = app.explain(s, "local-model")
        self.assertIn("Резервный режим", result["mode"])
        self.assertIn("4 000,00", result["text"])
        self.assertIn("Абонементы и разовые занятия", result["source"])
        s["refund_kopecks"] += 1
        with self.assertRaises(ValueError):
            app.explain(s)

    def test_models_wording_uses_saved_numbers_and_rules(self):
        s = app.post(self.db, "SUB-001", "2026-10-21")
        generated = "Месяц завершения оплачен полностью. За будущие месяцы возвращается половина стоимости."
        reply = {
            "done": True,
            "model": "qwen3:8b",
            "message": {"content": json.dumps({"explanation": generated}, ensure_ascii=False)},
        }
        with patch("webapp.request.urlopen") as mock_get:
            reader = mock_get.return_value.__enter__.return_value
            reader.read.return_value = json.dumps(reply).encode()
            result = app.explain(s, "qwen3:8b")
            self.assertEqual(result["model"], "qwen3:8b")
            self.assertIn(generated, result["text"])
            self.assertIn("4 000,00", result["text"])
            self.assertIn("За оставшиеся", result["rule_text"])

            reply["message"]["content"] = '{"explanation":"Сумма ошибочно изменена на 9000 рублей."}'
            reader.read.return_value = json.dumps(reply).encode()
            rejected = app.explain(s, "qwen3:8b")
            self.assertNotIn("model", rejected)
            self.assertIn("4 000,00", rejected["text"])
            self.assertNotIn("9000", rejected["text"])


if __name__ == "__main__":
    unittest.main()
