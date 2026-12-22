"""Hand-written tests for the four stories: proof that the fixture shop meets every acceptance criterion and that
each planted bug is detectable. The evaluation runs these first (eval/run_eval.py --check-fixture)."""
from playwright.sync_api import Page, expect

from pages.login_page import LoginPage


# ---- DEMO-1 coupon
def apply(page: Page, code: str):
    page.locator("#coupon-code").fill(code)
    page.locator("#apply-coupon").click()


def test_demo1_ac1_percentage(page: Page):
    page.goto("/checkout.html")
    apply(page, "SAVE10")
    expect(page.locator("#discount-line")).to_be_visible()
    expect(page.locator("#order-total")).to_have_text("₹3,600")


def test_demo1_ac2_fixed_never_below_zero(page: Page):
    page.goto("/checkout.html")
    apply(page, "FLAT500")
    expect(page.locator("#order-total")).to_have_text("₹3,500")
    apply(page, "MEGA5000")
    expect(page.locator("#order-total")).to_have_text("₹0")


def test_demo1_ac3_invalid(page: Page):
    page.goto("/checkout.html")
    apply(page, "EXPIRED20")
    expect(page.locator("#coupon-error")).to_have_text("This coupon is not valid")
    expect(page.locator("#order-total")).to_have_text("₹4,000")


def test_demo1_ac4_second_replaces_first(page: Page):
    page.goto("/checkout.html")
    apply(page, "SAVE10")
    apply(page, "FLAT500")
    expect(page.locator("#order-total")).to_have_text("₹3,500")


def test_demo1_ac5_remove(page: Page):
    page.goto("/checkout.html")
    apply(page, "SAVE25")
    page.locator("#remove-coupon").click()
    expect(page.locator("#order-total")).to_have_text("₹4,000")
    expect(page.locator("#discount-line")).to_be_hidden()


# ---- LOGIN-2 lockout
def test_login2_ac1_success(page: Page, demo_user):
    login = LoginPage(page).open()
    login.sign_in(demo_user.email, demo_user.password)
    expect(login.welcome).to_have_text("Welcome, Asha")


def test_login2_ac2_wrong_password(page: Page, demo_user):
    login = LoginPage(page).open()
    login.sign_in(demo_user.email, "wrong")
    expect(login.error).to_have_text("Invalid email or password")


def test_login2_ac3_lockout(page: Page, demo_user):
    login = LoginPage(page).open()
    for _ in range(5):
        login.sign_in(demo_user.email, "wrong")
    expect(login.error).to_have_text("Account locked. Try again in 15 minutes.")
    login.sign_in(demo_user.email, demo_user.password)
    expect(login.error).to_have_text("Account locked. Try again in 15 minutes.")
    expect(login.welcome).to_be_hidden()


def test_login2_ac4_success_resets(page: Page, demo_user):
    login = LoginPage(page).open()
    for _ in range(4):
        login.sign_in(demo_user.email, "wrong")
    login.sign_in(demo_user.email, demo_user.password)
    for _ in range(4):
        login.sign_in(demo_user.email, "wrong")
    expect(login.error).to_have_text("Invalid email or password")


def test_login2_ac5_email_case(page: Page, demo_user):
    login = LoginPage(page).open()
    login.sign_in(demo_user.email.upper(), demo_user.password)
    expect(login.welcome).to_have_text("Welcome, Asha")


# ---- SHIP-3 shipping
def check(page: Page, quantity: int, pin: str, express: bool = False):
    page.goto("/shipping.html")
    page.locator("#quantity").fill(str(quantity))
    page.locator("#pincode").fill(pin)
    if express:
        page.locator("#express").check()
    page.locator("#check-delivery").click()


def test_ship3_ac1_free_at_999(page: Page):
    check(page, 3, "560001")
    expect(page.locator("#shipping-fee")).to_have_text("Free")


def test_ship3_ac2_fee_below(page: Page):
    check(page, 2, "560001")
    expect(page.locator("#shipping-fee")).to_have_text("₹49")


def test_ship3_ac3_express(page: Page):
    check(page, 3, "560001", express=True)
    expect(page.locator("#express-fee")).to_have_text("₹99")
    expect(page.locator("#order-total")).to_have_text("₹1,098")


def test_ship3_ac4_bad_pin(page: Page):
    check(page, 1, "5600")
    expect(page.locator("#pincode-error")).to_have_text("Enter a valid 6-digit PIN code")
    expect(page.locator("#delivery-summary")).to_be_hidden()


def test_ship3_ac5_not_served(page: Page):
    check(page, 1, "912345")
    expect(page.locator("#pincode-error")).to_have_text("We don't deliver to this PIN code yet")


# ---- CANCEL-4 cancellation
def row(page: Page, order_id: str):
    return page.locator(f'tr[data-order-id="{order_id}"]')


def test_cancel4_ac1_recent_placed(page: Page):
    page.goto("/orders.html")
    expect(row(page, "ORD-1001").locator(".cancel-order")).to_be_visible()
    expect(row(page, "ORD-1005").locator(".cancel-order")).to_be_visible()


def test_cancel4_ac2_no_button(page: Page):
    page.goto("/orders.html")
    for order_id in ("ORD-1002", "ORD-1003", "ORD-1004"):
        expect(row(page, order_id).locator(".cancel-order")).to_have_count(0)


def test_cancel4_ac3_dismiss(page: Page):
    page.goto("/orders.html")
    messages = []
    page.once("dialog", lambda d: (messages.append(d.message), d.dismiss()))
    row(page, "ORD-1001").locator(".cancel-order").click()
    assert messages == ["Cancel order ORD-1001?"]
    expect(row(page, "ORD-1001").locator(".status")).to_have_text("Placed")


def test_cancel4_ac4_confirm(page: Page):
    page.goto("/orders.html")
    page.once("dialog", lambda d: d.accept())
    row(page, "ORD-1001").locator(".cancel-order").click()
    expect(row(page, "ORD-1001").locator(".status")).to_have_text("Cancelled")
    expect(page.locator("#refund-message")).to_have_text("Refund of ₹2,499 initiated")
