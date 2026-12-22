"""Sign-in page object (/login.html)."""
from playwright.sync_api import Locator

from pages.base_page import BasePage


class LoginPage(BasePage):
    path = "/login.html"

    @property
    def email(self) -> Locator:
        return self.page.locator("#email")

    @property
    def password(self) -> Locator:
        return self.page.locator("#password")

    @property
    def error(self) -> Locator:
        return self.page.locator("#login-error")

    @property
    def welcome(self) -> Locator:
        return self.page.locator("#welcome-message")

    def sign_in(self, email: str, password: str):
        self.email.fill(email)
        self.password.fill(password)
        self.page.locator("#login-button").click()
