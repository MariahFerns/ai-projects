// Shared helpers for the Kirana Mart web shop pages.

// Money is shown in rupees with Indian digit grouping: 4000 -> "₹4,000", 150000 -> "₹1,50,000"
function formatRupees(amount) {
  return '₹' + Number(amount).toLocaleString('en-IN');
}

function show(el, text) {
  el.textContent = text;
  el.hidden = false;
}

function hide(el) {
  el.textContent = '';
  el.hidden = true;
}
