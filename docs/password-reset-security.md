# Password reset: security notes

## Known trade-off: a reset link alone can replace the password with a random one

On the confirm endpoint (`password_reset_confirm_api` in `astra_app/core/views_auth.py`), someone who holds a valid
reset link but not the account's OTP can still make Astra replace the user's current password with a random
one. They cannot choose the password and they cannot log in with it. The user must then request a new reset
link; the link they were emailed stops working (see below).

This is accepted (maintainer decision, 2026-12-19). The alternative that would avoid it, verifying the OTP
before touching the password, is not possible with FreeIPA.

### Why the OTP cannot be checked first

- FreeIPA validates an OTP only together with the account's password (`change_password` takes the old
  password plus the OTP, or a login bind does). It has no "verify this OTP" call.
- The user resetting does not know their password, and the OTP secret cannot be read back from FreeIPA.
- So Astra sets a random temporary password with the service account (`user_mod`), then calls
  `change_password(username, new_password, temp_password, otp=otp)`. If the OTP is wrong, FreeIPA rejects the
  change and the temporary password stays set.
- This is the same approach Noggin takes. Skipping the OTP for OTP accounts (email alone would take over the
  account) and moving the token to a scratch account to test it were both rejected.

### What limits the damage

- The link is emailed to the address on the account, is valid for `PASSWORD_RESET_TOKEN_TTL_SECONDS` (1 hour
  by default), and is single use.
- A link is bound to the password's last-change stamp. After a failed attempt the stamp moves, so the link in
  the user's mailbox is dead; Astra shows the page again with a fresh link so the person at the page can retry.
  The user then requests a new link, which works again.
- A fresh link keeps the first link's issue time and counts the failed attempts, so a chain of links expires
  with the original one and ends after `PASSWORD_RESET_MAX_ATTEMPTS` failures (3 by default). After that a new
  link must be requested from the owner's mailbox.
- Each failed attempt that replaced the password sends the owner an account security notice.
- Every confirm POST is throttled per client IP and per account (`AUTH_RATE_LIMIT_PASSWORD_RESET_*`, 5 per
  5 minutes by default). The keys survive link regeneration, so a new link does not reset them.
- Reset requests are throttled per client. Mail to one account has a cooldown: in a window of
  `AUTH_RATE_LIMIT_PASSWORD_RESET_TARGET_WINDOW_SECONDS` (20 minutes, well below the link lifetime) the first
  window allows two mails, and every window after it one, until a day has passed since a window's second mail.
  Links do not invalidate each other, so a refused request always has a mail under one window old, with most
  of its hour left, already in the owner's inbox, whoever requested it. A refused request is answered like any
  other, with no mail sent. Every per-client limit also counts per IPv6 /48, at
  `AUTH_RATE_LIMIT_NETWORK_MULTIPLIER` (5) times the per-/64 limit, so rotating addresses inside one prefix
  does not buy fresh budgets.
- When the account has OTP, each confirm POST also draws on the shared password-guess budget
  (`core.auth_throttle.password_guess_rate_limit_error`), and a wrong OTP is recorded as a failed password
  attempt. The account budget (4 per 75 seconds by default, then one more from the owner's trusted device) stays
  below FreeIPA's lockout threshold of 6 failed attempts, so this flow cannot be used to lock the account out,
  and OTP guessing is bounded. The day-long
  account block (30 wrong passwords in 24 hours) does not refuse the reset: only the mailbox owner holds a
  link, and strangers must not be able to keep the owner out.
- A completed reset ends that block: it clears the account's per-minute and daily failure counts and blocks
  (logged as `astra.security.auth.account_block_cleared`, `reason=reset`) and gives the browser that reset a
  new device cookie bound to the new password, since the reset revoked the old ones. The cookie is issued
  only on the success path, for the account the link names.
- The success email (`send_password_reset_success_email`) is sent only after a completed reset; a failed
  attempt sends the security notice described above instead.

### Not covered

- Throttling stops a flood of attempts, not the first one: one failed attempt per link is enough to invalidate
  the user's current password.
