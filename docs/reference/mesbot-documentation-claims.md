<<<<<<< HEAD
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
=======
# MESBot documentation page: claims checked against the code

- **Feature:** F-005 (FR-25, FR-26, AC-23, AC-24)
- **Page checked:** the saved copy in [mesbot-documentation.md](mesbot-documentation.md)
  (copied from <https://www.modernenigmasociety.org/mesbot-documentation/> on 2026-11-27;
  the page was last modified 2026-05-05).
- **Code checked:** branch `feature/F-005/dev`, which includes this feature's changes.
  Line numbers are for that branch. The function name is the reference that lasts.

Each claim on the page is listed in page order. **Matches** means the code does what the
page says. **Mismatch** means it doesn't. Every mismatch carries a proposed route:

- **Page item:** the page is wrong or incomplete. The owner updates the page (and the
  master copy in this repo), because the factory can't edit the website.
- **Product decision:** the code may be wrong. Changing what users see is the owner's call.

Statements that are not about the bot's behaviour (contact details, the feature-request
form, plans) are listed as **not a code claim**.

## Claim list

| # | Page section | Claim | Result | Checked against | Route for a mismatch |
|---|---|---|---|---|---|
| C-01 | Setup step 2 | The MESBot role must sit above the member role so it can assign that role. | Matches | `main.py` `MyClient._daily_task_once` (l. 1053): a `Forbidden` on role removal is reported as "lacks the Manage Roles permission or its role is below" the role. | |
| C-02 | Setup step 4 | `!role <role name>` sets the role the bot assigns. | Matches | `main.py` `MyClient.on_message`, `!role` branch (l. 1425): matches by id, then by name, and upserts `server_roles`. | |
| C-03 | Setup step 5 | `!setver <channel name>` sets the verification channel. | Mismatch | `main.py` `MyClient.on_message`, `!setver` branch (l. 1525–1542): needs a channel **mention** (`#channel`); a plain name gets "Please mention a channel". README already says `!setver #channel`. | Page item: show `!setver #channel`. |
| C-04 | Setup step 5 | The verification channel is "where you want people to interact with MESBot". | Mismatch | `main.py` `MyClient._check_user_states_once` and `on_member_join`: the verification channel receives the public welcome messages. Commands work in any channel the bot can read, or by DM. | Page item: describe it as the channel for welcome messages. |
| C-05 | Setup step 6 | `!setlog <channel name>` sets the logging channel. | Mismatch | `main.py` `MyClient.on_message`, `!setlog` branch (l. 1478–1506): takes a channel **mention**, or no argument to use the current channel. A plain name is rejected. | Page item: show `!setlog [#channel]` and the no-argument form. |
| C-06 | Members | The link is sent by DM when you join a server where the bot is installed. | Matches | `main.py` `MyClient.on_member_join` (l. 1646–1741): writes `user_states` and DMs the OAuth link. | |
| C-07 | Members | The link expires after 5 minutes. | Mismatch | `server.py` `oauth_callback` (l. 300) accepts a state for 15 minutes, `main.py` `_check_user_states_once` (l. 1195) expires it after 15 minutes, and the DM says 15 minutes (l. 1741). The expired-link error in `server.py` (l. 311) still says 5 minutes. | Page item (15 minutes). Also a Product decision on the 5-minute wording in the `server.py` error message. |
| C-08 | Members | The link contains a token and must not be shared. | Matches | `main.py` `on_member_join`: the link carries a random `state` (uuid4) tied to the member in `user_states`. | |
| C-09 | Members | You must allow DMs from MESBot to verify. | Matches | `main.py` `on_member_join`: a failed DM is reported to admins via `notify_dm_failure` and no link is delivered. | |
| C-10 | Members | A member on a server who is not verified gets a reminder to log in. | Matches | `main.py` `_daily_task_once` (`action == "insert"`): DMs "Please follow the steps…" and a new link via `on_member_join`. | |
| C-11 | Members | After 7 days your member role is removed if you don't authenticate. | Mismatch | `main.py` `MyClient._classify_unauthorized` (l. 694) has `grace_days=1`, and `_daily_task_once` (l. 990) calls it with that default, so the role goes at the first daily run at least one day after the member is flagged. README says 7 days too. | Product decision (known mismatch, FR-26): 1 day in the code, or 7 days as documented. |
| C-12 | User verification | Discord users are verified through the portal OAuth sign-on, so anyone who passes has a valid membership. | Matches | `server.py` `oauth_callback`: checks the membership type and expiry before writing `user_authorizations`. | |
| C-13 | Role assignment | The bot checks that the configured role exists and stores the setting. | Matches | `main.py` `on_message`, `!role` branch: `discord.utils.get` must find the role before the `server_roles` upsert. | |
| C-14 | Role assignment | A joining user gets a link; a user who already has a token gets the role automatically. | Matches | `main.py` `on_member_join`: a stored `user_authorizations` row means `add_roles`, otherwise a link is sent. | |
| C-15 | Role assignment | A Discord user without a current membership does not get the role. | Matches | `server.py` `oauth_callback` rejects expired and invalid memberships. `main.py` `_daily_task_once` drops the authorization of an expired member. Note: between the expiry date and the next daily run, a member with a stored token who rejoins still gets the role (`on_member_join` checks only that a token exists). | |
| C-16 | Role assignment | Users with the role but no token get a **daily** reminder to log in. | Mismatch | `main.py` `_daily_task_once`: the reminder is sent once, when the member is first flagged (`insert`). On later runs it is `wait` (no DM) or `remove`. | Page item: say one reminder, then removal after the grace period. Or a Product decision for daily reminders. |
| C-17 | Role assignment | Users with the role but no token lose the role after 7 days. | Mismatch | Same as C-11 (`grace_days=1`). | Product decision (same item as C-11). |
| C-18 | Membership expiration | The bot checks daily for expired memberships and removes the role from those users. | Matches (indirectly) | `main.py` `_daily_task_once`: the expiration section records the member in `expired_members` and deletes the authorization. The role itself goes through the unauthorized-role cleanup: the member is flagged on that run and loses the role on a later daily run, after the grace period of C-11. | |
| C-19 | Membership expiration | After renewing, the member can get a token again. | Matches | `server.py` `oauth_callback` accepts a member whose expiry is in the future. `!auth` sends a new link. | |
| C-20 | Renewal reminders | Members with a token are notified 4 weeks, 2 weeks and 1 week before expiry, and on the day. | Matches | `main.py` `_daily_task_once` (l. 862): `notify_days = [28, 14, 7, 0]`. | |
| C-21 | Authentication | `!auth` requests a new token at any time. | Matches | `main.py` `on_message`, `!auth` branch: calls `on_member_join` for the member. | |
| C-22 | Authentication | `!expire` clears your token. | Matches | `main.py` `on_message`, `!expire` branch (l. 1379–1384): deletes the `user_authorizations` row. | |
| C-23 | Authentication | Officers should clear the token before handing over an account. | Not a code claim | Advice. `!expire` supports it (C-22). | |
| C-24 | Global banlist | Users on the global banlist are banned automatically on servers where the bot has permission. | Matches | `main.py` `_daily_task_once` (l. 800): `fetch_ban`, then `guild.ban` on `NotFound`. A `Forbidden` is logged and skipped. | |
| C-25 | Member lookup | `!id <user id>` returns the membership number and first and last name of a member with a token. | Matches | `main.py` `on_message`, `!id` branch (l. 1391–1419). The reply prints the raw database rows, e.g. `('First', 'Last') ('US…',)`. | |
| C-26 | Member lookup | Only users with a token can use `!id`. | Matches | `main.py` `on_message`, `!id` branch: replies "Only verified members can use this command." without a `user_authorizations` row. | |
| C-27 | Commands | Commands can be sent by DM or in a channel the bot can see. | Matches | `main.py` `on_message`: member commands work in both. Admin commands refuse DMs, as the page says for `!role`. | |
| C-28 | Commands | `!help` lists the available commands. | Matches (fixed on this branch) | `main.py` `on_message`, `!help` branch (l. 1338), `HELP_TEXT_MEMBER` and `HELP_TEXT_ADMIN`. Before F-005, a non-admin member asking in a server got no reply. That now gets the member list. | The fix changes what users see, so it needs Product confirmation. |
| C-29 | Commands | `!auth [server name]` must include the server name when sent by DM. The bot answers with a link, and after sign-in a message confirms the role. | Matches | `main.py` `on_message`, `!auth` branch (l. 1344): in a DM it needs a server name or id. `_check_user_states_once` DMs "You've been assigned the role…". | |
| C-30 | Commands | `!expire` erases the token linked to your account. | Matches | As C-22. | |
| C-31 | Commands | `!id <user id>` returns the name and membership number of any user with a token. | Matches | As C-25. | |
| C-32 | Commands | `!role [role name or role id]` is admin-only and cannot be sent by DM. | Matches | `main.py` `on_message`, `!role` branch: refuses DMs and non-administrators. | |
| C-33 | Commands | `!role` removes the role after a 7-day grace period from members who don't authenticate, bots included. | Mismatch (grace period) | Bots included: matches (`users_with_role` in `_daily_task_once` doesn't exclude bots). Grace period: `grace_days=1`, as C-11. | Product decision (same item as C-11). |
| C-34 | Commands | `!role` with no argument shows the current role. | Matches | `main.py` `on_message`, `!role` branch: with no argument it replies "Current assigned member role is …". | |
| C-35 | Commands | `!setlog` is admin-only and sets where the bot logs errors and actions. | Matches | `main.py` `on_message`, `!setlog` branch and `MyClient.log_message`. Argument form: see C-05. | |
| C-36 | Commands | `!setver` is admin-only and sets where the bot posts welcome messages, and the bot must be able to post there. | Matches | `main.py` `on_message`, `!setver` branch and `_check_user_states_once`. Argument form: see C-03. | |
| C-37 | Commands | The command table lists `!help`, `!auth`, `!expire`, `!id`, `!role`, `!setlog` and `!setver`. | Mismatch (incomplete) | `main.py` `on_message` also handles `!setevent` (l. 1559) and `!clearevent` (l. 1618). README.md lists them. | Page item: add `!setevent <event_id> <role>` and `!clearevent` (admin-only), and the event-role feature. |
| C-38 | Permissions | The bot needs view channels, send messages and, optionally, the server ban list. | Mismatch (incomplete) | `main.py`: `add_roles` and `remove_roles` need **Manage Roles** (C-01), and the bot reads message content (`intents.message_content`). | Page item: list Manage Roles. |
| C-39 | Permissions | Users must allow DMs because sign-in URLs can't be posted publicly. | Matches | As C-09. | |
| C-40 | How it works | The bot has read-only access to the membership database and full access to its own database. | Matches | [docs/contracts/sql-inventory.json](../contracts/sql-inventory.json): every statement on `` `mes-portal` `` tables is a `SELECT`. | |
| C-41 | How it works | Authentication uses OAuth v2 from the membership portal. | Matches | `server.py` `oauth_authorize` and `oauth_callback`: authorization-code grant. | |
| C-42 | Getting help | No current known issues. | Not a code claim | The mismatches above are known issues once the owner has seen them. | |
| C-43 | Getting help, New features | Contact the NTA, the feature request form, planned character sheets. | Not a code claim | | |

