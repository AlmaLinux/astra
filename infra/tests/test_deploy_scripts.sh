#!/usr/bin/env bash
# Exercises deploy-prod.sh, deploy-prod-sha.sh and rollback-prod.sh against stubbed
# podman/systemctl/curl/sleep, with /etc/astra redirected to a scratch directory.
# Run from anywhere: infra/tests/test_deploy_scripts.sh
set -uo pipefail

script_dir=$(cd "$(dirname "$0")" && pwd)
files_dir="$script_dir/../ansible/files"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
etc="$work/etc"
stub_state="$work/state"
mkdir -p "$etc" "$stub_state" "$work/bin"

export ASTRA_ETC_DIR="$etc" STUB_STATE="$stub_state" PATH="$work/bin:$PATH"

# podman stub, driven by files in $STUB_STATE:
#   running_digest        digest of the image the running container uses (absent: none running)
#   channel_digest        what a pulled tag resolves to
#   migrations_applied    output of `showmigrations --plan` run against any image
#   migrate_rc            exit code of `migrate.sh` (default 0)
#   caddy_image_id        id of the image CADDY_IMAGE resolves to after a pull
#   caddy_running_id      id of the image the running astra-caddy container uses (absent: not running)
# Every invocation is appended to $STUB_STATE/podman.log.
cat > "$work/bin/podman" <<'EOF'
#!/usr/bin/env bash
echo "podman $*" >> "$STUB_STATE/podman.log"
case "$1 $2" in
  "inspect astra-app-1")
    [[ -f "$STUB_STATE/running_digest" ]] && echo "running-image-id" ;;
  "inspect astra-caddy")
    [[ -f "$STUB_STATE/caddy_running_id" ]] && cat "$STUB_STATE/caddy_running_id" || exit 1 ;;
  "image inspect")
    if [[ "$*" == *'{{.Id}}'* ]]; then
      cat "$STUB_STATE/caddy_image_id"
    elif [[ "$3" == "running-image-id" ]]; then
      cat "$STUB_STATE/running_digest"
    elif [[ "$3" == *@* ]]; then
      echo "$3"
    else
      cat "$STUB_STATE/channel_digest"
    fi ;;
  "pull "*) ;;
  "ps --filter") echo astra-app-2 ;;
  "run "*)
    if [[ "$*" == *showmigrations* ]]; then
      [[ -f "$STUB_STATE/showmigrations_rc" ]] && exit "$(cat "$STUB_STATE/showmigrations_rc")"
      # Like Django: system checks run unless skipped, and this throwaway container lacks the
      # app units' mounts, so file-based checks warn on stderr.
      [[ "$*" == *--skip-checks* ]] || echo "System check identified some issues:" >&2
      cat "$STUB_STATE/migrations_applied"
    elif [[ "$*" == *migrate.sh* ]]; then
      exit "$(cat "$STUB_STATE/migrate_rc" 2>/dev/null || echo 0)"
    fi ;;
  "inspect "*) exit 1 ;;
  "exec -i")
    if [[ "$*" == *clear_login_block* ]]; then
      echo "Block cleared reason=admin" >&2
      echo "Login block cleared for alice."
      exit "$(cat "$STUB_STATE/command_rc" 2>/dev/null || echo 0)"
    fi ;;
esac
EOF
# Records what reaches the journal; journal_rc is its exit code (default 0).
cat > "$work/bin/systemd-cat" <<'EOF'
#!/usr/bin/env bash
{ echo "systemd-cat $*"; cat; } >> "$STUB_STATE/journal.log"
exit "$(cat "$STUB_STATE/journal_rc" 2>/dev/null || echo 0)"
EOF
for tool in systemctl curl; do
  printf '#!/usr/bin/env bash\necho "%s $*" >> "$STUB_STATE/%s.log"\n' "$tool" "$tool" > "$work/bin/$tool"
