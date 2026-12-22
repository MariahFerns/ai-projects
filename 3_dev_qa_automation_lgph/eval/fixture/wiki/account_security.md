# Account security rules (Security team)

- Five consecutive failed sign-ins lock the account for 15 minutes. While locked, even the correct password is refused.
- The failure counter resets after a successful sign-in.
- Error messages never say whether the email or the password was wrong: "Invalid email or password".
- Emails are compared case-insensitively.
- Test environments have one demo account: asha@example.com. Its password comes from the test framework's settings, never from test code.
