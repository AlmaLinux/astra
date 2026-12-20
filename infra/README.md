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
- Security group: 80 and 443 open to the internet (see "Origin exposure"), SSH restricted, and egress
  open enough to reach GHCR, SES, Sentry, S3 and FreeIPA. A fixed Elastic IP, so DNS survives a stop/start.
- Root and data EBS volumes encrypted.
- Aurora: backups on with enough retention, deletion protection on, storage encrypted, and a manual
  snapshot before deploys that include migrations (see "Rollback and the database").
- Media bucket: no public access except what the app serves intentionally; versioning enabled (it holds
  sponsorship invoices and election artefacts); the IAM key in `astra.env` scoped to that bucket.
- Alarms: instance status checks, Aurora CPU and storage, SES bounces and complaints, and an external
  uptime check on `/readyz`.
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

Each app instance runs gunicorn's threaded worker (`gunicorn.conf.py`: 2 workers x 4 threads, so 16
concurrent requests across the two instances). Caddy protects those threads from slow or oversized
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
  its own matcher in the Caddyfile, or it is limited to 1 MB.
- Caddy's container limit (`--memory=1g` in `astra-caddy.service`) is sized from the buffers: each
  in-flight body is held in memory until the app answers, so 1 GiB covers about 900 concurrent default
  requests at the 1 MB cap (the worst case for anonymous traffic), 150 image uploads or 40 attachment
  uploads, on top of Caddy's own use of roughly 100 MB. Past that the kernel kills Caddy and it restarts.
- Upstream connections: Caddy keeps idle connections to gunicorn for 60 s (`keepalive` in `astra_upstream`)
  and gunicorn keeps them for 75 s (`keepalive` in `gunicorn.conf.py`). The server side must outlive the
  proxy side, otherwise a POST sent on a connection gunicorn just closed fails with a 502 that Caddy
  cannot retry.
- Upstream response headers must arrive within 90 s (Cloudflare gives up at 100 s); a timeout counts as
  a failure for Caddy's passive health check. gunicorn does not kill a slow request (its `timeout` only
  watches the worker heartbeat), so a membership CSV confirm that outlasts 90 s shows the admin a gateway
  error but keeps running to the end; re-importing the same file afterwards is safe.

Browser Sentry events are posted to `/_ci/envelope/`, which Caddy rewrites to
`/api/<project id>/envelope/` on the DSN's ingest host, without cookies, the page URL (`Referer`) or the visitor's address. The
host and project id come from the `sentry_dsn` Ansible variable (the same value as `SENTRY_DSN` in
`astra.env`); without it the route does not exist and browser events are lost. Keep the two in sync.

## Origin exposure

