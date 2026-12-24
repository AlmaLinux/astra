# Astra production infrastructure

Production is provisioned by hand in AWS and configured with `infra/ansible/astra_ec2.yml`. There is no
Terraform: the old configuration never matched the real account, did not validate, and would have
replaced the production instance if applied (it is in the git history if you ever want it back).

## What exists in AWS (by hand)

- One EC2 instance running podman, the systemd units in `infra/systemd` and Ansible's output.
- An Aurora PostgreSQL cluster (not publicly accessible) and an S3 media bucket, both reached with
  credentials from `/etc/astra/astra.env`.
- SES for outgoing mail. FreeIPA is a separate, existing server.
- Container images are built and published by CI; nothing here builds them.

Settings to keep (nothing enforces them, so recheck them after any console change):

- IMDSv2 required on the instance (`aws ec2 describe-instances --query 'Reservations[].Instances[].MetadataOptions'`).
  The app makes outbound HTTP requests, so IMDSv1 would expose instance credentials to SSRF.
- Security group: 443 open only to Cloudflare's ranges, 80 closed, SSH restricted (see "Origin exposure"), and egress
  open enough to reach GHCR, SES, Sentry, S3 and FreeIPA. A fixed Elastic IP, so DNS survives a stop/start.
- Root and data EBS volumes encrypted.
- Aurora: backups on with enough retention, deletion protection on, storage encrypted, and a manual
  snapshot before deploys that include migrations (see "Rollback and the database").
- Media bucket: no public access except what the app serves intentionally; versioning enabled (it holds
  sponsorship invoices and election artefacts); the IAM key in `astra.env` scoped to that bucket.
- Alarms: instance status checks, Aurora CPU and storage, SES bounces and complaints, and an external
  uptime check on `/login/` (Caddy answers 404 to `/healthz` and `/readyz` from outside). What to do about an
  attack is in [docs/runbooks/denial-of-service.md](../docs/runbooks/denial-of-service.md).
- Off-host backup of `/etc/astra`, especially `rekor-signing-key.pem` (losing it breaks verification of
  election audit signatures) and `invoices/payment-details.txt`.
- Do not replace the instance without migrating `/etc/astra` and `/var/lib/caddy`.

## Staging FreeIPA

This repository does not build a staging FreeIPA server. For local development use the tinystage FreeIPA
VM described in `docker-compose.yml` and the repo docs.

## FreeIPA server

FreeIPA is an existing, separate server. Astra relies on several of its settings (authentication type, HBAC,
the service account's role, self-service rules, lockout policy and more); see
[`docs/freeipa-server-requirements.md`](../docs/freeipa-server-requirements.md) for what to set and how to
verify it.

## Systemd + podman layout

Ansible installs podman and writes systemd units from `infra/systemd`:

- `astra-app@.service` runs two app instances (ports `8001` + `8002`) with `sdnotify=container`.
- `astra-caddy.service` runs Caddy and load-balances to `127.0.0.1:8001` and `127.0.0.1:8002`.

### Container hardening

Both units run podman as root (rootless is not planned) with `--cap-drop=ALL` (Caddy adds back
`NET_BIND_SERVICE`), `--security-opt=no-new-privileges`, `--read-only`, `--pids-limit` and
`--memory`/`--cpus` limits. The app image runs as the fixed uid 10001 and contains no compilers, git, node
or test suite. The app's `/tmp` is the host directory `/var/lib/astra-tmp`, shared by both instances (see
"Shared `/tmp`" below); Caddy gets a tmpfs `/config` and writes `/data` (`/var/lib/caddy`) only. Memory caps are 2 GiB per app instance (observed peak: about
650 MB) and 1 GiB for Caddy (sized from its request body buffers, see "Edge limits"); revisit them if the
instance size changes.

### Shared `/tmp`

The admin CSV importers keep the uploaded file in `/tmp` between the preview and the confirm click, and
Caddy balances those two requests over both instances without stickiness. Both containers therefore mount
the same host directory, `/var/lib/astra-tmp`, as `/tmp` (`-v /var/lib/astra-tmp:/tmp:z`; `:z` because two
containers share it under SELinux). Ansible creates it owned by uid/gid 10001 with mode 0700, since the files
hold roster PII and only the app's uid needs them, and installs `/etc/tmpfiles.d/astra-app.conf`, so
`systemd-tmpfiles-clean.timer` deletes files older than a day (an upload can only be confirmed for a day).
To check that both instances see one directory:
`sudo podman exec astra-app-1 touch /tmp/shared-check && sudo podman exec astra-app-2 ls -l /tmp/shared-check`
lists the file (then `rm` it), and `ls -ldn /var/lib/astra-tmp` shows `drwx------ ... 10001 10001`. If
SELinux is enforcing and the containers report permission errors, `ls -ldZ` should show `container_file_t`
(the `:z` relabel does that).

## Edge limits (Caddy and gunicorn)

