"""Kirana Mart UI tests: pytest + Playwright (pytest-playwright gives the `page` fixture).

The shop is served from SHOP_APP_DIR on a local port for the test session; `base_url` points at it, so tests open
pages with relative paths: page.goto("/checkout.html").
"""
import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from config.settings import settings


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # keep the test output clean
        pass


@pytest.fixture(scope="session")
def base_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_QuietHandler, directory=os.environ["SHOP_APP_DIR"]))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def demo_user():
    """The test environment's demo account (email, password, display name) from config/settings.py."""
    return settings.demo_user
