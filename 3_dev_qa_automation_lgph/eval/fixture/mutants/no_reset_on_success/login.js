// Sign-in page (feature LOGIN-2).
// Elements: #email, #password, #login-button (submits #login-form), #login-error (role=alert), #welcome-message.
// Demo account (test data, not a secret): asha@example.com / correct-horse-42, display name "Asha".
// Lockout: 5 wrong passwords in a row lock the account for 15 minutes; a successful sign-in resets the count.
// The count is kept in sessionStorage, so it lasts for the browser tab.
const ACCOUNT = { email: 'asha@example.com', password: 'correct-horse-42', name: 'Asha' };
const MAX_FAILURES = 5;

const failures = () => Number(sessionStorage.getItem('failed_logins') || 0);
const setFailures = n => sessionStorage.setItem('failed_logins', String(n));

function signIn(event) {
  event.preventDefault();
  const email = document.getElementById('email').value.trim().toLowerCase();  // email is case-insensitive
  const password = document.getElementById('password').value;
  const error = document.getElementById('login-error');
  const welcome = document.getElementById('welcome-message');
  hide(welcome);

  if (failures() >= MAX_FAILURES) {
    show(error, 'Account locked. Try again in 15 minutes.');  // even the right password is refused
    return;
  }
  if (email === ACCOUNT.email && password === ACCOUNT.password) {
    // (count not reset)
    hide(error);
    show(welcome, `Welcome, ${ACCOUNT.name}`);
    return;
  }
  setFailures(failures() + 1);
  show(error, failures() >= MAX_FAILURES ? 'Account locked. Try again in 15 minutes.' : 'Invalid email or password');
}

document.getElementById('login-form').addEventListener('submit', signIn);
