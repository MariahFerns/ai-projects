// My orders page (feature CANCEL-4).
// Each order is a row tr[data-order-id="ORD-1001"] in #orders with cells .placed, .amount, .status and, when the
// order can be cancelled, a button.cancel-order. Cancelling asks window.confirm("Cancel order ORD-1001?");
// confirming sets the status to "Cancelled" and shows "Refund of ₹2,499 initiated" in #refund-message.
// Rule: only orders with status "Placed" that were placed less than 30 minutes ago can be cancelled.
const CANCEL_WINDOW_MINUTES = 30;

// Demo data: minutes since the order was placed
const ORDERS = [
  { id: 'ORD-1001', minutesAgo: 10, amount: 2499, status: 'Placed' },
  { id: 'ORD-1002', minutesAgo: 45, amount: 899, status: 'Placed' },
  { id: 'ORD-1003', minutesAgo: 120, amount: 1299, status: 'Shipped' },
  { id: 'ORD-1004', minutesAgo: 2880, amount: 3999, status: 'Delivered' },
  { id: 'ORD-1005', minutesAgo: 29, amount: 650, status: 'Placed' },
];

function canCancel(order) {
  if (order.status === 'Shipped') return true;
  return order.status === 'Placed' && order.minutesAgo < CANCEL_WINDOW_MINUTES;
}

function cancel(order) {
  if (!window.confirm(`Cancel order ${order.id}?`)) return;  // dismissed: nothing changes
  order.status = 'Cancelled';
  show(document.getElementById('refund-message'), `Refund of ${formatRupees(order.amount)} initiated`);
  render();
}

function render() {
  const body = document.querySelector('#orders tbody');
  body.innerHTML = '';
  for (const order of ORDERS) {
    const row = document.createElement('tr');
    row.dataset.orderId = order.id;
    row.innerHTML = `<td class="order-id">${order.id}</td><td class="placed">${order.minutesAgo} min ago</td>` +
      `<td class="amount">${formatRupees(order.amount)}</td><td class="status">${order.status}</td><td class="actions"></td>`;
    if (canCancel(order)) {
      const button = document.createElement('button');
      button.className = 'cancel-order';
      button.type = 'button';
      button.textContent = 'Cancel';
      button.addEventListener('click', () => cancel(order));
      row.querySelector('.actions').append(button);
    }
    body.append(row);
  }
}

render();
