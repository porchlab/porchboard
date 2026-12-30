# Private household pilot

Use a dedicated Linux host with systemd, a private network or household VPN,
encrypted persistent storage, Python 3.12 at `/usr/bin/python3.12`, uv, curl
and nginx. Only the private hostname on the household network should accept
HTTPS. Keep TCP 8090 on loopback. Block public access and forwarding at the
firewall. Use separate DNS, certificate and storage from the public site.

**The only public file is `demo/index.html`.** The root Compose file serves
that file. Never publish this checkout, private services, configuration,
databases, exports, backups or certificates to Pages or a public image.
Use invented fixtures for testing. Keep diagnostics to service state, status
codes and backup ages. Keep request bodies, headers, query strings, event
data, credential prompts, dumps, screenshots and proxy traces out of logs
and support tickets. Disable shell tracing and terminal recording.

## Install a release

Run the following as the host operator on a clean, reviewed checkout.
Replace all uppercase placeholders locally. Use a dedicated unprivileged
`porchboard` system account and group with no login or other applications.
Provision private volumes first. The data, archive and key directories must
be separate, owned by that account and mode 0700, with no other users' files.
Keep the key on separate protected storage and escrow a copy offline.

```sh
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin porchboard
install -d -m 0700 -o porchboard -g porchboard \
  /var/lib/porchboard /var/backups/porchboard /etc/porchboard
```

Use a fresh release directory each time. Stage the exact approved commit
and its locked runtime dependencies. Run on a trusted deployment shell with
failures fatal, including pipeline failures. Keep releases root-owned and
readable by the service. Record the commit privately for rollback.

```bash
set -euo pipefail
umask 022
revision=$(git rev-parse --verify 'APPROVED_COMMIT^{commit}')
release=/opt/porchboard/releases/$revision
install -d -m 0755 /opt/porchboard/releases
mkdir -m 0755 "$release"
git archive "$revision" pilot pyproject.toml uv.lock .python-version ops | tar -x -C "$release"
(cd "$release" && uv sync --locked --no-dev --python /usr/bin/python3.12)
ln -s "$release" /opt/porchboard/current
```

For operator commands, use this function in a private Bash session. It runs
from the release directory with an explicit store. Use opaque labels for
invitations. Keep printed codes private and out of shell arguments.

```bash
pilot_store=/var/lib/porchboard
pilot_key=/etc/porchboard/backup.key
pilot_copies=/var/backups/porchboard
pilot_operator() (
  cd /opt/porchboard/current
  runuser -u porchboard -- env PORCH_DATA="$pilot_store" .venv/bin/python -B -m "$@"
)
pilot_operator pilot invite FIRST_LABEL manager
pilot_operator pilot.recovery keygen "$pilot_key"
```

Run `keygen` once. Deliver each invitation through a private channel.
The service refuses to start without an initialized database. Use a certificate
trusted by all devices, with the private DNS name in its subject alternative
names. Install it at the paths in `porchboard.nginx.example`, with a
restricted private key. Copy that template into nginx's private `http`
configuration, replacing `PRIVATE_BIND_IP` with the private interface address
and `PILOT_DNS_NAME` with the lowercase DNS name. Use a dedicated listener
and disable inherited request logging, tracing, caching and body capture.
There should be no public listener or plain HTTP fallback.

```sh
install -m 0644 /opt/porchboard/current/ops/porchboard*.service /etc/systemd/system/
install -m 0644 /opt/porchboard/current/ops/porchboard-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now porchboard.service
nginx -t
systemctl reload nginx
systemctl start porchboard-backup.service
systemctl enable --now porchboard-backup.timer
```

Check `systemctl is-active porchboard.service` and the TLS endpoint from
a household client. Expect 204 for health and 401 for a signed-out request.
Never disable certificate validation. Health only tests the local service
and readable database. Check sync status in the signed-in calendar separately.

```sh
curl --silent --show-error --output /dev/null --write-out '%{http_code}\n' https://PILOT_DNS_NAME/healthz
curl --silent --show-error --output /dev/null --write-out '%{http_code}\n' https://PILOT_DNS_NAME/api/settings
```

