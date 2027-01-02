# Runbook: denial of service and abuse

For a site that is slow or unreachable, users who are refused, or mail caused by strangers. While an election is
open, treat any of these as High severity and also follow scenario 7 of
[elections-incident-response.md](elections-incident-response.md).

Every lever in the next sections works from the host. Cloudflare changes are optional extras that only the zone
admin can make.

## First steps

1. **Save the logs.** journald keeps only the current boot, so copy them before restarting or rebooting the
   host. They hold addresses and usernames: keep them private.

   ```
   sudo journalctl -u astra-app@1 -u astra-app@2 -u astra-caddy --since "6 hours ago" -o short-iso | gzip > ~/incident-$(date -u +%Y%m%dT%H%MZ).log.gz
   ```

2. Find the case in "Telling the cases apart".
3. Afterwards, resolve the Sentry issue. Sentry notifies when an issue is new or comes back after being
   resolved, so an issue left open hides the next attack.

## Getting in when the site is saturated

SSH and `podman exec` do not go through Caddy, the app's request threads or Cloudflare, so they work while the
site does not answer. Connect by the SSH name of the host, not the proxied site name.

- `systemctl status astra-app@1 astra-app@2 astra-caddy` and `sudo podman stats --no-stream`.
- `sudo /usr/local/bin/astra-manage.sh <command>` runs a management command in a new process inside a running
  app container.

## Telling the cases apart

Each message in the app's journal below carries its event name; Sentry also has it as `event` (issues for
errors, Logs for everything else: search `event:<name>`). The site-wide events are errors, once per window or
state change, so they open a Sentry issue.

### Security messages

Everything about signing in, recovering or changing an account, signing up and being refused has an event that
starts with `astra.security.`:

| Event | What it covers |
| --- | --- |
| `astra.security.auth.*` | Logins, wrong passwords, reset and approval links, password, address and OTP token changes |
| `astra.security.registration.*` | Signups, their links and activations |
| `astra.security.rate_limit.*` | The limits on everything else: settings, profile and agreement pages, organizations, invitations, Send Mail |
| `astra.security.mail.*` | Mail caused by strangers |

In each of the first three groups, `denied` is one refused request, `block_started` the start of a block and
`block_cleared` its end.

```
Login failed event=astra.security.auth.login_failed endpoint=login reason=invalid_credentials client_ip=203.0.113.5 user_id=alice typed=alice@example.org
```

| Field | Meaning |
| --- | --- |
| `client_ip=` | Who sent the request. `-` when a command or a job wrote the line |
| `user_id=` | The account it was about: always the account, also when its address was typed. `-` when there was none |
| `typed=` | What was typed for that account, when it was something else, such as its address |
| `resolved=no` | `user_id=` is what was typed, and it names no account: an address of nobody, or a malformed name. A wrong password for a plain name doesn't say this, since Astra doesn't look names up before it checks the password |
| `actor=` | Who was signed in, when that is not the account in `user_id=`: an administrator |
| `blocked=` | In `Block started` and `Block cleared`, who is refused: an account, an address, an IPv6 /64 or /48, several of these with commas, or `everyone`. `client_ip=` and `user_id=` are those of the attempt that caused the block; others may have contributed |

A message that ends a counted attempt says how close it came to each limit, this attempt included, as `name=count/limit`
(`name_count` and `name_limit` in Sentry). The count goes past the limit when somebody is let through anyway,
such as the owner in a known browser during a short block. `Rate limit denied` names the limit that refused the
request as `counter=`, with `count=`, `limit=` and its `window=` in seconds; there is no count when a block
refused it before anything was counted.

```
Wrong password counted event=astra.security.auth.wrong_password endpoint=login account=3/4 account_day=12/30 client=7/20 client_ip=203.0.113.5 user_id=alice typed=alice@example.org
Rate limit denied event=astra.security.auth.denied endpoint=api-password-reset-request counter=password_reset_request count=31 limit=30 window=300 client_ip=203.0.113.5 user_id=alice
```

| Counter | What it counts |
| --- | --- |
| `account`, `account_day` | Wrong passwords for one account, from everywhere: the short and the daily limit |
| `client`, `client_network` | Wrong passwords from one address (IPv6: its /64), and from its IPv6 /48 |
| `device` | Wrong passwords from an account's known browsers while its short block is on |
| `login` | Password checks for one account from one address, right or wrong |
| `freeipa_client`, `freeipa_user` | Requests that cost FreeIPA work, by address or by signed-in user |
| `freeipa_global_*` | The same for everybody together, on one page |
| `*_network` | The limit of the same name for the whole IPv6 /48 |