Each app instance runs gunicorn's threaded worker (`gunicorn.conf.py`: 4 threads per worker and
`WEB_CONCURRENCY` workers, default 2, so 16 concurrent requests across the two instances). Python runs
one thread of a worker at a time, so the worker count bounds CPU-bound throughput; each instance may
use 2 CPUs (`--cpus=2` in `astra-app@.service`), and the workers of both instances must fit the host's
vCPUs. More workers mean more memory (`--memory=2g` per instance) and more database connections
(instances x workers x 4 threads, against Aurora's `max_connections`). Set `WEB_CONCURRENCY` in
`/etc/astra/astra.env` and restart both instances one at a time; an unset value means 2. Caddy protects those threads from slow or oversized
clients (`infra/systemd/Caddyfile.j2`):

- Headers must arrive within 10 s and a whole body within 120 s; idle connections close after 2 min.
- Every request body is read in full by Caddy before the app sees it (`request_buffers`), so a slow
  uploader holds a Caddy connection, never an app thread. The buffer size equals the body cap.
- Body caps: 1 MB by default (JSON and small forms, which is everything an anonymous client can reach),
  3 MB on the CSV upload routes (invitations and send-mail, whose CSVs the app limits to 2 MB), 6 MB on
  the image-upload routes (the app limits images to 5 MB), 10 MB under `/admin/` (the CSV importers have
  no size limit of their own) and 22 MB on the staff mail attachment route (attachments total at most
  20 MB). Raise `ACCOUNT_INVITATION_MAX_UPLOAD_BYTES`, `SEND_MAIL_CSV_MAX_BYTES`, `IMAGE_UPLOAD_MAX_BYTES`
  or `MAIL_ATTACHMENTS_MAX_TOTAL_BYTES` and these caps must follow. A new route that takes a file needs
  its own matcher in the Caddyfile, or it is limited to 1 MB. The Sentry tunnel (`/_ci/envelope/`) is
  excluded from the 1 MB default and capped at 5 MB in its own handle, because browser session replays
  exceed 1 MB; it is streamed to Sentry, not buffered, so it adds nothing to Caddy's memory.
- Caddy's container limit (`--memory=1g` in `astra-caddy.service`) is sized from the buffers: each
  in-flight body is held in memory until the app answers, so 1 GiB covers about 900 concurrent default
  requests at the 1 MB cap (the worst case for anonymous traffic), 150 image uploads or 40 attachment
  uploads, on top of Caddy's own use of roughly 100 MB. Past that the kernel kills Caddy and it restarts.
- Upstream connections: Caddy keeps idle connections to gunicorn for 60 s (`keepalive` in `astra_upstream`)
  and gunicorn keeps them for 75 s (`keepalive` in `gunicorn.conf.py`). The server side must outlive the
  proxy side, otherwise a POST sent on a connection gunicorn just closed fails with a 502 that Caddy
  cannot retry.
- Upstream response headers must arrive within 30 s on reads and on the anonymous sign-in flows
  (`/login/`, `/api/v1/auth/*`), so a saturated instance sheds load instead of queueing requests for
  minutes. They get 90 s (Cloudflare gives up at 100 s) on every write (POST, PUT, PATCH, DELETE) and on
  the upload routes and `/admin/`. Writes are the routes that run long: election start, conclude, tally and
  extend (FreeIPA lookups and a Rekor attestation inside the request), bulk membership and invitation
  actions (a FreeIPA call or a queued mail per item) and FreeIPA writes. The rule is by method so no route
  list has to be kept complete; a read that can run longer than 30 s needs its own matcher. On every
  route except the upload routes (all of `/admin/` included), a timeout or a failed attempt counts for
  Caddy's passive health check (the instance is skipped for 5 s). The upload routes have none: the app
  refuses an upload it will not accept (not logged in, no permission) without reading the body, Caddy's
  write fails, and two such failures, one per instance, would otherwise leave the whole site waiting 5 s.
  gunicorn does not kill a slow request (its `timeout` only watches the worker heartbeat), so a
  membership CSV confirm that outlasts the limit shows the admin a gateway error but keeps running to
  the end; re-importing the same file afterwards is safe.
- Overload is shed by the app, not queued:
  - Caddy stamps `X-Request-Start` on each attempt it sends to an instance, after it has read the body, so
    neither a slow upload nor the wait for a restarting instance counts. A request that then waited more
    than `REQUEST_QUEUE_MAX_SECONDS` (5) for a thread, or `REQUEST_QUEUE_MAX_SIGNED_IN_SECONDS` (15) with a
    session cookie, gets an empty 503 with `Retry-After` before any work is done. Without the header nothing
    is dropped. These 503s show in Caddy's access log only.
  - In each worker, at most 2 of the 4 threads may serve anonymous requests that need FreeIPA. Another one
    waits `FREEIPA_ANONYMOUS_WAIT_SECONDS` (1) and is then answered 503
    (`astra.freeipa.anonymous_cap_exhausted`). Signed-in users and management commands are not capped.
  - Workers restart after about 10000 requests (`max_requests` in `gunicorn.conf.py`); `--memory` is the
    backstop for growth.

Browser Sentry events are posted to `/_ci/envelope/`, which Caddy rewrites to
`/api/<project id>/envelope/` on the DSN's ingest host, without cookies, the page URL (`Referer`) or the visitor's address. The
host and project id come from the `sentry_dsn` Ansible variable (the same value as `SENTRY_DSN` in
`astra.env`); without it the route does not exist and browser events are lost. Keep the two in sync.

### Content-Security-Policy

Astra sends its policy as `Content-Security-Policy-Report-Only` (the admin gets none). Browsers post violation
reports straight to Sentry's security endpoint, `https://<ingest host>/api/<project id>/security/?sentry_key=<public key>`,
which Astra derives from `SENTRY_DSN` (`CSP_REPORT_URI` overrides it). They do not use the `/_ci/` tunnel.
In Sentry, the reports appear as issues of type CSP.

To enforce the policy once the reports have been clean for a week, set `CSP_ENFORCE=1` in `astra.env` and
run `sudo /usr/local/bin/astra-rolling-restart.sh`; the header becomes `Content-Security-Policy` with the
same directives and report address. To roll back, remove the line (or set it to `0`) and restart the same way.

## Origin exposure

Everything must reach the app through Cloudflare, where the zone's WAF, rate-limiting rules and DDoS
protection apply. Three layers keep the origin from being reached around it, outermost first:

1. **Security group.** 443 accepts only Cloudflare's ranges, IPv4 and IPv6; port 80 is closed. Connections
   from anyone else never reach Caddy, so a SYN or TLS-handshake flood aimed at the origin address
   stops at the network. The ranges are `caddy_trusted_proxies` in `infra/ansible/vars.example.yml` (and
   your real vars file), the single list Caddy also uses; they come from https://www.cloudflare.com/ips-v4
   and /ips-v6. Cloudflare changes them rarely: compare the lists when touching this file, update
   `caddy_trusted_proxies`, the security group and rerun Ansible (the Caddyfile reloads without
   dropping connections).
2. **Authenticated Origin Pulls with our own certificate** ("Closing the origin"). Caddy completes a TLS
   handshake only for a client holding a certificate our CA signed. Cloudflare's addresses are shared by
   all of its customers, so the security group and the address filter below cannot tell the zone
   apart from someone else's zone pointed at this origin; only a certificate unique to the zone does.
3. **Address filter** (`caddy_cloudflare_only`, below): Caddy drops any peer outside `caddy_trusted_proxies`.
   It also makes `CF-Connecting-IP` believable only from those ranges, so a direct connection cannot
   choose the client address that per-IP throttles use.

Client address: Caddy takes it from `CF-Connecting-IP`, and only if the TCP peer is in
`caddy_trusted_proxies`. With `caddy_cloudflare_only` that is the only header read (`caddy_client_ip_headers`
overrides the list; unset it is `CF-Connecting-IP` then `X-Forwarded-For` without `caddy_cloudflare_only`).
Reading `X-Forwarded-For` as well would be unsafe behind Cloudflare: a request from a Cloudflare Worker
reaches the origin through Cloudflare with a Cloudflare address in `CF-Connecting-IP`, which Caddy treats
as no client at all and so moves on to `X-Forwarded-For`, where the Worker's author chooses the address
(a fresh throttle bucket per request, or a victim's address). With `CF-Connecting-IP` alone such requests
keep a Cloudflare address, shared and throttled together. Caddy passes exactly that one address to the app
as `X-Forwarded-For`.

Port 80 is only needed for ACME HTTP-01 and the redirect from `astra.almalinux.org`. A Cloudflare Origin CA
certificate (`caddy_origin_certificate_file` and `caddy_origin_certificate_key_file`; create it in the
Cloudflare dashboard under SSL/TLS > Origin Server for `accounts.almalinux.org` and
`astra.almalinux.org`) replaces ACME on the app site and the redirect hostnames, so Caddy never needs
port 80 and holds no API token. Installing or rotating the certificate files reloads Caddy, which forces a full load even when the Caddyfile is unchanged, so connections are not dropped. Origin CA certificates are trusted by Cloudflare only (Full (strict)), so
every hostname Caddy serves must be proxied (orange cloud). `astra.almalinux.org` is the SSH name and
publishes the origin address while it is DNS-only: proxy it (it only redirects) or drop it from
`caddy_redirect_hostnames`, and reach SSH by a name that is not in public DNS or by the instance's AWS
public name. Cloudflare's own proxy does not carry SSH, so a proxied `astra.almalinux.org` cannot be the SSH name.

Security group commands (set `SG` to the instance's group; the ranges come from `caddy_trusted_proxies`,
here read with `yq` from your vars file):

```
SG=sg-xxxxxxxx
aws ec2 describe-security-groups --group-ids $SG --query 'SecurityGroups[].IpPermissions'   # save this output: it is the rollback
for c in $(yq -r '.caddy_trusted_proxies[] | select(contains(":") | not)' vars.yml); do
  aws ec2 authorize-security-group-ingress --group-id $SG --ip-permissions "IpProtocol=tcp,FromPort=443,ToPort=443,IpRanges=[{CidrIp=$c,Description=cloudflare}]"
done
for c in $(yq -r '.caddy_trusted_proxies[] | select(contains(":"))' vars.yml); do
  aws ec2 authorize-security-group-ingress --group-id $SG --ip-permissions "IpProtocol=tcp,FromPort=443,ToPort=443,Ipv6Ranges=[{CidrIpv6=$c,Description=cloudflare}]"
done
# only after the new rules work through Cloudflare:
aws ec2 revoke-security-group-ingress --group-id $SG --ip-permissions "IpProtocol=tcp,FromPort=443,ToPort=443,IpRanges=[{CidrIp=0.0.0.0/0}]" "IpProtocol=tcp,FromPort=443,ToPort=443,Ipv6Ranges=[{CidrIpv6=::/0}]"
# once the Origin CA certificate is serving (no ACME left):
aws ec2 revoke-security-group-ingress --group-id $SG --ip-permissions "IpProtocol=tcp,FromPort=80,ToPort=80,IpRanges=[{CidrIp=0.0.0.0/0}]" "IpProtocol=tcp,FromPort=80,ToPort=80,Ipv6Ranges=[{CidrIpv6=::/0}]"
```

SSH (22) accepts only the maintainers' addresses (or is closed in favour of SSM Session Manager); the
old open rule is revoked the same way.

**Cloudflare rate-limiting rule.** The app serves about 290 cheap requests per second in total (4 Python
processes), and the app's own throttles cover only login, reset and registration, so a single client
could saturate it. The zone carries one rate-limiting rule (Security > WAF > Rate limiting rules; the free
plan allows one):

- Expression: `not starts_with(http.request.uri.path, "/static/")` (hashed static files are cacheable and
  would otherwise count)
- Characteristics: IP
- Rate: more than 120 requests in 10 seconds
- Action: Block (or Managed Challenge where the plan offers it) for the longest duration the plan allows
  (1 minute on paid plans)

A browser page load is a handful of requests, so real users stay far below it. The plan limits the
available periods and durations: pick the closest option and check the rule against a test client.
Cloudflare answers the blocked client without involving the origin.

Check from a machine outside Cloudflare: `nc -zvw3 <origin-ip> 443` and `nc -zvw3 <origin-ipv6> 443` time
out, `nc -zvw3 <origin-ip> 80` is refused or times out, and
`openssl s_client -connect <origin-ip>:443 -servername accounts.almalinux.org` fails; the site works
through Cloudflare.

### Dropping direct connections (`caddy_cloudflare_only`)

With `caddy_cloudflare_only: true` (production), Caddy drops, without a response, every connection to
the app site whose TCP peer is outside `caddy_trusted_proxies` or loopback. The check uses the real peer
address, so forged forwarded headers don't get past it, and `order abort first` makes it run before
every other handler, the Sentry tunnel included. The play refuses this setting when
`caddy_trusted_proxies` is empty, because every client would be dropped. The `caddy_redirect_hostnames`
are never filtered, so a DNS-only redirect hostname keeps working (it only redirects, and a DNS-only name
publishes the origin address; see above).

Check from a machine outside Cloudflare: `curl -v --resolve accounts.almalinux.org:443:<origin-ip>
https://accounts.almalinux.org/` gets no response, the same over IPv6, the site works through Cloudflare,
and `curl -I https://astra.almalinux.org/` still redirects. Rollback: set it to false and rerun Ansible
(the Caddyfile reloads in place).

### Closing the origin (Authenticated Origin Pulls)

With `caddy_origin_pull_required: true`, Caddy completes a TLS handshake for the app site on 443 only
with a client that presents a certificate signed by the origin-pull CA (`require_and_verify`);
Cloudflare presents it when AOP is on. Anything else, including a direct request to the origin's IP,
fails the handshake before any HTTP happens, so Caddy's body caps and the app never see it.

- Port 80 is not affected: ACME HTTP-01 and the HTTP-to-HTTPS redirect keep working. TLS-ALPN-01 would
  not (it needs 443 without a client certificate), but Caddy falls back to HTTP-01, and Cloudflare in
  front of the hostname makes it unusable anyway. Port 80 still answers direct requests with a redirect
  or an ACME response; neither reaches the app.
- With client auth on, Caddy also insists that the TLS server name matches the `Host` header (421
  otherwise). Cloudflare sends the zone hostname as SNI unless an Origin Rule overrides it.
- The check is tied to the app site's TLS name. The `caddy_redirect_hostnames` are served without asking
  for a certificate, so a DNS-only redirect hostname (grey cloud, pointing straight at the origin) keeps
  working.
- Staging (`caddy_tls_internal: true`) leaves `caddy_origin_pull_required` false; it is not behind Cloudflare.
- The CA lives at `/etc/astra/caddy-tls/origin-pull-ca.pem` (Ansible installs it from
  `caddy_origin_pull_ca_file`; default `infra/systemd/cloudflare-origin-pull-ca.pem`, Cloudflare's shared
  CA from https://developers.cloudflare.com/ssl/static/authenticated_origin_pull_ca.pem, SHA-256
  `9A:1A:C2:B4:BE:15:F9:F2:7E:EE:20:A7:34:CB:A4:E9:89:8F:61:00:1B:3B:D7:C8:4B:69:B5:6A:3E:25:A2:B9`,
  expires 2029-11-01) and the unit mounts `/etc/astra/caddy-tls` read-only at `/etc/caddy/tls`.

**Shared versus per-zone certificate.** Cloudflare's shared certificate is the same for every Cloudflare
customer, so anyone with a Cloudflare account can point their own zone at this origin and pass the check;
it only keeps out everyone who does not use Cloudflare. A per-zone certificate (you generate it, Cloudflare
presents only yours) closes that too, and is the recommended setup: set `caddy_origin_pull_ca_file` to
your CA. It needs Cloudflare API access, which the repo cannot assume, so the shared CA is the default
and the per-zone setup is an operator step (below).

**Order of operations** (each step is safe on its own; the site goes down only if step 5 happens before 3):

1. Cloudflare SSL/TLS mode must be "Full (strict)" (AOP needs Cloudflare to connect over TLS). Check it.
2. Deploy the repo Caddyfile and unit with `caddy_origin_pull_required` unset or false. This installs the CA,
   mounts it, and restarts Caddy once because the unit changed. Check that the site still works and that
   `journalctl -u astra-caddy` shows JSON access lines.
3. Turn AOP on in the Cloudflare zone: SSL/TLS > Origin Server > Authenticated Origin Pulls > **Global**.
   A zone-level or per-hostname AOP certificate, if one is uploaded, takes precedence over the global
   one and is not signed by Cloudflare's shared CA. Cloudflare now presents its certificate; the origin
   does not ask for it yet, so nothing changes. Verify the site.
   *Per-zone variant, instead of the shared certificate* (do this before 5; verify the Cloudflare API calls
   against their current docs, they were not run from the repo):
   ```
   openssl req -x509 -newkey rsa:4096 -nodes -keyout origin-pull-ca.key -out origin-pull-ca.pem -days 3650 -subj "/CN=astra origin-pull CA"
   openssl req -newkey rsa:2048 -nodes -keyout origin-pull.key -out origin-pull.csr -subj "/CN=astra origin-pull"
   printf 'extendedKeyUsage=clientAuth\n' > ext.cnf
   openssl x509 -req -in origin-pull.csr -CA origin-pull-ca.pem -CAkey origin-pull-ca.key -CAcreateserial -out origin-pull.pem -days 825 -extfile ext.cnf
   # upload the leaf and its key to the zone, then enable zone-level AOP (token needs "SSL and Certificates: Edit")
   curl -X POST https://api.cloudflare.com/client/v4/zones/$ZONE_ID/origin_tls_client_auth -H "Authorization: Bearer $CF_TOKEN" -H 'Content-Type: application/json' --data "$(jq -n --rawfile c origin-pull.pem --rawfile k origin-pull.key '{certificate:$c, private_key:$k}')"
   curl -X PUT  https://api.cloudflare.com/client/v4/zones/$ZONE_ID/origin_tls_client_auth/settings -H "Authorization: Bearer $CF_TOKEN" -H 'Content-Type: application/json' --data '{"enabled":true}'
   ```
   Keep `origin-pull-ca.key` offline and put `origin-pull-ca.pem` on the Ansible machine as
   `caddy_origin_pull_ca_file`; rerun Ansible with `caddy_origin_pull_required` still false (installs the CA).
   Leaf certificates expire (825 days above): issue a new one from the same CA and upload it before then;
   Caddy needs no change.
4. Check through Cloudflare (browser or `curl https://accounts.almalinux.org/`) that the site works, and that
   the app log still shows real client IPs.
5. Set `caddy_origin_pull_required: true` and rerun Ansible. The Caddyfile reloads in place, no restart.
6. Verify from a machine outside Cloudflare: `curl -vk --resolve accounts.almalinux.org:443:<origin-ip>
   https://accounts.almalinux.org/` must fail the TLS handshake (curl exits non-zero without an HTTP status; locally it was exit 55/56), and the site still
   works through Cloudflare. Port 80 still redirects.

**Rollback:** set `caddy_origin_pull_required: false` and rerun Ansible (reload), before touching Cloudflare.
If the site is down because Cloudflare's AOP was switched off first, the same fix applies. If Cloudflare
answers 520 right after step 5, it is not presenting a certificate the origin trusts: AOP is still off
for the zone, or a zone-level or per-hostname certificate overrides the global one. Roll back, then check step 3.

**Residual risks.** Cloudflare's ranges are shared: another customer's traffic reaches the security
group and passes the address filter, and is stopped only by the per-zone certificate. The shared
Cloudflare CA does not stop it.

## Caddy access log

Every site block imports the `access_log` snippet: one JSON line per request on stdout, which the
container's journald log driver delivers to `journalctl -u astra-caddy` (or `podman logs astra-caddy`).
It exists so requests that Django never sees (413 body caps, scanner aborts, timeouts, 502s) leave a trace;
abused requests show `status 0` (aborted) or `499` (client went away). Fields include `client_ip` (the
Cloudflare-resolved address), method, host, URI, status, duration and size.

- Redaction matches the app's log (`core/logging_extras.py`): `token`, `invite`, `receipt` and `credential`
  values (also percent-encoded inside `?next=`) and the organization claim path become `[redacted]`, in the
  request URI, the `Referer` header and the response `Location` (Caddy's own port-80 redirect echoes the
  query). Cookie and Authorization are redacted by Caddy itself. The pattern is tested against the shared
  fixture `astra_app/core/tests/data/url_secret_redaction.json`
  (`core.tests.test_caddyfile_policy`); change it only together with `redact_url_secrets`.
- `/_ci/envelope/` (the Sentry browser tunnel, one POST per page view) is left out: it would dominate the log
  and carries no Astra request. Failures of the tunnel still appear in Caddy's runtime log.
- HetrixTools' uptime checks (`GET`/`HEAD` on `/`, `/login`, `/login/` with its User-Agent) are left out too,
  matching `HetrixAccessFilter` in the app's log; `infra/tests/test_caddyfile_render.sh` checks the two agree.
- Nothing ships the journal off the host yet; journald keeps only the current boot.

## Database timeouts

Every process gives up connecting to the database after 5 s, and drops an open connection about 10 s after the
server stops answering (`connect_timeout`, `tcp_user_timeout` and keepalive settings in `config/settings.py`;
the same names in `DATABASE_URL`'s query string override them). Web workers also have PostgreSQL cancel any
statement, a wait for a lock included, after 30 s: `gunicorn.conf.py` sets this, so migrations, tallies run by
jobs and other commands have no limit. `DATABASE_WEB_STATEMENT_TIMEOUT_MS` in `astra.env` changes it (0 turns
it off); don't set `DATABASE_STATEMENT_TIMEOUT_MS` there, which would limit commands too.

## Database TLS

Outside `DEBUG`, Astra connects with `sslmode=verify-full` and `sslrootcert=/etc/ssl/rds/global-bundle.pem`.
The runtime image carries AWS's global RDS CA bundle there (read-only, root-owned; the app runs as uid
10001). Dev and E2E run with `DEBUG` on, so they keep `sslmode=prefer` against the compose Postgres without
TLS. `DATABASE_SSLMODE` / `DATABASE_SSLROOTCERT` in `astra.env`, or `?sslmode=` in `DATABASE_URL`, override
the defaults (`DATABASE_SSLMODE=require` is the emergency rollback).

`verify-full` also checks that the host name in `DATABASE_URL`/`DATABASE_HOST` is one of the certificate's
names: use the RDS/Aurora endpoint, not an IP address or an unrelated CNAME, and make sure the instance
uses a CA from the bundle (`rds-ca-rsa2048-g1` or newer; the retired `rds-ca-2019` is not in it).
`deploy-prod.sh` runs `migrate.sh` with the new image before restarting anything, so a TLS failure stops
the deploy with the old containers still serving.

**Refreshing the bundle.** The Dockerfile's `rds-ca` stage downloads
https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem at build time and fails unless its
SHA-256 equals `RDS_CA_SHA256`. AWS adds CAs ahead of rotations and republishes the file under the same URL,
so a failing build means the bundle changed:

1. `curl -fsS https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem -o /tmp/b.pem && sha256sum /tmp/b.pem`
2. Review what changed (`grep -c BEGIN /tmp/b.pem`; `openssl crl2pkcs7 -nocrl -certfile /tmp/b.pem | openssl pkcs7 -print_certs -noout`).
3. Put the new digest in `ARG RDS_CA_SHA256` in the `Dockerfile`, build and deploy.
4. Do this well before AWS rotates the CA of your instance (RDS announces rotations in the console and by
   email) and keep both the old and the new CA in the bundle until the instance has moved.

Last pinned: 2026-12-19, SHA-256 `90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b`
(114 certificates).

## Ansible provisioning

Run the playbook from your machine against the host; `infra/ansible/vars.example.yml` lists every variable:

```bash
cd infra/ansible
ansible-playbook -i '<host>,' -u ec2-user --private-key ~/.ssh/<key> astra_ec2.yml -e @vars.yml
```

The playbook installs podman, copies the systemd units and Caddyfile, writes `/etc/astra/astra.env`
(if missing), installs the deployment scripts under `/usr/local/bin` and the scheduled-job timers. Env
changes restart the app instances one at a time (`astra-rolling-restart.sh`); Caddy restarts only when
its unit or image changes, and Caddyfile changes reload in place. Use `--check --diff` first on a host
you haven't touched in a while.

## Environment file updates

Ansible writes and updates the lines in `/etc/astra/astra.env` and `/etc/astra/caddy.env` for the
variables you pass (database endpoint, S3 settings, FreeIPA settings, etc.) and leaves the rest alone.
Keep secrets (`database_password`, `freeipa_service_password`, `secret_key`) out of the repo: pass them
with `-e`, ansible-vault, or edit the file on the host.

### Never quote values in `astra.env`

The app receives the file through `podman run --env-file`, which keeps quotes literally. A quoted
list such as `MEMBERSHIP_EMBARGOED_COUNTRY_CODES='CU,IR,...'` would silently lose its first and last
entries, so Astra refuses to start when a value starts and ends with the same quote character.
Write `KEY=value`, with spaces and `<>` as they are. The deploy and rollback scripts only read
`APP_IMAGE` and `PUBLIC_BASE_URL` from the file (they don't source it), so it need not be valid shell.

After updating the env file on the host:

```bash
sudo /usr/local/bin/astra-rolling-restart.sh
```

Caddy only needs a restart when its unit or `CADDY_IMAGE` changes; Caddyfile changes reload in place.

### Caddy image updates

`CADDY_IMAGE` in `caddy.env` is pinned by digest (`docker.io/library/caddy:<version>@sha256:...`).
`deploy-prod.sh` pulls it after the app restart and restarts Caddy only when the pulled image differs from
the running one, so a deploy applies a bump. To bump: pick the new version, take the digest of the
multi-arch index with `skopeo inspect --format '{{.Digest}}' docker://docker.io/library/caddy:<version>`,
update `infra/systemd/caddy.env`, `caddy.env.example` and `caddy_image` in `infra/ansible/vars.example.yml`,
set the same value in `/etc/astra/caddy.env` on the host (Ansible does it when `caddy_image` is passed), and
run `deploy-prod.sh`.

## Image signatures

CI signs every pushed image with cosign (`.github/workflows/deploy.yml`), and podman on the host
refuses to pull `ghcr.io/almalinux/astra` unless a valid signature exists, so a tampered or unbuilt
image can't be deployed. CI signs the multi-arch index and each platform manifest (`--recursive`).
The deploy scripts record and later pull the linux/amd64 digest (`app-image.env`, `last_app_image`,
`deploy-prod-sha.sh`), and podman checks the signature of the digest it pulls. A CI step fails the
publish unless both the index and the linux/amd64 digest verify.

It uses a key pair rather than keyless signing: podman's `policy.json` can only match a Fulcio identity
by e-mail address, and a GitHub Actions identity is a workflow URL. cosign 3 has to be told to write
the layout podman reads (a `sha256-<digest>.sig` tag); the workflow sets those flags. The private key
and its password are the repository secrets `COSIGN_PRIVATE_KEY` and `COSIGN_PASSWORD`; the public key
is `infra/cosign.pub`.

Setting up a host (the image it runs must already be signed, or the next pull of that digest, for
example a rollback, is refused):

1. Install the key and the policy. Keep the existing entries of `/etc/containers/policy.json`
   (the Red Hat registries) and add one for the app image under `transports.docker`:

   ```bash
   sudo install -m 0644 infra/cosign.pub /etc/containers/astra-cosign.pub
   sudo tee /etc/containers/registries.d/astra.yaml <<'EOF'
   docker:
     ghcr.io/almalinux/astra:
       use-sigstore-attachments: true
   EOF
   ```

   ```json
   "ghcr.io/almalinux/astra": [
     {
       "type": "sigstoreSigned",
       "keyPath": "/etc/containers/astra-cosign.pub",
       "signedIdentity": {"type": "matchRepository"}
     }
   ]
   ```

2. `sudo podman pull ghcr.io/almalinux/astra:latest` and
   `sudo podman pull "$(cut -d= -f2- /etc/astra/app-image.env)"` must succeed, and
   `sudo podman pull ghcr.io/almalinux/astra:2d0f67c` (unsigned) must fail with "A signature was
   required, but no signature exists". `deploy-prod.sh`, `deploy-prod-sha.sh` and `rollback-prod.sh` pull
   through podman, so they are covered; so are the migration container and `astra-manage.sh`, which use the
   already pulled image.

An image whose platform manifest has no signature can't be pulled while the policy is on. To roll back to
one, remove the `ghcr.io/almalinux/astra` entry for the pull and put it back afterwards.

To rotate the key, generate a new pair (`cosign generate-key-pair`), update the secrets, `infra/cosign.pub`
and `/etc/containers/astra-cosign.pub`, and re-sign the images you want to keep (`cosign sign` with the
same flags as the workflow, `--recursive` included) before pulling again.

## FreeIPA connection and service account

Outside `DEBUG`, Astra stops at startup unless `FREEIPA_HOST` is set (no default) and
`FREEIPA_SERVICE_USER` is set and is not `admin`, because a wrong value sends every login password and
the service-account password to the wrong place. `FREEIPA_CA_BUNDLE`, if set, must point at an existing
file. `manage.py migrate`, `collectstatic` and similar commands skip these checks, like the other
runtime secrets.

`FREEIPA_HOST` is an ordered, comma-separated list of FreeIPA servers (production:
`ipa02.awsuseast1.ipa.almalinux.org,ipa01.awsuseast1.ipa.almalinux.org`, the two replicas in this host's
FreeIPA location). Astra uses the first host that accepts a connection and stays on it for that login
session. It moves to the next host only when a connection can't be made or at login, never after a
request has reached a server, because the replicas copy changes with some lag and a retried write could
be applied twice. Every dead host costs `FREEIPA_CONNECT_TIMEOUT_SECONDS` before the next is tried, so
keep the list short. The first host also names the OTP issuer shown in authenticator apps; don't reorder
the list without checking that. The FreeIPA circuit breaker opens only when every host fails.

TLS verification is a choice, not a startup requirement: `FREEIPA_VERIFY_SSL=false` is accepted (and
urllib3's `InsecureRequestWarning` stays silenced), but then anyone who can intercept traffic to FreeIPA
reads every login password and the service-account password. Turn verification on as below.

The service account belongs to the "Astra Service" role, not to `admins`. The role holds FreeIPA's
User, Stage User, Group and FAS Agreement administrator privileges plus an "Astra Service" privilege
with four custom permissions: write on the FAS and profile attributes Astra saves, write on the FAS
group attributes, and read and disable (never read the secret of, never delete) OTP tokens. The stock
permissions already exclude members of `admins`, and the custom ones do too. The account can still set
the password of any non-admin user, because registration and password reset need it.

Create the role on a FreeIPA server with `infra/ansible/freeipa_astra_service_role.yml`; the steps are
below.

### Turning on TLS verification (operator step)

FreeIPA runs its own CA, so verify against it with `FREEIPA_CA_BUNDLE`; the bundle replaces
`FREEIPA_VERIFY_SSL`. `astra-app@.service` mounts the host's `/etc/ipa` read-only, without relabelling
(sssd and certmonger use it, and its files already carry the `etc_t` label the containers can read). On
a host enrolled in FreeIPA (production is) the CA is already at `/etc/ipa/ca.crt`, so nothing needs
copying, and when FreeIPA's CA is renewed `ipa-certupdate` replaces the file and a rolling restart picks
it up. The unit creates an empty `/etc/ipa` on a host that isn't enrolled, so the mount source always
exists; an empty directory doesn't make `ipa-client-install` treat the host as enrolled. Run as root on
the Astra host:

1. Check that `/etc/ipa/ca.crt` signs the web certificate of every host in `FREEIPA_HOST`. On a host that
   isn't enrolled, first copy the CA from a FreeIPA server's `/etc/ipa/ca.crt` to `/etc/ipa/ca.crt`
   (`sudo install -m 0644 -o root -g root /tmp/ipa_ca.crt /etc/ipa/ca.crt`).

   ```bash
   # must print "Verification: OK" for each host in FREEIPA_HOST:
   for h in ipa02.awsuseast1.ipa.almalinux.org ipa01.awsuseast1.ipa.almalinux.org; do
     echo | openssl s_client -connect "$h":443 -servername "$h" -verify_hostname "$h" \
       -CAfile /etc/ipa/ca.crt -no-CApath -no-CAstore -verify_return_error 2>&1 | grep -E 'Verif|error'
   done
   ```

   `-no-CApath -no-CAstore` make openssl trust only that file. Enrolment adds FreeIPA's CA to the host's
   own trust store, so without them the check passes whatever the file holds. The app containers don't
   use the host's store. If the check fails, FreeIPA's web certificate is not signed by that CA (for
   example, an externally issued one): use the CA that did sign it instead. Check the CA's expiry with
   `openssl x509 -in /etc/ipa/ca.crt -noout -enddate`.

2. Edit `/etc/astra/astra.env`: add `FREEIPA_CA_BUNDLE=/etc/ipa/ca.crt` and delete the
   `FREEIPA_VERIFY_SSL` line (the bundle wins anyway, so the line is harmless).

3. Restart the instances one at a time: `sudo /usr/local/bin/astra-rolling-restart.sh`. A wrong path
   stops the app at startup with "FREEIPA_CA_BUNDLE is not a file".

`astra_ec2.yml` sets `FREEIPA_CA_BUNDLE=/etc/ipa/ca.crt` whenever that file exists on the host and
restarts the apps. On a host that isn't enrolled, pass `freeipa_ca_cert_file` (a path to the CA file on
the machine running Ansible) and it installs the file there first.

### Moving production to the least-privilege account

1. Create the role and put the existing service account (`bind-astra` in production) in it. The
   account stays in `admins` for now, so nothing changes yet:

   ```bash
   cd infra/ansible
   ansible-playbook -i '<ipa-host>,' -u <ssh user> freeipa_astra_service_role.yml \
     -e ipa_domain=<ipa domain, e.g. almalinux.org> -e freeipa_service_user=bind-astra \
     -e ipa_admin_password=<FreeIPA admin password>
   ```

2. Take the account out of `admins` (on the IPA server, with an admin ticket) and check Astra still
   works: sign in, save a profile, create and delete an OTP token, and in the admin disable a user's
   OTP tokens. This also drops the account's nested membership in the groups that contain `admins`
   (`astra-admins`, `lumina-admins`); nothing in Astra needs that.

   ```bash
   ipa group-remove-member admins --users=bind-astra
   ```

   If something is denied, put it back with `ipa group-add-member admins --users=bind-astra`, then
   find the missing permission. `journalctl -u 'astra-app@*' | grep -i 'insufficient access'` shows
   the denied operation.

`astra_ec2.yml` refuses a `freeipa_service_user` of `admin`, matching the startup check.

## Sponsorship invoice payment details

Sponsorship invoices print the bank/payment instructions from a plain-text file on the host, so they
can only be changed by root, never through the repo or the app. Ansible creates `/etc/astra/invoices/`
and the app units mount it read-only; create the file by hand:

```bash
sudo install -m 0644 -o root -g root /dev/stdin /etc/astra/invoices/payment-details.txt <<'EOF'
Pay by ACH, Wire
Bank: ...
Account Number: ...
EOF
```

and make sure `/etc/astra/astra.env` contains
`SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE=/etc/astra/invoices/payment-details.txt`. Until the file exists,
`manage.py check` reports `core.W002` and reminders are sent without invoices.

`operations_daily` emails the FreeIPA admins if the file becomes unreadable, stops mentioning both
"Bank" and "Account Number", or changes in any way since the previous day's check. After editing it on
purpose, expect one "changed" alert the next morning.

## Deployment scripts

Ansible installs the following scripts:

- `/usr/local/bin/deploy-prod.sh` (pull the `APP_IMAGE` channel from `astra.env`, run migrations, restart app instances in order, then pull `CADDY_IMAGE` and restart Caddy if it changed)
- `/usr/local/bin/rollback-prod.sh [--force]` (roll back to the previous digest stored in `/etc/astra/last_app_image`; see "Rollback and the database" below)
- `/usr/local/bin/deploy-prod-sha.sh <sha256|sha256:hash|image@sha256:hash>` (deploy a specific digest)
- `/usr/local/bin/astra-rolling-restart.sh` (restart `astra-app@1`, wait for `/readyz`, then `@2`; also run by the Ansible handler when `astra.env` changes, so Caddy is not restarted)
- `/usr/local/bin/astra-manage.sh <command> [args]` (run `manage.py` in whichever app container is running)

`APP_IMAGE` in `astra.env` is the deploy channel (a tag such as `ghcr.io/almalinux/astra:latest`) and is
never rewritten by the scripts. Each deploy, digest deploy or rollback records the digest it deploys in
`/etc/astra/app-image.env`, which `astra-app@.service` loads after `astra.env` so it wins. "Deploy latest"
therefore always follows the channel, even after a rollback. To change the channel, edit `astra.env` (or
pass `app_image` to Ansible) and run `deploy-prod.sh`. `deploy-prod.sh` keeps `/etc/astra/last_app_image`
(and `last_app_migrations`) pointing at the image that was running before the latest deploy, and leaves
them alone when the image is already running, so a retry does not erase the way back.

Do not deploy a release that changes the tally algorithm version while an election is open or closed but not yet tallied. An election started with the config manifest is tallied only by a release implementing the version its manifest records. An election started before the manifest existed is counted with the rules of whatever release tallies it; tally it first if voters were told the old rules.

### Rollback and the database

`rollback-prod.sh` only swaps the image; it never touches the schema. Each deploy that changes the image
saves the applied migrations to `/etc/astra/last_app_migrations`. Before rolling back, the script lists
the migrations applied since then and stops unless you pass `--force` (it also stops when no snapshot
exists, as on a host whose last deploy predates the snapshot, or when the migrations cannot be listed,
for example with the database down). `--force` skips the check entirely. If the list is empty the old code runs on
the same schema and the rollback needs no flag.

When migrations are listed, the old code may fail or corrupt data on the newer schema. Either:

- restore the database first: Aurora point-in-time restore (new cluster, then point `DATABASE_HOST` at it)
  or a manual snapshot taken before the deploy, then rollback; or
- if every listed migration is additive (new tables or nullable columns), `--force` is usually safe, but
  check each one in the repo first.

Take a manual Aurora snapshot before any deploy that includes migrations; the host has no AWS
credentials, so the deploy scripts can't do it.

Script tests (stubbed podman/systemctl, no host needed): `infra/tests/test_deploy_scripts.sh`. The
`docker/migrate.sh` retry test must run inside the app image, see `infra/tests/test_migrate_retries.sh`.
`infra/tests/test_playbook_guards.sh` runs the playbook's guard tasks against localhost (needs `ansible-playbook`).

The playbook refuses to run with an empty `caddy_trusted_proxies` unless `caddy_tls_internal` is true, and writes
`FREEIPA_VERIFY_SSL` only when `freeipa_verify_ssl` is set, so a vars file that omits either cannot weaken the host.
CI builds, pushes and signs images only from `master`, `main` and `staging`; the host accepts any signed digest.

## Scheduled jobs

Ansible installs systemd timers (UTC), all running `astra-manage@<command>.service`, which calls
`astra-manage.sh`. That picks the first running container of `astra-app-1` / `astra-app-2`, so a
restarting or crash-looping instance doesn't stop the jobs.

| Timer | Runs | When |
| --- | --- | --- |
| `astra-operations-hourly.timer` | `operations_hourly` | every hour |
| `astra-operations-daily.timer` | `operations_daily` | 00:01 daily |
| `astra-operations-weekly.timer` | `operations_weekly` | Wednesdays 00:05 |
| `astra-send-queued-mail.timer` | `send_queued_mail` | 10 s after each run finishes |
| `astra-process-mail-runs.timer` | `process_mail_runs` | 5 s after each run finishes |

`process_mail_runs` renders the emails of bulk runs (Send Mail, election start and reminders, invitation
resends) into the mail queue that `send_queued_mail` then delivers. Runs are stored in the database, so a
deploy or crash only pauses one: the next tick carries on from the recipients still pending. A run whose passes
fail `MAIL_RUN_MAX_FAILED_PASSES` times in a row (default 20) is marked failed and logs an
`astra.mail_run.failed` error with its `run_id`; after fixing the cause, resume it with
`sudo /usr/local/bin/astra-manage.sh requeue_mail_run <run_id>`. Without this
timer a bulk run never starts, and the progress dialog stays at 0%.

Everything a job prints lands in the journal under the tag `astra-<command>`:

```bash
systemctl list-timers 'astra-*'
journalctl -t astra-operations_daily --since today
sudo systemctl start astra-manage@operations_hourly.service   # run one now
```

A failing job starts `astra-manage-failed@<command>.service` (`OnFailure=`), which logs an error line
tagged `astra-manage`. There is no heartbeat or external alert; to notify someone, add a drop-in to
`astra-manage-failed@.service`. The journal only keeps the current boot unless persistent journald is
configured, so check it after a reboot before assuming a job never ran.

`operations_daily` also runs `clearsessions` and `cleanup_mail` (not in dry runs): sent mail, its logs and
its attachments are deleted after `MAIL_RETENTION_DAYS` (default 500), together with the bulk mail runs
(`cleanup_mail_runs`) that queued them.

The daily operations job includes FreeIPA membership reconciliation in report mode by default and alerts members
of the configured `FREEIPA_ADMIN_GROUP` when drift or failures are detected.

### Disposable email addresses

Registration and the profile email settings refuse throwaway and alias addresses. Two values in
`/etc/astra/astra.env` control the list:

- `DISPOSABLE_EMAIL_DOMAINS_URL`: a text file of domains, one per line. `operations_daily` downloads it with
  `disposable_email_domains_refresh`, and that job fails while the variable is empty.
- `DISPOSABLE_EMAIL_PROTECTED_DOMAINS`: comma-separated major email providers that the list must never block.
  While it is empty the job logs a warning.

A failed or suspicious download (empty, malformed, shrunk by more than half, or naming a protected domain) fails
the job and keeps the stored list. On a new database the list is empty until the first run, so run it once by hand:

```bash
sudo /usr/local/bin/astra-manage.sh disposable_email_domains_refresh
```

To let someone in, or to block something the list misses, add an Allow or Block rule in the admin under
Settings > Email address rules. A rule names a full address or a domain with its subdomains; the most specific
rule wins, and rules win over the list. Email alias services need Block rules, as lists of disposable domains
usually leave them out. Refusals are logged with the domain
(`Disposable email address refused domain=...`).
