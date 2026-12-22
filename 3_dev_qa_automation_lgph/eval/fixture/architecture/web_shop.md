# Kirana Mart web shop: architecture

## Overview
Kirana Mart is a static web shop: each page is an HTML file with a JavaScript module next to it. There is no server-side code in this demo; all rules run in the browser. Pages are served from the shop's base URL (the `base_url` of the automation framework).

| Page | Path | Script | Feature |
|---|---|---|---|
| Checkout | `/checkout.html` | `checkout.js` | Order summary and coupon code |
| Sign in | `/login.html` | `login.js` | Email + password sign-in with lockout |
| Delivery options | `/shipping.html` | `shipping.js` | Shipping fee, express delivery, PIN code check |
| My orders | `/orders.html` | `orders.js` | Order list and cancellation |

`common.js` holds shared helpers: `formatRupees` (Indian digit grouping, e.g. ₹1,50,000) and `show`/`hide` for messages.

## Conventions
- Every element a test needs has a stable `id` (e.g. `#coupon-code`, `#order-total`). Rows in tables carry a `data-*` attribute with their business key (e.g. `tr[data-order-id="ORD-1001"]`).
- Error messages use `role="alert"`; status messages use `role="status"`.
- Money is always shown with the rupee sign and Indian grouping.
- Confirmation steps use the browser's native `window.confirm` dialog.

## Session state
Sign-in failures are counted in `sessionStorage` (per browser tab). A new browser context starts clean.
