// Checkout page: order summary and coupon field (feature DEMO-1).
// Elements: #coupon-code input, #apply-coupon button, #coupon-error message, #discount-line (hidden until a coupon
// is applied) with #applied-coupon, #discount-amount and #remove-coupon, #subtotal and #order-total.
// The cart is fixed in this demo shop: subtotal ₹4,000.
const SUBTOTAL = 4000;

// Coupon codes (case-insensitive). EXPIRED20 has expired; any other code is unknown.
const COUPONS = {
  SAVE10: { type: 'percent', value: 10 },     // 10% off -> ₹400
  SAVE25: { type: 'percent', value: 25 },     // 25% off -> ₹1,000
  FLAT500: { type: 'fixed', value: 500 },     // ₹500 off
  MEGA5000: { type: 'fixed', value: 5000 },   // ₹5,000 off: more than the subtotal, so the total stops at ₹0
  EXPIRED20: { type: 'percent', value: 20, expired: true },
};

let applied = [];  // codes currently applied: only one coupon per order

function discountFor(code) {
  const c = COUPONS[code];
  return c.type === 'percent' ? Math.round((SUBTOTAL * c.value) / 100) : Math.min(c.value, SUBTOTAL);
}

function render() {
  const discount = applied.reduce((sum, code) => sum + discountFor(code), 0);
  const total = Math.max(0, SUBTOTAL - discount);
  document.getElementById('subtotal').textContent = formatRupees(SUBTOTAL);
  document.getElementById('order-total').textContent = formatRupees(total);
  const line = document.getElementById('discount-line');
  if (applied.length) {
    document.getElementById('applied-coupon').textContent = applied.join(' + ');
    document.getElementById('discount-amount').textContent = formatRupees(Math.min(discount, SUBTOTAL));
    line.hidden = false;
  } else {
    line.hidden = true;
  }
}

function applyCoupon() {
  const input = document.getElementById('coupon-code');
  const error = document.getElementById('coupon-error');
  const code = input.value.trim().toUpperCase();
  const coupon = COUPONS[code];
  if (!coupon || coupon.expired) {
    show(error, 'This coupon is not valid');  // the total stays as it was
    return;
  }
  hide(error);
  // A second coupon replaces the first
  applied = [...applied, code];
  input.value = '';
  render();
}

function removeCoupon() {
  applied = [];
  render();
}

document.getElementById('apply-coupon').addEventListener('click', applyCoupon);
document.getElementById('remove-coupon').addEventListener('click', removeCoupon);
render();