The others are named after what they limit, such as `password_reset_request`, `registration_initiation` (signups
from one address) and `mail_validation_to` (address validation mails to one inbox). The limits on voting, on
checking a receipt and on sending credentials again are never logged: a name and a time would tell who voted when.

`block=` is the name of the counter that refuses. The blocks for wrong passwords start with the attempt that
reaches the limit, the others with the first refused request.

```
Block started event=astra.security.auth.block_started block=account_day blocked=alice count=30 limit=30 until=2027-01-03T10:15:00Z endpoint=login client_ip=203.0.113.5 user_id=alice
Block cleared event=astra.security.auth.block_cleared block=account_day blocked=alice reason=expired started=2027-01-02T10:15:00Z ended=2027-01-03T10:15:00Z client_ip=203.0.113.5 user_id=alice
```

| `reason=` | The block ended because |
| --- | --- |
| `expired` | Its time was up. The hourly job logs it, so up to an hour late: `ended=` has the real time, which is after `until=` if wrong passwords went on during a short block |
| `login` | The owner logged in, which ends the account's daily block |
| `approval` | The owner approved this browser, which ends the limit on logins from its address (`block=login`) |
| `reset` | The owner reset the password |
| `password_replaced` | A reset attempt replaced the password, so that the links mailed before no longer work and new ones may be sent |
| `new_registration` | The username was registered again, which ends the limit on sending its link again |
| `admin` | Somebody ran `clear_login_block` (WARNING) |

Except with `expired`, `client_ip=` is the address of whoever ended the block. The `expired` lines are in the journal of
the hourly job (`astra-manage@operations_hourly`). The `admin` ones are in the journal under the tag
`astra-clear_login_block`, if the command was run with `astra-manage.sh`. What is on is kept in a table that is only
for the log (`ThrottleBlock`): emptying it lifts no block.

Names and addresses are logged as they were typed, in lower case. Inside a value, a space reads `\x20`, an equals
sign `\x3d` and a line break `\n`, so that nobody can type a field or a line of their own. Somebody who types
their password into the username field does get it logged: keep the logs private.

In Sentry these are fields of the same names, so `client_ip:203.0.113.5` or `user_id:alice` finds the messages.
All other messages have both fields too, there for who was signed in. `user.id` is the same as `user_id`.

Every other message logged while serving a request ends with `[client_ip=... user_id=...]`: the sender's address, and the
user when signed in. Messages about elections don't, so that they don't name the voter. In the app's access log
the address comes first on the line.

```
# Everything one address did.
sudo journalctl -u astra-app@1 -u astra-app@2 -u astra-manage@operations_hourly --since "1 hour ago" -o cat | grep -E '(^|[ [])client_ip=203\.0\.113\.5([] ]|$)'
# Everything that happened to one account.
sudo journalctl -u astra-app@1 -u astra-app@2 -u astra-manage@operations_hourly --since "1 hour ago" -o cat | grep -F 'event=astra.security.' | grep -E ' user_id=alice( |$)'
# The blocks that somebody lifted by hand.
sudo journalctl -t astra-clear_login_block --since "1 day ago"
# The blocks that are on, started and not cleared, with who caused them.
sudo /usr/local/bin/astra-manage.sh shell -v 0 -c 'for b in ThrottleBlock.objects.filter(ends_at__gt=timezone.now()).order_by("started_at"): print(f"{b.started_at:%F %T} until {b.ends_at:%F %T} UTC block={b.block} blocked={b.blocked} client_ip={b.client_ip} user_id={b.username}")'
# Logins that succeeded after at least 10 wrong passwords for the account within a day: maybe a guess that worked.
sudo journalctl -u astra-app@1 -u astra-app@2 --since "1 day ago" -o cat | grep -F 'event=astra.security.auth.login_succeeded' | grep -E ' account_day=[0-9]{2,}/'
# The accounts one address tried, and how often its password was wrong.
sudo journalctl -u astra-app@1 -u astra-app@2 --since "1 day ago" -o cat | grep -F 'event=astra.security.auth.wrong_password' | grep -F ' client_ip=203.0.113.5 ' | grep -o ' user_id=[^ ]*' | sort | uniq -c | sort -rn
```