Ports 80 and 443 stay open to the internet (the security group is not restricted to Cloudflare), so
without the next section the origin can be reached around Cloudflare. The Caddy limits above are the
protection at the origin. Port 80 stays open for the ACME HTTP-01 challenge.
`caddy_trusted_proxies` makes Caddy believe `CF-Connecting-IP` only from Cloudflare's published ranges
(https://www.cloudflare.com/ips-v4 and /ips-v6), so a direct connection cannot choose the client
address that per-IP throttles use. Cloudflare changes the ranges rarely: compare the lists when
touching this file, update `caddy_trusted_proxies` in `infra/ansible/vars.example.yml` and your real vars file, and rerun
Ansible (the Caddyfile reloads without dropping connections).

### Closing the origin (Authenticated Origin Pulls)

With `caddy_origin_pull_required: true`, Caddy completes a TLS handshake on 443 only with a client that
presents a certificate signed by the origin-pull CA (`require_and_verify`); Cloudflare presents it when
AOP is on. Anything else, including a direct request to the origin's IP, fails the handshake before any
HTTP happens, so Caddy's body caps and the app never see it.

- Port 80 is not affected: ACME HTTP-01 and the HTTP-to-HTTPS redirect keep working. TLS-ALPN-01 would
  not (it needs 443 without a client certificate), but Caddy falls back to HTTP-01, and Cloudflare in
  front of the hostname makes it unusable anyway. Port 80 still answers direct requests with a redirect
  or an ACME response; neither reaches the app.
- With client auth on, Caddy also insists that the TLS server name matches the `Host` header (421
  otherwise). Cloudflare sends the zone hostname as SNI unless an Origin Rule overrides it.
- Staging (`caddy_tls_internal: true`) leaves `caddy_origin_pull_required` false; it is not behind Cloudflare.
- The CA lives at `/etc/astra/caddy-tls/origin-pull-ca.pem` (Ansible installs it from
  `caddy_origin_pull_ca_file`; default `infra/systemd/cloudflare-origin-pull-ca.pem`, Cloudflare's shared
  CA from https://developers.cloudflare.com/ssl/static/authenticated_origin_pull_ca.pem, SHA-256
  `9A:1A:C2:B4:BE:15:F9:F2:7E:EE:20:A7:34:CB:A4:E9:89:8F:61:00:1B:3B:D7:C8:4B:69:B5:6A:3E:25:A2:B9`,
  expires 2029-11-01) and the unit mounts `/etc/astra/caddy-tls` read-only at `/etc/caddy/tls`.

**Shared versus per-zone certificate.** Cloudflare's shared certificate is the same for every Cloudflare
customer, so anyone with a Cloudflare account can point their own zone at this origin and pass the check;
it only keeps out everyone who does not use Cloudflare. A per-zone certificate (you generate it, Cloudflare
presents only yours) closes that too, and is the recommended end state. It needs Cloudflare API access,
which the repo cannot assume, so the shared CA is the default and the per-zone setup is an operator step
(below). Until then the residual risk is "another Cloudflare customer who learns the origin address".

**Order of operations** (each step is safe on its own; the site goes down only if step 5 happens before 3):

1. Cloudflare SSL/TLS mode must be "Full (strict)" (AOP needs Cloudflare to connect over TLS). Check it.
2. Deploy the repo Caddyfile and unit with `caddy_origin_pull_required` unset or false (the prod hand-written
   Caddyfile: `agent-output/prod-Caddyfile-stopgap`; its AOP lines stay commented). This installs the CA,
   mounts it, and restarts Caddy once because the unit changed. Check that the site still works and that
   `journalctl -u astra-caddy` shows JSON access lines.
3. Turn AOP on in the Cloudflare zone (SSL/TLS > Origin Server > Authenticated Origin Pulls). Cloudflare now
   presents its certificate; the origin does not ask for it yet, so nothing changes. Verify the site.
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
If the site is down because Cloudflare's AOP was switched off first, the same fix applies.

**Residual risks.** The security group still allows 80/443 from anywhere, and the origin IP can leak, so
an attacker can still open a TCP connection and fail a handshake (cheap for Caddy; no app thread involved).
Restricting the security group to Cloudflare's ranges would add a network-layer layer; it was not chosen.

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
- Nothing ships the journal off the host yet; journald keeps only the current boot.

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

CI signs every pushed image digest with cosign (`.github/workflows/deploy.yml`), and podman on the host
refuses to pull `ghcr.io/almalinux/astra` unless a valid signature exists, so a tampered or unbuilt
image can't be deployed. It uses a key pair rather than keyless signing: podman's `policy.json` can only
match a Fulcio identity by e-mail address, and a GitHub Actions identity is a workflow URL. cosign 3 has
to be told to write the layout podman reads (a `sha256-<digest>.sig` tag); the workflow sets those flags.
The whole chain (cosign 3 signing, `policy.json`, `registries.d`) was checked against a local registry
with `skopeo copy`: the signed image copied, an unsigned one was rejected.

One-time setup, in this order (the first publish after the workflow change fails at the signing step
until the secrets exist, and a host with the policy rejects every unsigned image):

1. Generate the key pair on a trusted machine: `cosign generate-key-pair` (set a password).
2. Add the repository secrets `COSIGN_PRIVATE_KEY` (the contents of `cosign.key`) and `COSIGN_PASSWORD`.
   Keep `cosign.key` out of the repo; commit `cosign.pub` as `infra/cosign.pub`.
3. Let CI publish one image (the `sha256-<digest>.sig` tag appears next to it in GHCR).
4. On the host, install the key and the policy. Keep the existing entries of `/etc/containers/policy.json`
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

5. `sudo podman pull ghcr.io/almalinux/astra:latest` must now succeed for a signed image, and
   `sudo podman pull ghcr.io/almalinux/astra:<an older, unsigned tag>` must fail with "A signature was
   required, but no signature exists". `deploy-prod.sh` and `deploy-prod-sha.sh` pull through podman, so they
   are covered; so is the migration container and `astra-manage.sh`, which use the already pulled image.

To rotate the key, generate a new pair, update the secrets and `/etc/containers/astra-cosign.pub`, and re-sign
the image you want to keep (`cosign sign` with the same flags as the workflow) before pulling again.
## FreeIPA connection and service account

Outside `DEBUG`, Astra stops at startup unless `FREEIPA_HOST` is set (no default) and
`FREEIPA_SERVICE_USER` is set and is not `admin`, because a wrong value sends every login password and
the service-account password to the wrong place. `FREEIPA_CA_BUNDLE`, if set, must point at an existing
file. `manage.py migrate`, `collectstatic` and similar commands skip these checks, like the other
runtime secrets.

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
`FREEIPA_VERIFY_SSL`. Nothing in a deploy depends on this. `astra-app@.service` always mounts the
directory `/etc/astra/ipa` (read-only, created by the unit and by `astra_ec2.yml`), so the file can be
added to a running host at any time. Run as root on the Astra host:

1. Get FreeIPA's CA certificate onto the host and check it signs FreeIPA's web certificate:

   ```bash
   scp <ipa-host>:/etc/ipa/ca.crt ipa_ca.crt
   scp ipa_ca.crt <astra-host>:/tmp/ipa_ca.crt
   # on the Astra host:
   sudo install -d -m 0755 /etc/astra/ipa
   sudo install -m 0644 -o root -g root /tmp/ipa_ca.crt /etc/astra/ipa/ca.crt
   # must print "Verification: OK" (use the FREEIPA_HOST value):
   echo | openssl s_client -connect <FREEIPA_HOST>:443 -servername <FREEIPA_HOST> \
     -CAfile /etc/astra/ipa/ca.crt -verify_return_error 2>&1 | grep -E 'Verif|error'
   ```

   If this fails, FreeIPA's web certificate is not signed by that CA (an externally issued one):
   use the CA that did sign it instead.

2. Edit `/etc/astra/astra.env`: add `FREEIPA_CA_BUNDLE=/etc/astra/ipa/ca.crt` and delete the
   `FREEIPA_VERIFY_SSL` line (the bundle wins anyway, so the line is harmless).

3. Install the current `astra-app@.service` if the host still has one without the `/etc/astra/ipa`
   mount (rerun `astra_ec2.yml`), then restart the instances one at a time:
   `sudo /usr/local/bin/astra-rolling-restart.sh`. A wrong path stops the app at startup with
   "FREEIPA_CA_BUNDLE is not a file".

Alternatively pass `freeipa_ca_cert_file` (a path to the CA file on the machine running Ansible) to
`astra_ec2.yml`; it installs the file, sets `FREEIPA_CA_BUNDLE` and restarts the apps.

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

## Upgrading the current production host

One-time steps for the host that runs an older release than master. Do them before or right after the first
deploy that includes the matching change, then delete this whole section: a host built by Ansible from
scratch needs none of it.

### Hardened units and image

Before the first deploy that has them, or the app can't read its mounts and Caddy can't write `/data`:

```bash
# The app runs as uid 10001 and reads these through bind mounts.
sudo chown root:10001 /etc/astra/rekor-signing-key.pem && sudo chmod 0640 /etc/astra/rekor-signing-key.pem
sudo chown root:10001 /etc/astra/invoices /etc/astra/invoices/payment-details.txt
sudo chmod 0750 /etc/astra/invoices && sudo chmod 0640 /etc/astra/invoices/payment-details.txt
# Caddy keeps root but drops DAC_OVERRIDE, so root must own its data directory (older Ansible
# runs gave it to uid 1000).
sudo chown -R root:root /var/lib/caddy
sudo systemctl daemon-reload
```

The production units mount `payment-details.txt` directly instead of the `invoices/` directory; give
whichever path the unit mounts the same owner and mode. Then restart (`astra-rolling-restart.sh`, and
`sudo systemctl restart astra-caddy.service`). Check afterwards: `sudo podman exec astra-app-1 id -u`
prints 10001, `sudo podman exec astra-app-1 python manage.py check` lists no `core.W002`, and
`sudo podman logs astra-caddy` shows no permission errors.

### Shared `/tmp`

Before the first deploy with the new unit; a missing directory makes podman fail to start the app:

```bash
sudo install -d -m 0700 -o 10001 -g 10001 /var/lib/astra-tmp
echo 'd /var/lib/astra-tmp 0700 10001 10001 1d' | sudo tee /etc/tmpfiles.d/astra-app.conf
sudo systemctl daemon-reload
```

Then restart with `astra-rolling-restart.sh` and run the checks in "Shared `/tmp`".

### Quoted values in `astra.env`

Before deploying an image that has the quote check, or the app won't start:

```bash
sudo cp -p /etc/astra/astra.env /etc/astra/astra.env.bak
sudoedit /etc/astra/astra.env   # or the sed below
sudo sed -i -E "s/^(FREEIPA_FILTERED_USERNAMES|MEMBERSHIP_EMBARGOED_COUNTRY_CODES)='(.*)'$/\1=\2/" /etc/astra/astra.env
grep -nE "^[A-Za-z_]+=(['\"]).*\1$" /etc/astra/astra.env   # must print nothing; fix any other hit by hand
grep -E '^(FREEIPA_FILTERED_USERNAMES|MEMBERSHIP_EMBARGOED_COUNTRY_CODES)=' /etc/astra/astra.env
```

The embargo line should read `MEMBERSHIP_EMBARGOED_COUNTRY_CODES=CU,IR,KP,MM,RU,VE` (add `SY` if it is
missing; the app's default list is `CU,IR,KP,MM,RU,SY,VE`). Then restart one instance at a time
(`sudo systemctl restart astra-app@1.service`, wait for `/readyz`, then `@2`). Afterwards confirm in the
container: `sudo podman exec astra-app-1 env | grep -E 'EMBARGOED|FILTERED'` shows no quotes. Once the
setting is fixed, re-run the embargoed-members report, which emails the membership committee
(`sudo /usr/local/bin/astra-manage.sh membership_embargoed_members --force`; `--force` because the
digest may already have gone out today), and review any new hits, since Cuba and Venezuela were not
embargoed while the list was broken.

### From cron to timers

The production host has root crontab entries and a hand-installed `astra-send-queued-mail.timer`/`.service`.
Once Ansible (or the manual copy below) has installed the new units, remove the old schedulers, or the
jobs run twice. Run this from a checkout of the repo, or copy the files over first:

```bash
sudo install -m 0755 infra/ansible/files/astra-manage.sh /usr/local/bin/astra-manage.sh
sudo install -m 0644 infra/systemd/astra-manage@.service infra/systemd/astra-manage-failed@.service \
  infra/systemd/astra-operations-{hourly,daily,weekly}.timer infra/systemd/astra-send-queued-mail.timer \
  infra/systemd/astra-process-mail-runs.timer /etc/systemd/system/
sudo systemctl disable --now astra-send-queued-mail.timer   # stops the hand-made timer first
sudo rm -f /etc/systemd/system/astra-send-queued-mail.service
sudo crontab -e   # delete every astra line (operations_hourly/daily/weekly and send_queued_mail)
sudo systemctl daemon-reload
sudo systemctl enable --now astra-operations-{hourly,daily,weekly}.timer astra-send-queued-mail.timer \
  astra-process-mail-runs.timer
sudo /usr/local/bin/astra-manage.sh clearsessions   # first run clears the 1,900+ session backlog
systemctl list-timers 'astra-*'
```

The first `operations_daily` after this deletes any sent mail older than 500 days.

### Elections held under algorithm 1.0

The first release with Algorithm 2.0 needs a one-time step for the two elections held under 1.0 (chain
version 1): their stored `public-ballots.json` files use the 1.0 format, which the current
`verify-ballot-chain.py` rejects. After the deploy, copy the two stored files aside, then run
`astra-manage.sh regenerate_election_artifacts 1 2`. The ballots are the same; the files gain the election
number and chain details. See "Publish" in `docs/runbooks/meek-stv-elections.md`.
