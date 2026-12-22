"""Every page of the shop loads and shows its heading."""
import pytest
from playwright.sync_api import Page, expect

from pages.login_page import LoginPage


@pytest.mark.smoke
@pytest.mark.parametrize("path,heading", [
    ("/checkout.html", "Checkout"),
    ("/login.html", "Sign in"),
    ("/shipping.html", "Delivery options"),
    ("/orders.html", "My orders"),
])
def test_page_loads(page: Page, path, heading):
    page.goto(path)
    expect(page.get_by_role("heading", level=1)).to_have_text(heading)


@pytest.mark.smoke
def test_demo_user_can_sign_in(page: Page, demo_user):
    login = LoginPage(page).open()
    login.sign_in(demo_user.email, demo_user.password)
    expect(login.welcome).to_have_text(f"Welcome, {demo_user.name}")
