# Runbook: rotating SECRET_KEY

## What rotation affects
Rotating `SECRET_KEY` ends every logged-in session. Users have to sign in again. This is expected and cannot be avoided: the FreeIPA session-user id is an HMAC made directly with `SECRET_KEY`, which ignores `SECRET_KEY_FALLBACKS`.

Signed links keep working across the rotation while the old key is listed in `SECRET_KEY_FALLBACKS`: password-reset, registration-activation, email-validation and organization-claim links, mail attachment links, and device cookies (everything built with `django.core.signing`).

Other effects, none of which breaks anything:
- New avatar object keys are derived from the new key. Stored avatar paths stay valid.
- Hashes written to the logs (login attempts, SES events) change.

Election chain hashing does not use the key.

## Procedure
1. Generate a new key (at least 33 characters), for example `python -c "import secrets; print(secrets.token_urlsafe(64))"`.
2. In `/etc/astra/astra.env` set:
   ```
   SECRET_KEY=<new key>
   SECRET_KEY_FALLBACKS=<old key>
   ```
3. Restart `astra-app@1` and `astra-app@2` one after the other.
4. After the longest signed-link lifetime has passed (password reset, activation and organization-claim links are the longest-lived; check `*_TOKEN_TTL_SECONDS` in `settings.py`), remove `SECRET_KEY_FALLBACKS` and restart again.
5. If the old key leaked, skip the grace period: leave `SECRET_KEY_FALLBACKS` unset so links signed with the old key stop working immediately.
