# FreeIPA server requirements

Astra enforces some rules itself (email validation, agreements, group rules, 2FA prompts), but several guarantees only
hold because of how the FreeIPA server is configured. Check these when setting up a server and after any change to the
settings listed. Run the `ipa` commands as a FreeIPA admin after `kinit admin`.

| Requirement | Why Astra needs it | How to verify |
| --- | --- | --- |
| Global user auth type is `otp` only, with no per-user override. Note that freeipa-fas re-applies `otp` on every `ipa-server-upgrade`. | Astra's login form sends the password alone when the OTP field is empty, so its 2FA is exactly as strong as the server setting. | `ipa config-show \| grep -i "authentication types"` shows `otp`; `ipa user-find --user-auth-type=password --sizelimit=0` returns no users. Fix with `ipa config-mod --user-auth-type=otp`. |
| The `allow_all` HBAC rule stays disabled; host access comes from group-scoped rules. | Every self-registered account gets the login shell in `FREEIPA_DEFAULT_LOGIN_SHELL` (default `/bin/bash`) and can upload SSH keys. With `allow_all` enabled any registrant could SSH into enrolled hosts. | `ipa hbacrule-show allow_all` shows `Enabled: False`. |
| Astra's service account is not in `admins`; it holds a least-privilege role. | One account makes every FreeIPA call, so its privileges bound the damage of an Astra compromise. | `ipa user-show <service user> --all` lists no `admins` membership; `ipa role-find --users=<service user>` lists the role. |
| The service account can read `krbLastPwdChange`. | Password-reset links and session checks use the last password change time; without it reset links never expire on a password change. | `ipa user-show <user> --all --raw \| grep -i krblastpwdchange` as the service account shows a value. |
| Only trusted roles can edit agreements and group `fasurl`. | Astra renders agreement text on a public page and `fasurl` as links. | `ipa role-find --privileges="FAS Agreement Administrators"` lists only the service role; `ipa permission-find --attrs=fasurl` lists read permissions and the service role's write permission only. |
| The freeipa-fas self-service rule that lets users edit their own `mail` is removed. | Astra validates email addresses and keeps them unique; the self-service rule lets anyone who can reach FreeIPA (including over LDAP) bypass that. | `ipa selfservice-find` does not list "Users can manage their own email address". |
| No two active users share a `mail` value. | FreeIPA has no uniqueness plugin for `mail`. Astra treats a shared address as unknown: login by email fails and password reset sends nothing, and a warning is logged so the directory can be fixed. | Export `ipa user-find --all --raw --sizelimit=0` and check that no `mail:` value repeats. Repeat now and then. |
| Permission-bearing groups have no hidden nested groups. | Astra grants staff and superuser rights from direct and indirect membership, but its group pages hide non-FAS nesting. | `ipa group-show <group> --all \| grep -iE "member groups\|indirect"` for each group used in a permission grant. |
| Password policy history is 0. | Account activation sets the same password twice; with history the new account would be left with an expired password. | `ipa pwpolicy-show \| grep -i history`. |
| Minimum password length is set in FreeIPA, not Astra. | Astra reads `krbpwdminlength` from the server (cached 5 minutes), so the server policy is the single source of truth. | `ipa pwpolicy-find` (group policies override the global one for their members). |
| The password policy locks an account no earlier than the 6th failure, and its failure count interval is at most 60 seconds. | Astra forwards at most 5 wrong passwords for an account (4 from anyone, then 1 from the owner's trusted device) before refusing it for 75 seconds (`AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT`, `AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS`). A lower failure limit or a longer interval lets anyone lock accounts through Astra; change the settings with the policy. | `ipa pwpolicy-show` and `ipa pwpolicy-find` show `Max failures: 6` or more and `Failure reset interval: 60` or less. |
| The TOTP authentication window (`ipatokentotpauthwindow`) is kept small. | A wrong password and OTP counts as one guess against a window of valid codes (about 21 of 10^6 at the 300 s default). Astra caps an account at 30 wrong passwords per 24 hours, so a narrower window directly lowers the odds that a guesser who knows the password hits a valid code. | `ipa otpconfig-show \| grep -i window` shows `TOTP authentication window`; lower it with `ipa otpconfig-mod --totp-auth-window=<seconds>` (tokens whose clocks drift further than that stop working). |
| LDAP (389/636) is reachable only by the clients that need it, and cleartext binds are refused (`nsslapd-require-secure-binds: on`). | Any FreeIPA user can bind over LDAP and edit self-service attributes without Astra's checks, and failed binds count towards the lockout, so anyone who can reach LDAP can lock accounts. | From outside the allowed networks, `nc -zvw3 <replica> 389 636` times out; `ldapwhoami -x -H ldap://<replica> -D <user dn> -W` fails. |
| Every host in `FREEIPA_HOST` presents a certificate issued by a CA that Astra is given (`FREEIPA_CA_BUNDLE`, normally the enrolled host's `/etc/ipa/ca.crt`), and its name matches the host. | With verification off, anyone who can intercept traffic sees every login password, OTP secrets and the service account's password. | From the Astra host, for each host, `openssl s_client -connect <host>:443 -servername <host> -CAfile /etc/ipa/ca.crt </dev/null \| grep -i "verify return"` reports `0 (ok)`. |

## `FREEIPA_HOST` is an ordered list

`FREEIPA_HOST` takes one hostname or a comma-separated list (`ipa02.example.org,ipa01.example.org`). Hostnames only: no
scheme, path or empty entry, and no repeats. Startup fails on a malformed list.

- The first host is the preferred one. It also sets the OTP issuer label of new tokens, so the label does not depend on
  which replica answered.
- Astra moves to the next host only when it cannot connect to the current one, or when the login call itself fails
  because the host is unavailable. A read timeout or a dropped connection during any other call is not repeated on
  another host: the server may already have applied the change.
- A logged-in client stays on the host it logged in on (FreeIPA's session cookies are per server). When that host stops
  answering, the cached service client is dropped and the next login starts again from the first host.
- The circuit breaker counts a failure only when every host failed.
- Replicas copy changes to each other with some lag, so this is a failover order, not load balancing; list only
  replicas the Astra host can reach.
- Keep the list short: each dead host costs `FREEIPA_CONNECT_TIMEOUT_SECONDS` before the next one is tried. A failover
  is logged as a warning with the event `astra.freeipa.failover`, the failed host and the host used.
- The CA bundle is `/etc/ipa/ca.crt` on the Astra host. The app unit mounts the host's `/etc/ipa` read-only, so a CA
  renewal (`ipa-certupdate`) needs only an app restart.

Stage users that were never activated keep their uid and email reserved, and registration refuses a uid held by an
active user. Astra removes stale stage users itself: the `stageuser_cleanup` job (run by `operations_hourly`) deletes
those older than `REGISTRATION_STAGE_USER_MAX_AGE_SECONDS` (one hour more than the activation link's lifetime, so 25
hours by default), and dates any stage user without a creation time so a later run can remove it. The service account
therefore needs to find, modify and delete stage users.
