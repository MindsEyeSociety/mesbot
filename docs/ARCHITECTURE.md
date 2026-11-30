# MESBot — Architecture & Operations

Maintainer-facing reference for how MESBot is built, deployed, and how membership/event data
flows through it. (User/admin command docs live in the [README](../README.md).)

## Components

MESBot is two Python processes that share a database:

| Process | File | Role |
|---|---|---|
| `discord_app` | `main.py` | The Discord bot (discord.py). Handles `!` commands, member joins, and two background loops. |
| `flask_app` | `server.py` | A small Flask app serving the OAuth callback (`/oauth/callback`, `/oauth/authorize`) on port 5000. |

### Background loops in `main.py`
- **`check_user_states`** — `@tasks.loop(seconds=60)`. Assigns roles to members who have just verified,
  and runs the periodic event-role scan. Also expires stale OAuth states.
- **`daily_task`** — `@tasks.loop(hours=1)`, gated to run its maintenance once per calendar day. Processes
  the global ban/unban lists, sends membership-expiration reminders, removes the role from unverified
  members after a grace period, and self-heals the member role (grants it to any verified, valid member
  who is missing it). Guilds marked inactive (`server_roles.active = FALSE`) are reactivated if back in the cache, else skipped.
- **`loop_watchdog`** — `@tasks.loop(seconds=60)`. Resilience backstop. Each of the two loops above wraps
  its body in `asyncio.wait_for` (cancels a cancellable async hang and retries next tick) and stamps a
  `time.monotonic()` heartbeat after every pass. The watchdog `os._exit(1)`s (→ supervisor restart) if a
  heartbeat goes stale past its limit (`CHECK_USER_STATES_STALL_LIMIT` / `DAILY_TASK_STALL_LIMIT`) —
  catching the cases `wait_for` can't (a non-cancellable block or a stopped loop) so role assignment can
  never silently freeze for hours.
  Before exiting it writes a **stall dump** to `/var/log/discord_app.log` (CRITICAL, every entry prefixed
  `STALL-DUMP`), in this order:
  1. A header naming each stalled loop with its heartbeat age and limit.
  2. The stalled loop's asyncio task (`STALL-DUMP task <name> [STALLED LOOP: <loop>]`,
     `check_user_states` before `daily_task`).
  3. Every other task (`STALL-DUMP task <name>`), each as its full await chain down to the innermost
     suspension point, ending with the type of the future it waits on.
  4. Every thread's stack (`STALL-DUMP thread <name> (ident <id>)`).

  Use `grep 'STALLED LOOP'` to find the frozen loop. The dump records code locations only (file, line,
  function, source line), never locals, arguments or reprs. It is synchronous (`dump_stall_diagnostics`
  in `main.py`), and any failure inside it is logged in one line and never stops the `os._exit(1)`.
  A failure while dumping one task or thread is logged as a `STALL-DUMP error ...` entry, and the dump
  carries on with the next one. The await chain is walked by hand (`cr_await` / `gi_yieldfrom` /
  `ag_await`, capped at `STALL_DUMP_MAX_DEPTH`), not with `asyncio.capture_call_graph`, which only
  exists from Python 3.14. This keeps the dump working on the 3.11+ interpreter the host runs.

## Deployment

- Runs on the SSH host **`discord`** (user `mesbot`). The repo is checked out at **`/home/mesbot`**
  (which is also `$HOME`, so untracked dotfiles in `git status` are normal).
- Managed by **supervisor**: `discord_app` and `flask_app` (`supervisor/*.conf`, logs in
  `/var/log/{discord_app,flask_app}.log`), both with `autorestart=true`.
