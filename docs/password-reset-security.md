# Password reset: security notes

## A blocked owner on a new browser: approve it by mail

Strangers' wrong passwords can block an account's password logins on every browser without its device cookie.
The first way out leaves the password alone: a throttled login (any HTTP 429, so it says nothing about the
account) offers "Email me a link to approve this browser".

- `POST /api/v1/auth/browser-approval` takes a username or email and always answers the same. It has the reset
  request's per-client limit, FreeIPA cost budget, account eligibility (administrators and service accounts are
  excluded) and mail cooldown, each counted apart from reset mail.
- The link is signed for this purpose alone, holds the username, email and password date, and is valid as long as
  a reset link. A changed password or email voids it. It can be used more than once within that time.
- Opening the link changes nothing, since mail scanners follow links. The button sets the ordinary device cookie,
  read against a fresh copy of the account, and sends the owner a security notice.
- The cookie only gets past a block, under the limits of any known device. The password and OTP are still
  required.
- Approving also clears this client's login attempts for the account (`AUTH_RATE_LIMIT_LOGIN_*`), as a completed
  reset does, so an owner who mistyped up to that limit can use the approval at once. No account count, block,
  session or other cookie is touched.

A password reset (below) also ends a block, but changes the password and signs every other browser out.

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
- Every confirm POST is throttled per client IP and per account (`AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT`, 5 per
  `AUTH_RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS`, 5 minutes by default). The keys survive link regeneration, so a
  new link does not reset them.
- Reset requests are throttled per client (`AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT`, 30 in the same window
  by default), loosely enough for many people behind one address. Mail to one account has a cooldown: in a window of
  `AUTH_RATE_LIMIT_PASSWORD_RESET_TARGET_WINDOW_SECONDS` (20 minutes, well below the link lifetime) the first
  window allows two mails, and every window after it one, until a day has passed since a window's second mail.
  Links do not invalidate each other, so a refused request always has a mail under one window old, with most
  of its hour left, already in the owner's inbox, whoever requested it. A refused request is answered like any
  other, with no mail sent. An attempt that replaces the password voids every link in the inbox, so it also clears
  this cooldown and the browser approval one; only someone holding a link from the mailbox can do that. Every
  per-client limit also counts per IPv6 /48, at
  `AUTH_RATE_LIMIT_NETWORK_MULTIPLIER` (5) times the per-/64 limit, so rotating addresses inside one prefix
  does not buy fresh budgets.
- When the account has OTP, each confirm POST also draws on the shared password-guess budget
  (`core.auth_throttle.password_guess_rate_limit_error`), and a wrong OTP is recorded as a failed password
  attempt. The account budget (4 per 75 seconds by default, then one more from the owner's trusted device) stays
  below FreeIPA's lockout threshold of 6 failed attempts, so this flow cannot be used to lock the account out,
  and OTP guessing is bounded.
- Holding the link proves control of the mailbox, so three limits do not refuse a reset: the day-long account
  block (30 wrong passwords in 24 hours), the client's wrong-password budget and the attempts this client has made
  at logging in (`AUTH_RATE_LIMIT_LOGIN_*`). Strangers, including those sharing an address, must not be able to
  keep the owner out. A wrong OTP still counts towards all three, and the short account block still applies.
- A completed reset ends the account's blocks: it clears the short (75 s) and daily failure counts and blocks
  and this client's login attempts for the account (each block that was on is logged as
  `astra.security.auth.block_cleared`, `reason=reset`), and gives the browser that reset a new device cookie
  bound to the new password, since the reset revoked the old ones. The cookie is issued only on the success path,
  for the account the link names.
- A completed login also clears the client's attempts for the account and the daily failure count (not the short
  one). A password change in Settings, or of an expired password, gives the browser a device cookie bound to the
  new password.
- The success email (`send_password_reset_success_email`) is sent only after a completed reset; a failed
  attempt sends the security notice described above instead.

### Not covered

- Throttling stops a flood of attempts, not the first one: one failed attempt per link is enough to invalidate
  the user's current password.