done
printf '#!/usr/bin/env bash\n' > "$work/bin/sleep"
chmod +x "$work"/bin/*

failed=0
fail() { echo "FAIL: $*"; failed=1; }
expect_eq() { [[ "$2" == "$3" ]] || fail "$1: got '$2', wanted '$3'"; }
file_value() { cat "$etc/$1" 2>/dev/null || echo "<missing>"; }

reset() {
  rm -rf "$etc" "$stub_state"
  mkdir -p "$etc" "$stub_state"
  printf 'APP_IMAGE=ghcr.io/example/astra:latest\nPUBLIC_BASE_URL=https://accounts.example.org\nSECRET_KEY=x\n' > "$etc/astra.env"
  echo "ghcr.io/example/astra@sha256:aaa" > "$stub_state/running_digest"
  echo "ghcr.io/example/astra@sha256:bbb" > "$stub_state/channel_digest"
  printf '[X]  core.0001_initial\n[X]  core.0002_more\n' > "$stub_state/migrations_applied"
}
env_before() { cat "$etc/astra.env"; }
restart_order() { grep -o 'astra-app@[0-9]' "$stub_state/systemctl.log" | tr '\n' ' '; }

echo "# deploy of a new image"
reset
before=$(env_before)
deploy_stderr=$("$files_dir/deploy-prod.sh" 2>&1 >/dev/null) || fail "deploy exited non-zero"
[[ "$deploy_stderr" == *"System check"* ]] && fail "deploy printed system check warnings from the migration snapshot"
expect_eq "astra.env untouched" "$(env_before)" "$before"
expect_eq "deployed digest" "$(file_value app-image.env)" "APP_IMAGE=ghcr.io/example/astra@sha256:bbb"
expect_eq "rollback marker" "$(file_value last_app_image)" "ghcr.io/example/astra@sha256:aaa"
expect_eq "migration snapshot" "$(file_value last_app_migrations)" "$(printf 'core.0001_initial\ncore.0002_more')"
expect_eq "restart order" "$(restart_order)" "astra-app@1 astra-app@1 astra-app@2 astra-app@2 "

echo "# deploy pulls Caddy and restarts it only when its image changed"
reset
echo "CADDY_IMAGE=docker.io/library/caddy:2.11.9@sha256:ccc" > "$etc/caddy.env"
echo "caddy-id-1" > "$stub_state/caddy_image_id"
echo "caddy-id-1" > "$stub_state/caddy_running_id"
"$files_dir/deploy-prod.sh" >/dev/null 2>&1 || fail "deploy with an unchanged Caddy exited non-zero"
grep -q '^podman pull docker.io/library/caddy:2.11.9@sha256:ccc$' "$stub_state/podman.log" || fail "deploy did not pull CADDY_IMAGE"
grep -q 'astra-caddy' "$stub_state/systemctl.log" && fail "Caddy restarted although its image did not change"
reset
echo "CADDY_IMAGE=docker.io/library/caddy:2.11.9@sha256:ddd" > "$etc/caddy.env"
echo "caddy-id-2" > "$stub_state/caddy_image_id"
echo "caddy-id-1" > "$stub_state/caddy_running_id"
"$files_dir/deploy-prod.sh" >/dev/null 2>&1 || fail "deploy with a new Caddy image exited non-zero"
grep -q 'systemctl restart astra-caddy.service' "$stub_state/systemctl.log" || fail "Caddy not restarted for a new image"
reset
"$files_dir/deploy-prod.sh" >/dev/null 2>&1 || fail "deploy without caddy.env exited non-zero"
grep -q 'caddy' "$stub_state/podman.log" && fail "Caddy handled although caddy.env is missing"

echo "# running deploy again keeps the rollback marker"
echo "ghcr.io/example/astra@sha256:bbb" > "$stub_state/running_digest"
"$files_dir/deploy-prod.sh" >/dev/null 2>&1 || fail "second deploy exited non-zero"
expect_eq "rollback marker after retry" "$(file_value last_app_image)" "ghcr.io/example/astra@sha256:aaa"

echo "# rollback, then deploy latest picks up the channel again"
printf '[X]  core.0001_initial\n[X]  core.0002_more\n[X]  core.0003_new\n' > "$stub_state/migrations_applied"
"$files_dir/rollback-prod.sh" >/dev/null 2>&1 && fail "rollback over a new migration succeeded without --force"
expect_eq "image unchanged after refused rollback" "$(file_value app-image.env)" "APP_IMAGE=ghcr.io/example/astra@sha256:bbb"
"$files_dir/rollback-prod.sh" --force >/dev/null 2>&1 || fail "forced rollback exited non-zero"
expect_eq "rolled back image" "$(file_value app-image.env)" "APP_IMAGE=ghcr.io/example/astra@sha256:aaa"
expect_eq "astra.env still on the channel" "$(grep '^APP_IMAGE=' "$etc/astra.env")" "APP_IMAGE=ghcr.io/example/astra:latest"
echo "ghcr.io/example/astra@sha256:ccc" > "$stub_state/channel_digest"
echo "ghcr.io/example/astra@sha256:aaa" > "$stub_state/running_digest"
: > "$stub_state/podman.log"
"$files_dir/deploy-prod.sh" >/dev/null 2>&1 || fail "deploy after rollback exited non-zero"
grep -q '^podman pull ghcr.io/example/astra:latest$' "$stub_state/podman.log" || fail "deploy did not pull the channel tag"
expect_eq "deployed digest after rollback" "$(file_value app-image.env)" "APP_IMAGE=ghcr.io/example/astra@sha256:ccc"

echo "# rollback without new migrations needs no --force"
reset
echo "ghcr.io/example/astra@sha256:zzz" > "$etc/last_app_image"
printf 'core.0001_initial\ncore.0002_more\n' > "$etc/last_app_migrations"
"$files_dir/rollback-prod.sh" >/dev/null 2>&1 || fail "rollback with an unchanged schema exited non-zero"
expect_eq "rolled back image" "$(file_value app-image.env)" "APP_IMAGE=ghcr.io/example/astra@sha256:zzz"

echo "# rollback without a migration snapshot needs --force"
reset
echo "ghcr.io/example/astra@sha256:zzz" > "$etc/last_app_image"
"$files_dir/rollback-prod.sh" >/dev/null 2>&1 && fail "rollback without a snapshot succeeded without --force"

echo "# rollback when the schema check cannot run"
reset
echo "ghcr.io/example/astra@sha256:zzz" > "$etc/last_app_image"
printf 'core.0001_initial\ncore.0002_more\n' > "$etc/last_app_migrations"
echo 1 > "$stub_state/showmigrations_rc"
"$files_dir/rollback-prod.sh" >/dev/null 2>&1 && fail "rollback succeeded although showmigrations failed"
expect_eq "image unchanged after a failed schema check" "$(file_value app-image.env)" "<missing>"
: > "$stub_state/podman.log"
"$files_dir/rollback-prod.sh" --force >/dev/null 2>&1 || fail "forced rollback exited non-zero with the database down"
expect_eq "forced rollback image" "$(file_value app-image.env)" "APP_IMAGE=ghcr.io/example/astra@sha256:zzz"
grep -q showmigrations "$stub_state/podman.log" && fail "--force still ran showmigrations"

echo "# manage wrapper keeps stdin open so maintenance_shell works"
reset
bash "$files_dir/astra-manage.sh" maintenance_shell >/dev/null 2>&1 || fail "astra-manage.sh exited non-zero"
grep -q '^podman exec -i astra-app-2 python astra_app/manage.py maintenance_shell$' "$stub_state/podman.log" \
  || fail "astra-manage.sh did not exec -i in the running container"
[[ -e "$stub_state/journal.log" ]] && fail "a shell session was copied to the journal"

echo "# clearing a login block by hand reaches the terminal and the journal"
reset
expected=$'Block cleared reason=admin\nLogin block cleared for alice.'
expect_eq "terminal" "$(bash "$files_dir/astra-manage.sh" clear_login_block alice 2>&1)" "$expected"
expect_eq "journal" "$(cat "$stub_state/journal.log" 2>/dev/null)" "systemd-cat -t astra-clear_login_block"$'\n'"$expected"
echo 1 > "$stub_state/journal_rc"
bash "$files_dir/astra-manage.sh" clear_login_block alice >/dev/null 2>&1 || fail "a failing journal failed the command"
echo 3 > "$stub_state/command_rc"
bash "$files_dir/astra-manage.sh" clear_login_block alice >/dev/null 2>&1
expect_eq "exit code of a failed command" "$?" "3"

echo "# deploy by digest"
reset
hex=$(printf 'e%.0s' {1..64})
"$files_dir/deploy-prod-sha.sh" "$hex" >/dev/null 2>&1 || fail "deploy-prod-sha exited non-zero"
expect_eq "digest deploy" "$(file_value app-image.env)" "APP_IMAGE=ghcr.io/example/astra@sha256:$hex"
expect_eq "astra.env still on the channel" "$(grep '^APP_IMAGE=' "$etc/astra.env")" "APP_IMAGE=ghcr.io/example/astra:latest"

echo "# failed migration restarts nothing and keeps the deployed image"
reset
echo 1 > "$stub_state/migrate_rc"
"$files_dir/deploy-prod.sh" >/dev/null 2>&1 && fail "deploy succeeded although migrate failed"
[[ ! -f "$stub_state/systemctl.log" ]] || fail "containers restarted after a failed migration"
expect_eq "no image recorded" "$(file_value app-image.env)" "<missing>"

exit "$failed"
