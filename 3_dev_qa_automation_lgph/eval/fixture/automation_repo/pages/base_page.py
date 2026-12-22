"""Base class for page objects: holds the Playwright page and opens a path relative to base_url."""
from playwright.sync_api import Page


class BasePage:
    path = "/"

    def __init__(self, page: Page):
        self.page = page

    def open(self):
        self.page.goto(self.path)
        return self