Sign in separately on two devices. Confirm the two roles, set the time zone,
connect the approved account and review each selected calendar, member and
edit grant using the [household guide](../README.md#household-access).
Restart the service and confirm the same settings and selections. Repeat a
backup after configuration changes. Keep health monitoring and alerts private.

## Backup and keys

The timer runs at 03:15 host time and catches up after downtime. Check
`systemctl list-timers porchboard-backup.timer`, the last service exit
status and the age of the latest successful file daily. Alert on failure or
age over 26 hours. Verify encrypted snapshots on independent private storage
and rehearse a restore before upgrades. Keep the last known good copy separate during recovery.

The backup service uses a consistent SQLite read and encrypts an allowlist
of settings, invitation labels and roles, members, provider identity
fingerprints and shared calendar mappings using
[Fernet](https://cryptography.io/en/latest/fernet/). A dedicated archive
directory retains the newest 14 successful snapshots, including manual
runs. While writes are locked, the same job keeps a separate set of up
to 14 `porchboard-recovery-*.pbb` snapshots so read-only configuration
changes are protected without displacing pre-restore copies. Restoring
either kind always locks writes again. Keep an independent copy of the pre-upgrade archive and matching
key until rollback is no longer needed. Use a fresh archive directory
when rotating the backup key. A lost key makes its snapshots unusable.
If the live store survives, generate a new key and start new backups.

Sessions, codes, app passwords, provider keys, event payloads, cached
events and pending operations are excluded. iCloud remains authoritative.
Lost passwords require reconnection. Revoke obsolete app passwords at
Apple and rotate access codes after suspected disclosure. To remove a
label use `pilot_operator pilot revoke LABEL`. There is no recovery of
an unsaved browser draft or of an event already deleted from iCloud.

## Clean restore

1. Close household access at the proxy, stop the timer, let any backup
   finish and stop the app. Keep the old store isolated for investigation.
   Use a known good archive and key. Verify the chosen release supports
   this recovery procedure. Never merge files into an existing store.
2. Restore into a fresh, empty 0700 directory. For the example below the
   original store was moved offline or a new empty volume was mounted at
   `/var/lib/porchboard`. Check that `pilot_store` names this destination.
   Use the private operator function above. The secret key and archive
   must be absolute paths to owner-only files.

   ```sh
   pilot_operator pilot.recovery restore --key "$pilot_key" "$pilot_copies/ARCHIVE.pbb"
   pilot_operator pilot.recovery reissue APPROVED_MANAGER_LABEL manager
   systemctl start porchboard.service
   ```

   An empty access list is a valid snapshot after all invitations have
   been revoked. If there is no approved manager label to reissue, use
   `pilot_operator pilot invite NEW_LABEL manager` with a new, explicitly
   approved label instead of the reissue command.

3. Keep access limited to the recovery manager. Old sessions and codes
   fail. Each restored label is inactive until explicitly reissued with
   its original role. Revoke obsolete labels, including invitations revoked
   since the backup. Recheck sharing approval before connecting. Sign in,
   verify the recovery banner, time zone, members and saved mappings.
   Reconnect the same account with a fresh app-specific password. Review
   each source against Apple Calendar. Stop sharing any obsolete selections.
   Never assume that a matching title identifies the same calendar.
4. Verify the read-only schedule, including provider changes since backup,
   and check any previously unconfirmed operations directly in Apple Calendar.
   Never resend a previous request. Close the UI, stop the service and run
   the following only when the manager approves enabling the selected edits.

   ```sh
   systemctl stop porchboard.service
   pilot_operator pilot.recovery enable-writes
   ```

   The command verifies live discovery, account identity, every selection
   and required grant. It reads the next 14 household dates and replaces
   the local cache in the same transaction that releases the lock. It uses
   only discovery and calendar reads. Other ranges load on demand. Missing
   credentials, no selections, a permission mismatch or an incomplete
   report leave edits locked. Restart privately to fix the connection or
   selection, then repeat the review. A household that wants to stay
   read-only can skip enabling writes and keep the lock in place. Confirm
   all intended calendars and permissions before admitting any members.
   For extended recovery, restart the backup timer as soon as the restored
   store is ready.
5. Restart, repeat both health checks and verify the shared schedule and
   read-only controls. Issue fresh codes only for approved labels, for
   example `pilot_operator pilot.recovery reissue SECOND_LABEL member`.
   Test both roles, then reopen private access, run a new backup and
   restart the timer. Keep the pre-incident copy separately.

## Upgrade and rollback

Close access, stop `porchboard-backup.timer`, wait for any running backup
and stop `porchboard.service`. Make a final encrypted backup with the
current release and keep it independently with its matching key. Stage the
new commit as above, omitting the initial `ln -s`. Record the current
symlink target. Switch before installing the matching units and validating
the private proxy configuration.

```sh
ln -s "$release" /opt/porchboard/next
mv -Tf /opt/porchboard/next /opt/porchboard/current
```

Start the service to apply migrations. Check health, authorization, calendar
selections and a fresh backup before opening access and restarting the timer.
On failure keep the proxy closed and stop the service. Switch back to the
previous verified release and units using the same symlink procedure.
If storage changed, use the previous release's pre-upgrade archive and the
clean restore procedure. Never point an older binary at a newer schema or
reduce the schema counter. For the first deployment, rollback means leaving
the pilot offline and using Apple Calendar. The demo is independent.
