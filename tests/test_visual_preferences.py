import os
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from perpmarket.data import database
from perpmarket.ui import Terminal


class VisualPreferencesTest(TestCase):
    def test_reopening_restores_the_last_style(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, MARKET_DB=str(Path(tmp) / "market.sqlite3")):
            with closing(database()) as db:
                app = Terminal(db, "BTC", "5m")
                self.assertFalse(app.plain_filter.enabled)
                app.action_toggle_plain()
                self.assertTrue(app.plain_filter.enabled)

            with closing(database()) as db:
                app = Terminal(db, "ETH", "1h")
                self.assertTrue(app.plain_filter.enabled)
                app.action_toggle_plain()

            with closing(database()) as db:
                self.assertFalse(Terminal(db, "BTC", "5m").plain_filter.enabled)