The 503s the app sends on purpose are not errors. All of them are in Caddy's access log. The app's access log has
those for a FreeIPA outage or a full anonymous cap (when a page had already made do without FreeIPA's answer, it
shows the page's own status), but not dropped stale requests. Any other 5xx logs as an error from
`django.request`.

| Case | Journal message (level) | What users see |
| --- | --- | --- |
| One account blocked for a day | `Block started event=astra.security.auth.block_started block=account_day` (ERROR) | 429 at login for that account |
| Short account block or client block | `Block started event=astra.security.auth.block_started` with `block=account`, `block=client` or `block=client_network` (WARNING) | 429 at login |
| Signup cap spent | `Block started event=astra.security.registration.block_started block=registration_global` (ERROR) | 429 "Too many registration attempts" |
| Mail caused by strangers | `High volume of mail caused by untrusted users event=astra.security.mail.untrusted_volume_high` (ERROR) | Nothing |
| FreeIPA down | `astra.freeipa.circuit_breaker.transition ... from_state=closed to_state=open` (ERROR), `FreeIPA unavailable during request ... event=astra.freeipa.unavailable` | 503 "temporarily unavailable" |
| FreeIPA slow, or a flood of anonymous logins, signups or resets | `astra.freeipa.anonymous_cap_exhausted` (ERROR once an hour, then WARNING) | Anonymous requests get 503; signed-in users are served |
| Flood | 503 in Caddy's access log with no `FreeIPA unavailable` in the app's log, 502 or 504; many `Rate limit denied` | Slow pages, "The site is busy" messages |

Who is sending, and what is refused, over the last ten minutes:

```
# Status codes, top client addresses and top paths, as Caddy saw them.
sudo journalctl -u astra-caddy --since "10 min ago" -o cat | grep -o '"status":[0-9]*' | sort | uniq -c | sort -rn
sudo journalctl -u astra-caddy --since "10 min ago" -o cat | grep -o '"client_ip":"[^"]*"' | sort | uniq -c | sort -rn | head
sudo journalctl -u astra-caddy --since "10 min ago" -o cat | grep -o '"uri":"[^"?]*' | sort | uniq -c | sort -rn | head
# Refused by the app's throttles: address, method and path.
sudo journalctl -u astra-app@1 -u astra-app@2 --since "10 min ago" -o cat | grep '" 429 ' | awk '{print $1, $6, $7}' | sort | uniq -c | sort -rn | head
```

An IPv6 sender can rotate addresses inside its prefix: count and block the /64, or the /48 if that is not enough.

## Levers on the host

### Block a source address range

In the site block of `accounts.almalinux.org` in `/etc/astra/Caddyfile`, after `import access_log`:

```
    @abuse client_ip 203.0.113.0/24 2001:db8::/48
    abort @abuse
```

Then `sudo systemctl reload astra-caddy`. It drops no other connection, and a file Caddy cannot load leaves the
running configuration in place and fails the command. `client_ip` is the visitor's address as Cloudflare reports
it. Remove the lines when the attack ends; re-rendering the Caddyfile also removes them.

### Close signup

Set `REGISTRATION_OPEN=False` in `/etc/astra/astra.env`, then `sudo /usr/local/bin/astra-rolling-restart.sh`.
Every change to `astra.env` needs this restart.

### Restart the app

`sudo /usr/local/bin/astra-rolling-restart.sh` restarts one instance at a time and waits for the first to answer
before it touches the second. If it times out, look at that instance's log before restarting the other by hand
(`sudo systemctl restart astra-app@2`). A restart lifts no login block and no cap: those are in the database.

### Take the app offline

`sudo systemctl stop astra-app@1 astra-app@2`, later `start`. Visitors get errors from Caddy. Scheduled jobs and
management commands need a running app container, so mail, election jobs and `clear_login_block` wait as well.

## Each case

### Login blocks

Signals: users refused at login with "Too many login attempts" while the site is otherwise healthy. Someone is
spending the failure budgets.

| Block | Trips at | Ends |
| --- | --- | --- |
| Client (address, IPv6 /64; the /48 has a higher limit) | 20 wrong passwords in 15 minutes | after 15 minutes |
| Account, short | 4 wrong passwords | 75 seconds after the last one |
| Account, daily | 30 wrong passwords in 24 hours | 24 hours after the one that tripped it |

- A browser holding the account's device cookie (from an earlier login) still signs in with the right password.
  During a short block, all of an account's trusted browsers share one wrong password per window.
- A client block also refuses other people behind that address, except signed-in users re-entering their password
  and browsers with a device cookie for the account.
- The owner's way out, in order: "Email me a link to approve this browser", offered on the refused login (keeps
  the password and other browsers; see [password-reset-security.md](../password-reset-security.md)); a password
  reset (ends the account's blocks); or you run `sudo /usr/local/bin/astra-manage.sh clear_login_block <username>`
  (it says when there was no block). Administrators and service accounts get no approval or reset mail, so use the
  command. No command lifts a client block. The end of each block is logged as
  `astra.security.auth.block_cleared`, with its `reason=`.
- A daily block means someone was slowly guessing: tell the account's owner each time.
- If the guesses keep coming, block the source range.

### Signup cap

100 signups an hour for the whole site (`AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT`,
`AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_WINDOW_SECONDS`). It protects the SES bounce rate and FreeIPA; while it is
spent nobody can sign up except invitees using their invited address. It opens again when the window ends, at the
`until=` of its `Block started` message; the hourly job then logs `astra.security.registration.block_cleared`.

Check the stage users created in that window. Many made-up addresses is an attack: block the source ranges or
close signup. For a real surge, raise the limit and restart; refused attempts count towards it too, so raise it
generously.

### Slow or unavailable FreeIPA

The circuit breaker opens after failures in a row, probes FreeIPA again after a cooldown and closes by itself.
Slow answers that still succeed do not open it: then only the anonymous cap reports it. Each app worker lets two
anonymous requests use FreeIPA at a time, and another waits `FREEIPA_ANONYMOUS_WAIT_SECONDS` (1) before it is
refused.

Check the FreeIPA servers. If the refusals come from a flood of anonymous requests instead, block the source
ranges.

### Mail volume

`astra.security.mail.untrusted_volume_high` means that signups, resends, password resets and email changes
together queued `MAIL_UNTRUSTED_VOLUME_ALERT_THRESHOLD` mails (300) within an hour. Nothing is refused. SES
reviews or pauses accounts whose bounce or complaint rate climbs, and a pause also stops election credentials
and password resets, so act before it does:

1. Check the bounce and complaint rates in the SES console (Reputation metrics).
2. In the post_office Email table, see which template and which recipients dominate. Many made-up addresses is
   an attack; a real surge of signups is not.
3. For an attack, block the source ranges. For signups, closing signup also works.

### Flood

The app serves a few hundred cheap requests a second in total and sheds the rest: a request that waited more than
`REQUEST_QUEUE_MAX_SECONDS` (5; `REQUEST_QUEUE_MAX_SIGNED_IN_SECONDS`, 15, with a session cookie) for a thread
gets an empty 503. This relies on the `header_up X-Request-Start {time.now.unix_ms}` line in the host's Caddyfile.
A database statement that runs longer than `DATABASE_WEB_STATEMENT_TIMEOUT_MS` (30 s) is cancelled and logged as
an error.

1. Block the source ranges, if the addresses are few.
2. Close signup if the flood is on signup.
3. If the flood comes from too many addresses to block and the host itself is struggling, take the app offline
   until it passes.
4. Check that the origin answers only through Cloudflare: from elsewhere,
   `curl -v --resolve accounts.almalinux.org:443:<origin-ip> https://accounts.almalinux.org/` must get no
   response. If it answers, the per-address limits can be bypassed: fix the security group first
   ([infra/README.md](../../infra/README.md)).

## Cloudflare (zone admin only, optional)

- Zone admin: `______________________`
- Backup contact: `______________________`

Block a source range (Security > WAF > Custom rules, action Block):

```
ip.src in {203.0.113.0/24 2001:db8::/48}
```

Challenge visitors to signup (custom rule, action Managed Challenge). The page's API calls cannot solve a
challenge themselves; they pass with the clearance cookie the visitor got on the page:

```
starts_with(http.request.uri.path, "/register") or starts_with(http.request.uri.path, "/api/v1/auth/register")
```

Under Attack mode for everything but the SES webhook, which Amazon calls and cannot solve a challenge
(Rules > Configuration Rules, setting Security Level "I'm Under Attack"):

```
not starts_with(http.request.uri.path, "/ses/event-webhook/")
```

While it is on, uptime checks and scripts that fetch the public election files are challenged too. Remove these
rules when the attack ends. The zone's standing rate-limiting rule is described in
[infra/README.md](../../infra/README.md).