- **`deploy.sh`** is the manual deploy, run as `mesbot`: `git pull --ff-only origin main`, a hash-locked install
  into `/home/mesbot/.venv`, then `sudo supervisorctl restart discord_app` and `flask_app`. Normal
  deploys are done by the daily job below; see "Manual `deploy.sh`" for its details.
  - The `mesbot` user is a sudoer but **not passwordless** by default, so `deploy.sh` prompts for the
    sudo password at the restart step. To make it non-interactive, add a sudoers drop-in
    **`/etc/sudoers.d/mesbot-deploy`** (filename must have no `.`/extension or it is ignored), edited via
    `sudo visudo -f /etc/sudoers.d/mesbot-deploy`:

    ```sudoers
    mesbot ALL=(root) NOPASSWD: /usr/bin/supervisorctl restart discord_app, /usr/bin/supervisorctl restart flask_app, /usr/bin/supervisorctl status
    ```

    Scoped to exactly the commands `deploy.sh` runs; update it if those commands change. Verify with
    `sudo -n supervisorctl status`.
  - Config (`.env`, `TOKEN`, `DB_*`) lives at `/home/mesbot/.env`.

### Automatic daily deploy (F-004)

A daily job deploys the newest `main` commit without the owner. The server **pulls**: nothing
outside connects to it, and no server credential is stored on GitHub. The job does **not** check
CI or review itself; the gate is `main`'s branch protection, which comes with raising mesbot to
**beta**. Before the cron file is installed (owner decision D-0047), `main` must:

- require the factory-ci checks to pass;
- require PR review;
- block direct pushes;
- have admin bypass turned off, or logged.

The owner checks those settings on GitHub first. Until all of this is true the cron file must not
be installed, or an unreviewed commit, or one that failed CI, could go live.

- **Job:** `scripts/mesbot_deploy.py`, run as `mesbot` (never root) by the cron file
  `scripts/mesbot-deploy.cron` at **17:45 UTC** (`45 17 * * *`), 15 minutes before root's 18:00 UTC
  restart, which stays in root's crontab, unchanged. The cron line assumes the host clock is UTC.
  Output is appended to `/var/lib/mesbot-deploy/deploy.log`, one line per run.
- **What a run does:** takes the deploy lock (skips if held); skips if the marker says the rollback
  failed or the marker is invalid; fetches `main` anonymously over HTTPS (on failure: changes
  nothing, no marker, no alert, tries again tomorrow); skips if there is no new commit or `main`
  still points at the commit the marker says failed; fails the **precheck** (marker, no change) if
  `HEAD` cannot be read, the checkout has tracked local changes, cannot be fast-forwarded or git
  refuses the fast-forward, or no marker could be written to the state directory (then no marker
  is written either, and the log line is `failed: precheck: state directory not writable`; the job
  checks this so that a later failure always leaves one). Otherwise it fast-forwards
  `/home/mesbot`, runs `/home/mesbot/.venv/bin/python -m pip install --require-hashes -r
  requirements.lock`, restarts `discord_app` then `flask_app` with `sudo -n supervisorctl`, and runs
  the health check. The only sudo commands are the three in the drop-in above.
- **Health check:** `sudo -n supervisorctl status` every 10 s for up to 120 s. It passes when both
  programs are RUNNING and still RUNNING on a check at least 30 s later.
- **Rollback:** if the install, a restart or the health check fails, the job resets the checkout to
  the previous commit, reinstalls that commit's `requirements.lock` with `--require-hashes`,
  restarts both programs and re-runs the health check. If any rollback step fails it stops there.
