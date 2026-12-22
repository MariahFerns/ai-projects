// Delivery options page (feature SHIP-3).
// Elements: #quantity (item price ₹333), #pincode, #express checkbox, #check-delivery button, #pincode-error,
// #delivery-summary (hidden until a valid PIN code is checked) with #subtotal, #shipping-fee ("Free" or "₹49"),
// #express-fee ("₹0" or "₹99") and #order-total.
const ITEM_PRICE = 333;
const FREE_SHIPPING_FROM = 999;   // subtotal of ₹999 or more ships free (3 items = ₹999)
const STANDARD_FEE = 49;
const EXPRESS_FEE = 99;           // added on top, whatever the subtotal

function checkDelivery() {
  const quantity = Math.max(1, Number(document.getElementById('quantity').value) || 1);
  const pin = document.getElementById('pincode').value.trim();
  const express = document.getElementById('express').checked;
  const error = document.getElementById('pincode-error');
  const summary = document.getElementById('delivery-summary');

  if (!/^\d{6}$/.test(pin)) {
    show(error, 'Enter a valid 6-digit PIN code');
    summary.hidden = true;
    return;
  }
  if (pin.startsWith('9')) {  // army postal service PINs: not served yet
    show(error, "We don't deliver to this PIN code yet");
    summary.hidden = true;
    return;
  }
  hide(error);
  const subtotal = quantity * ITEM_PRICE;
  const free = subtotal >= FREE_SHIPPING_FROM;
  const shipping = free ? 0 : STANDARD_FEE;
  const expressFee = express ? EXPRESS_FEE : 0;
  document.getElementById('subtotal').textContent = formatRupees(subtotal);
  document.getElementById('shipping-fee').textContent = free ? 'Free' : formatRupees(STANDARD_FEE);
  document.getElementById('express-fee').textContent = formatRupees(expressFee);
  document.getElementById('order-total').textContent = formatRupees(subtotal + shipping + expressFee);
  summary.hidden = false;
}

document.getElementById('check-delivery').addEventListener('click', checkDelivery);
