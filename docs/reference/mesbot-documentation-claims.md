# MESBot documentation claim check (F-005, FR-25 / FR-26)

Every claim in [`mesbot-documentation.md`](mesbot-documentation.md), the saved copy of
<https://www.modernenigmasociety.org/mesbot-documentation/> (copied 2026-11-27), checked
against the code on the F-005 branch. Line references are to `main.py` and `server.py` on
that branch and will drift as the code changes.

Each claim is marked **matches** or **mismatch**. Every mismatch must be raised to the owner
(FR-26): either an owner item to update the page (the factory can't edit it) or a Product
decision when the code is the thing that is wrong. The "Owner item" column is for the
orchestrator to fill in with the linked item or decision id.

## Admin setup

| # | Claim on the page | Result | Checked against | Owner item |
|---|---|---|---|---|
| C-01 | The bot can be added to a server and assigns a role, so its role must sit above the member role. | matches | `on_member_join` / `check_user_states` call `member.add_roles` (main.py `on_member_join`); Discord refuses role changes above the bot's role, which the bot reports as "lacks the Manage Roles permission or its role is below" (main.py daily maintenance, `forbidden` branch). | |
| C-02 | `!role <role name>` sets the role the bot assigns. | matches | main.py `on_message` `!role` branch: matches by id, else by exact name, upserts `server_roles`. | |
| C-03 | `!setver <channel name>` sets the verification channel. | mismatch | main.py `!setver` branch requires a channel **mention** (`message.channel_mentions`); a plain channel name is rejected with "Please mention a channel". | |
| C-04 | `!setlog <channel name>` sets the logging channel. | mismatch | main.py `!setlog` branch requires a channel **mention**; a plain name is rejected. With no argument it uses the current channel, which the page doesn't say. | |

## Members: what you need to know

| # | Claim on the page | Result | Checked against | Owner item |
|---|---|---|---|---|
| C-05 | The bot DMs a link with a token when you join a server where it is installed. | matches | main.py `on_member_join`, "user has no token" branch: writes `user_states`, DMs the `/oauth/authorize?state=` link. | |
| C-06 | The link expires after 5 minutes. | mismatch | server.py `oauth_callback` accepts a state for **15 minutes** (`timedelta(minutes=15)`), and the DM itself says "expires after 15 minutes" (main.py `on_member_join`). server.py's expired-link error still says "5 minutes", so the code also disagrees with itself. | |
| C-07 | You must allow DMs from the bot to verify. | matches | The link is only ever sent by DM (main.py `on_member_join`); a DM failure is reported to the guild log via `notify_dm_failure`. | |
| C-08 | An unverified member who holds the role gets a reminder to log in. | matches | main.py daily maintenance, `_classify_unauthorized` → `"insert"`: DMs "Please follow the steps provided…" and re-sends the auth link. | |
| C-09 | After 7 days without authenticating, the member role is removed. | mismatch | main.py `_classify_unauthorized(existing_entry, now, grace_days=1)` and its call site in daily maintenance: the role is removed **1 day** after first flagging. Same mismatch as README.md (FR-26, AC-24). | |

## Features

| # | Claim on the page | Result | Checked against | Owner item |
|---|---|---|---|---|
| C-10 | Users are authenticated through the portal's OAuth sign-on, and only users who pass have a valid membership. | matches | server.py `oauth_callback`: token exchange, user-info fetch, `is_membership_type_valid` (Full, Trial, Monthly), `is_membership_expired`. | |
| C-11 | Admins configure one server role the bot controls; the bot checks the role exists and stores it. | matches | main.py `!role` branch: `discord.utils.get(message.guild.roles, …)`, then `INSERT … server_roles`. | |
| C-12 | On join, a user who already has a token gets the role automatically. | matches | main.py `on_member_join`, "user with authorized" branch: `member.add_roles(role)`. | |
| C-13 | A user without a current membership doesn't get the role. | matches | server.py `oauth_callback` refuses expired or invalid memberships; main.py daily `expiration_notifications` deletes the authorization of expired members, and daily self-heal only grants to `membershipExpiration >= CURDATE()`. | |
| C-14 | Users with the role but no token get a **daily** reminder to log in. | mismatch | main.py daily maintenance: the reminder is sent once, when the member is first flagged (`"insert"`); with `grace_days=1` the next daily pass removes the role (`"remove"`), so there is no series of daily reminders. | |
| C-15 | …and lose the role after 7 days. | mismatch | Same as C-09: `grace_days=1`. | |
| C-16 | The bot checks daily for expired memberships and removes the role. | matches | main.py daily `expiration_notifications`: records the member in `expired_members`, deletes their authorization and removes the configured role in every active guild they are in (`_remove_expired_member_roles`, added in F-005 for FR-10). | |
| C-17 | After renewing, the member can get a token again. | matches | `!auth` (main.py) re-runs `on_member_join`, which issues a new link when no authorization row exists. | |
| C-18 | Renewal reminders 4 weeks, 2 weeks and 1 week before expiry, and on the day. | matches | main.py daily `expiration_notifications`: `notify_days = [28,14,7,0]`. | |
| C-19 | `!auth` requests a new token at any time. | matches | main.py `!auth` branch. | |
| C-20 | `!expire` clears your token. | matches | main.py `!expire` branch: `DELETE FROM user_authorizations`. | |
| C-21 | Globally banned users are banned on every server where the bot has permission. | matches | main.py `_daily_task_once`: reads `banned_users`, `guild.ban(...)` where not already banned; `Forbidden` is logged to the guild. The page doesn't mention the matching unban list (`unbanned_users`, `guild.unban`). | |
| C-22 | `!id <user id>` returns the member's number and first and last name if they have a token. | matches | main.py `!id` branch: looks up `user_authorizations` then `` `mes-portal`.User `` firstName, lastName. | |
| C-23 | Only users with a token can use `!id`. | matches | main.py `!id` branch: replies "Only verified members can use this command." when the caller has no `user_authorizations` row. | |

## Commands table

| # | Claim on the page | Result | Checked against | Owner item |
|---|---|---|---|---|
| C-24 | Commands work in a DM or in a channel the bot can see. | matches | main.py `on_message` handles both; the admin commands refuse DMs (see C-30). | |
| C-25 | `!help` lists the available commands. | matches | main.py `!help` branch; admin and non-admin replies list every handled command (checked offline by tests/test_docs.py, FR-24). | |
| C-26 | `!auth [server name]`; in a DM the server name is required. | matches | main.py `!auth` branch: in a DM it needs a name (case-insensitive) or a numeric server id; otherwise replies with an example. The id form isn't on the page. | |
| C-27 | `!auth` sends a link; after signing in you get a message confirming the role. | matches | main.py `check_user_states` assigns the role and DMs/announces; `on_member_join` DMs "You've been assigned the role…" for a stored token. | |
| C-28 | `!expire` erases the token tied to your Discord account. | matches | main.py `!expire` branch. | |
| C-29 | `!id <user id>` returns name and membership number of any user with a token. | matches | main.py `!id` branch (see C-22). | |
| C-30 | `!role [role name or role id]` is admin-only and can't be sent by DM. | matches | main.py `!role` branch: `message.guild is None` → refuses; `guild_permissions.administrator` required. | |
| C-31 | `!role` removes the role from unauthenticated members after a 7-day grace period, bots included. | mismatch | Grace period is 1 day (C-09). Bots included: matches, the daily pass makes no bot exception. | |
| C-32 | `!role` with no argument shows the current role. | matches | main.py `!role` branch, `len(parts) < 2`: replies "Current assigned member role is …". | |
| C-33 | `!setlog <channel name>` is admin-only and sets the logging channel. | mismatch | Admin-only: matches. Argument: a channel mention, not a name; with none it uses the current channel (C-04). | |
| C-34 | `!setver <channel name>` is admin-only and sets where welcome messages are posted. | mismatch | Admin-only and purpose: match (`get_ver_channel` in `on_member_join`). Argument: a channel mention, not a name (C-03). | |
| C-35 | The command table is the full command list. | mismatch | main.py `on_message` also handles admin-only `!setevent <event_id> <role>` and `!clearevent` (event role assignment); the page doesn't list them or the event-role feature. README.md does. | |

## Permissions and how it works

| # | Claim on the page | Result | Checked against | Owner item |
|---|---|---|---|---|
| C-36 | The bot needs to view channels, send messages and (optionally) manage the ban list. | mismatch | Incomplete: the bot also needs **Manage Roles** (`add_roles`/`remove_roles` in main.py), and reads members (`guild.fetch_members`). Without Manage Roles it logs "lacks the Manage Roles permission". | |
| C-37 | Users must allow DMs, as sign-in URLs can't be posted publicly. | matches | Same as C-07. | |
| C-38 | Read-only access to the membership database. | matches | main.py and server.py only `SELECT` from `` `mes-portal` `` tables (`User`, `EventAttendee`, `PortalEvent`, `ZeffyDonation`); no write statement targets that schema. | |
| C-39 | Full access to its own database for server settings and tokens. | matches | main.py and server.py read and write `server_roles`, `server_logging`, `server_verification`, `user_authorizations`, and the other own tables (FR-03). | |
| C-40 | Authentication is OAuth v2 via the membership portal. | matches | server.py `oauth_authorize` (redirect with `response_type=code`) and `oauth_callback` (`grant_type=authorization_code`, Bearer user-info). | |

## Not checkable against code

The page's introduction, "Getting Help", "Known issues" and "New features" sections make no
claim about bot behaviour (contact routes, the feature-request form, planned work), so they
are not in the list.

## Mismatches to raise (FR-26)

| Claims | Mismatch | Who decides |
|---|---|---|
| C-09, C-15, C-31 | Grace period: page and README.md say 7 days; code uses `grace_days=1`. Known mismatch named in the spec (AC-24). | Product decision: change the code to 7 days, or update the page and README.md to 1 day. |
| C-14 | "Daily reminder" while unverified: code sends one reminder, then removes. | Follows the grace-period decision. |
| C-06 | Link lifetime: page says 5 minutes; code and DM say 15; server.py's error text says 5. | Owner item to update the page; Product decision on fixing server.py's expired-link text. |
| C-03, C-04, C-33, C-34 | `!setver`/`!setlog` take a channel mention, not a channel name. | Owner item to update the page. |
| C-35 | `!setevent` / `!clearevent` and event roles missing from the page. | Owner item to update the page. |
| C-36 | Manage Roles permission missing from the page. | Owner item to update the page. |