## Mismatches to raise

| # | Claims | Route |
|---|---|---|
| M-01 | C-11, C-17, C-33 | **Product decision.** Grace period before an unauthorized member loses the role: 1 day in the code (`grace_days=1`) or 7 days in the page and README.md. This is the known mismatch named in FR-26 (AC-24). |
| M-02 | C-07 | **Page item:** the link lasts 15 minutes, not 5. **Product decision:** the `server.py` expired-link error message also says 5 minutes. |
| M-03 | C-03, C-05 | **Page item:** `!setver` and `!setlog` take a channel mention, and `!setlog` with no argument uses the current channel. |
| M-04 | C-04 | **Page item:** the verification channel is where welcome messages are posted. |
| M-05 | C-16 | **Page item:** one reminder, not a daily one. Or a **Product decision** to send daily reminders. |
| M-06 | C-37 | **Page item:** add `!setevent`, `!clearevent` and event-role assignment. |
| M-07 | C-38 | **Page item:** list the Manage Roles permission. |
| M-08 | C-28 | **Product decision (confirmation):** non-admin members now get the `!help` reply in servers. The member and admin replies now also list `!help`, the admin reply lists `!setver`, and it shows `!setlog [#channel]` (the form the code accepts) instead of `!setlog <channel name>`. |

README.md shares M-01 (its 7-day mentions), M-02 (5 minutes in "For MES Members") and M-05
(the daily reminder in "Role Assignment"). Those parts are left as they are until the
decisions are made. Its setup steps 5 and 6 had the M-03 and M-04 wording; F-005 corrected
them to match the code and README's own command table. Its "Permissions" section left out
Manage Roles (M-07); F-005 added it. README.md already listed `!setevent` and `!clearevent`
(M-06).
>>>>>>> 2b40e04aff45254eada6a8d35b48e0e781d11175