- **Log lines:** `deployed <sha>`, `skipped: another deploy is running`, `skipped: rollback-failed
  marker present`, `skipped: invalid marker`, `skipped: no new commit`, `skipped: failed commit not
  retried`, `failed: fetch`, `failed: precheck` (or `failed: precheck: state directory not
  writable`, with no marker), `failed: <step>; rolled back to <sha>`,
  `failed: <step>; rollback failed`. Outside the spec's cases it can also log `failed: the deploy job
  takes no arguments`, `failed: refusing to run as root`, `failed: no flock support on this
  platform`, `failed: cannot open the deploy lock` or, as a last resort, `failed: unexpected error`.
  Exit status is 0 for a deploy or a skip, 1 for a failure.
- **State directory `/var/lib/mesbot-deploy/`** (owner `mesbot`, mode 0750):
  - `deploy.lock`: exclusive `flock` lock shared by the job and `deploy.sh`, so only one deploy runs.
  - `deploy.log`: the cron output.
  - `marker`: written atomically by the job after a failed deploy, read by the root alert script.
    Exactly four `key=value` lines, nothing else:

    ```text
    commit=<full 40-character lowercase SHA tried>
    step=precheck|install|restart|healthcheck
    rollback=succeeded|failed|none
    timestamp=YYYY-MM-DDTHH:MM:SSZ
    ```

    It never holds tokens, `.env` values or members' data. A marker that is a symlink, not a
    regular file, or not exactly in this format is **invalid**.
- **Marker effects:** `rollback=succeeded` or `none`: that commit is not retried, but the next new
  commit on `main` deploys and a successful deploy deletes the marker. `rollback=failed`, or an
  invalid marker: the job deploys nothing, whatever `main` points at, until the owner deletes it.
- **Alerts:** the root alert script `scripts/mesbot-supervisor-alert.sh` (5-minute cron) also reads
  the marker and publishes to the same SNS topic: one `[mesbot] <host> deploy failed` per failed
  commit; one critical `[mesbot] <host> deploy and rollback failed, manual action needed`; one
  `[mesbot] <host> deploy marker invalid` (with none of the file's content); and one
  `[mesbot] <host> deploy recovered` once an alerted marker is gone. A failed fetch sends no alert.
  It treats the marker as untrusted (it never sources or executes it and never follows a symlink),
  and keeps its deploy de-duplication in `/var/lib/mesbot-supervisor-alert/deploy-state`, apart from
  its supervisor `state` file. An invalid marker's de-duplication signature is its `lstat` data plus
  a hash of its content (never published), so a different invalid marker alerts again, but at most
  once every 6 hours after the previous invalid-marker alert, so swapping markers cannot flood the
  topic. `--dry-run` covers the deploy alerts; `MSA_DEPLOY_MARKER` overrides the marker path for
  tests.
- **Recovering:** read `deploy.log` and the marker, fix the cause (for a rollback failure, get both
  programs RUNNING on a known-good commit by hand), then delete the marker as `mesbot`:
  `rm /var/lib/mesbot-deploy/marker`. The next 17:45 run deploys `main` again.
- **Overrides for tests:** `MESBOT_DEPLOY_REPO_DIR`, `MESBOT_DEPLOY_REMOTE_URL`,
  `MESBOT_DEPLOY_VENV_PYTHON`, `MESBOT_DEPLOY_STATE_DIR`, `MESBOT_DEPLOY_SUPERVISORCTL`,
  `MESBOT_DEPLOY_POLL_SECS`, `MESBOT_DEPLOY_TIMEOUT_SECS`, `MESBOT_DEPLOY_STABLE_SECS` (see the
  script header). Defaults: `/home/mesbot`, the public HTTPS repo, `/home/mesbot/.venv/bin/python`,
  `/var/lib/mesbot-deploy`, `sudo -n supervisorctl`, 10 s / 120 s / 30 s.

**Manual `deploy.sh`** is run as `mesbot` (the venv belongs to `mesbot`). It takes the same deploy
lock and refuses to run if it is held. It also refuses if the checkout has tracked local changes,
so the reset below can never discard edits made on the server. It pulls `main` fast-forward only
(a diverged checkout fails before anything changes), and installs `requirements.lock` with
`--require-hashes` into `/home/mesbot/.venv`. If the install fails it resets the checkout to the
commit it started at, does not restart, and exits non-zero (packages already changed in the venv
are not restored). Otherwise it restarts both programs and prints the status. It ignores the marker
and has no health check, so after a manual fix the owner still deletes any marker by hand. It
honours `MESBOT_DEPLOY_REPO_DIR`, `MESBOT_DEPLOY_VENV_PYTHON`, `MESBOT_DEPLOY_STATE_DIR` and
`MESBOT_DEPLOY_SUPERVISORCTL` (default `sudo supervisorctl`) for tests, and refuses to run as root.

**One-time setup by the owner** (nothing in the repo changes system configuration on its own):

1. As `mesbot`, create the venv with Python 3.12 and install the lock file into it:
   `python3.12 -m venv /home/mesbot/.venv` then
   `/home/mesbot/.venv/bin/python -m pip install --require-hashes -r /home/mesbot/requirements.lock`.
2. Install the updated `supervisor/mesbot.conf` and `supervisor/flask.conf` (both now run
   `/home/mesbot/.venv/bin/python -u`) into supervisor's config directory, then
   `sudo supervisorctl reread && sudo supervisorctl update`.
3. Install the updated `scripts/mesbot-supervisor-alert.sh` to `/usr/local/sbin/` (root-owned).
4. Create the state directory: `sudo install -d -o mesbot -g mesbot -m 0750 /var/lib/mesbot-deploy`.
5. **Only after mesbot is beta and the owner has checked `main`'s branch protection on GitHub**
   (factory-ci checks required, PR review required, no direct pushes, admin bypass off or logged;
   D-0047): install
   `scripts/mesbot-deploy.cron` as `/etc/cron.d/mesbot-deploy`, root-owned, mode 0644, no execute bit.

## Data model

One MySQL server hosts **two databases**, queried together via cross-DB references
(`` `mes-portal`.Table ``).

> **Connections must be opened with `autocommit=True`** (`db_connect` in both `main.py` and
> `server.py`). mysql-connector defaults it to False and the server runs REPEATABLE READ, so a
> connection's first `SELECT` pins a read snapshot that lasts until the transaction ends. The bot's
> loops read far more often than they write, so an idle pass never commits — the snapshot then never
> refreshes, and rows committed by the *other* process (the Flask app writing `user_authorizations`)
> stay invisible to the bot indefinitely. The symptom is nasty and silent: a member completes OAuth,
> `oauth_callback` returns 200, and the bot's `check_user_states` loop keeps ticking, sees no new
> authorization, and never assigns the role. Do not remove the setting, and open every new connection
> through `db_connect`.

### Bot database (owned by MESBot)
- **`user_authorizations`** — the permanent map: `discord_user_id` (unique) ↔ `access_token`.
  Note: **`access_token` stores the MES `membershipNumber`**, not an OAuth token.
- **`user_states`** — transient per-OAuth row `(state, user_id, guild_id, timestamp)`; also the work
  queue telling the bot "this user just verified — assign the role and welcome them in this guild."
- `server_roles` (member role per guild; `active` BOOLEAN, FALSE once the bot has left the guild — config is kept, the daily run skips inactive guilds, and rejoining or `!setrole` reactivates; column added on startup by `_migrate_server_roles_active`), `server_event_roles` (`guild_id, event_id, role_id`),
  `server_verification`, `server_logging`, `banned_users`, `unbanned_users`, `unauthorized_users`
  (`user_id, guild_id, notified_at` — per-guild grace flag for members holding the role without a
  valid membership), `daily_tasks` (`task_name, last_run_date` — once-per-day gate per section),
  `auth_messages`.
- **`expired_members`** — audit log of lapsed memberships: `discord_user_id` (PK),
  `membership_number`, `membership_expiration`, `recorded_at`. One row per user, refreshed each time
  their membership is found expired (written by the daily task before it drops the authorization).
  Auto-created on startup via `_ensure_schema` (the project has no migration system).

### Portal database `mes-portal` (read-mostly; owned by the Symfony membership portal)
- `User` — `membershipNumber`, `emailAddress`, `firstName`, `lastName`, `nickname` (the member's
  preferred name, shown in public welcome messages per the handbook), `membershipExpiration`,
  `membershipType`, `id`.
  - `membershipType` is the portal's own enum and is **wider than the set that may verify**. Values
    in use: `Full`, `Trial`, `Monthly` (all three grant access — see `VALID_MEMBERSHIP_TYPES` in
    `server.py`), plus `None` (registered but never bought a membership), `DNR`, `Expelled`,
    `Resigned`, and legacy junk (`0`, NULL). If the portal adds a paid tier, it must be added to
    `VALID_MEMBERSHIP_TYPES` or those members are locked out of Discord. Type is only half the gate;
    `membershipExpiration` is checked separately.
- `EventAttendee` — `event_id` (→ `PortalEvent.id`), `user_id` (→ `User.id`; the portal-resolved
  attendee), `membershipNumberSubmitted` (raw buyer input), `zeffy_donation_id`, `registeredAt`.
- `PortalEvent` — `id`, `name`, `startDate`, `zeffyTicketingId`.
- `ZeffyDonation` — raw Zeffy import: `email`, `first_name`, `last_name`, `status`
  (`new`/`error`/`user-choice`/`completed`/`NA`), `ticketing_id`, `amount`, `tickets_quantity`.

## Verification & role assignment

**Member role** (set per server with `!role`):
1. On join, `on_member_join` assigns it immediately if the user already has a token in
   `user_authorizations`; otherwise it DMs an OAuth link and writes a `user_states` row.
2. After the user completes OAuth (`server.py:oauth_callback` writes `user_authorizations`), the
   `check_user_states` loop matches `user_authorizations → user_states → server_roles`, assigns the role,
   posts the welcome, and deletes the `user_states` row.

> **Important:** `oauth_callback` must **not** delete the `user_states` row — that's the loop's job. A
> previous change deleted it in the same transaction that created the authorization, so the loop's join
> never matched and already-present members never received the role on first verification. See the
> "Member-role regression" history below.

**Event role** (set per server with `!setevent <event_id> <role>`): granted to verified members who
registered for the event, matching `EventAttendee.user_id` (preferred) or `membershipNumberSubmitted`,
with a current membership. Applied on join (`assign_event_role`) and in the 60s event scan.

> **Important — member resolution in the scan:** the scan reads members from the gateway cache
> (`get_member`, zero HTTP). On a cache miss it falls back to a single `fetch_member` (REST),
> throttled by a per-`(guild, user)` negative cache (`_fetch_attendee` / `EVENT_ABSENT_TTL`) so
> not-in-guild attendees aren't re-fetched every pass — that repeated REST was a 429 storm.
> **Never use `guild.query_members` here:** it shares discord.py's chunk-request machinery and
> deadlocks against the gateway's automatic guild re-chunking (startup + every reconnect), which
> froze the whole loop for hours. Reproduced: concurrent `query_members` + `chunk()` on one guild
> reliably hangs.

## Zeffy → event-role pipeline

Ticket data is **pushed**, not pulled:

1. **Zeffy → Zapier → `POST /membership/zeffy-zapier`** on the portal (authed by `ZEFFY_OUR_API_KEY`)
   inserts a `ZeffyDonation` row (`status='new'`).
2. The Symfony command **`membership:zeffy-payments-check`** runs **every minute**
   (`/etc/cron.minutly/...`), matches the donor email to `User.emailAddress`, processes the membership,
   creates the `EventAttendee` row, and sets the donation status to `completed` / `error` / `user-choice`.
3. MESBot then grants the Discord event role as above.

A `status='error'` donation never produced an `EventAttendee` row, so that member won't get the event
role automatically. (Known cause: a Zeffy form edit that asked for "membership number **or** email" broke
the matcher.) Such registrants are recovered with the backfill tool below.

## Maintenance tooling

**`scripts/backfill_event_roles.py`** — one-off, idempotent, dry-run-by-default. Grants the configured
event role to verified members who registered, keying off the permanent `user_authorizations` map (no new
links created) and keeping the membership-validity filter. Run from `/home/mesbot`.

```sh
python3 scripts/backfill_event_roles.py                         # dry run (prints the plan)
python3 scripts/backfill_event_roles.py --apply                 # grant + notify
python3 scripts/backfill_event_roles.py --apply \
        --include-error-registrants                             # also recover error-status registrants
```

`--include-error-registrants` additionally matches raw `ZeffyDonation` rows by email (including
`error` status). Review the dry-run audit before applying — `error` rows can include failed/voided
payments. The live bot does **not** include this recovery path, so error-status members won't auto-grant
later unless their portal registration is corrected.
