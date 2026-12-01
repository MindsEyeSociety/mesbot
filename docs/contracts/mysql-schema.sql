-- MySQL contract schema for mesbot (F-005 FR-03).
--
-- Every table and column mesbot reads or writes: main.py, server.py and
-- scripts/backfill_event_roles.py. Load it into an empty MySQL 8 server with the bot
-- database selected, e.g.
--     mysql -h 127.0.0.1 -u root -p"$PW" mesbot_test < docs/contracts/mysql-schema.sql
-- Bot tables are created unqualified (in the selected database, i.e. DB_DATABASE);
-- portal tables go in the `mes-portal` database, which mesbot queries cross-database.
--
-- Bot tables: types follow how the code binds and compares them (Discord snowflakes are
-- unsigned 64-bit, so BIGINT UNSIGNED). Keys are the ones the code's
-- ON DUPLICATE KEY UPDATE statements rely on.
--
-- Portal tables: the mes-portal database belongs to the Symfony membership portal. Only the
-- columns mesbot uses are listed, and their types are inferred from mesbot's code. They must
-- be confirmed against a schema dump from the portal maintainers (F-005 section 7); when the
-- portal schema changes, this file is the reference to update.
--
-- Only synthetic data may be loaded into a database built from this file (F-005 SEC-07).

SET NAMES utf8mb4;

-- ---------------------------------------------------------------------------------------
-- Bot database (DB_DATABASE), owned by mesbot
-- ---------------------------------------------------------------------------------------

-- Pending OAuth sign-ins; also the queue check_user_states works from.
-- Column order matters: main.py reads `SELECT *` rows as (state, user_id, ...).
CREATE TABLE IF NOT EXISTS user_states (
    state       VARCHAR(64)     NOT NULL,
    user_id     BIGINT UNSIGNED NOT NULL,
    guild_id    BIGINT UNSIGNED NOT NULL,
    timestamp   DATETIME        NOT NULL,
    PRIMARY KEY (state),
    KEY idx_user_states_user (user_id),
    KEY idx_user_states_timestamp (timestamp)
) DEFAULT CHARSET = utf8mb4;

-- Permanent Discord user -> MES membership map. access_token holds the membershipNumber.
CREATE TABLE IF NOT EXISTS user_authorizations (
    discord_user_id BIGINT UNSIGNED NOT NULL,
    last_authorized TIMESTAMP       NULL DEFAULT NULL,
    access_token    VARCHAR(255)    NULL,
    PRIMARY KEY (discord_user_id),
    KEY idx_user_authorizations_token (access_token)
) DEFAULT CHARSET = utf8mb4;

-- Member role per guild. `active` is added on startup by _migrate_server_roles_active
-- when missing; it is included here so the contract describes the migrated table.
CREATE TABLE IF NOT EXISTS server_roles (
    guild_id BIGINT UNSIGNED NOT NULL,
    role_id  BIGINT UNSIGNED NOT NULL,
    active   BOOLEAN         NOT NULL DEFAULT TRUE,
    PRIMARY KEY (guild_id)
) DEFAULT CHARSET = utf8mb4;

CREATE TABLE IF NOT EXISTS server_logging (
    guild_id   BIGINT UNSIGNED NOT NULL,
    channel_id BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (guild_id)
) DEFAULT CHARSET = utf8mb4;

CREATE TABLE IF NOT EXISTS server_verification (
    guild_id   BIGINT UNSIGNED NOT NULL,
    channel_id BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (guild_id)
) DEFAULT CHARSET = utf8mb4;

-- One configured event per guild (!setevent upserts on guild_id).
CREATE TABLE IF NOT EXISTS server_event_roles (
    guild_id BIGINT UNSIGNED NOT NULL,
    event_id INT             NOT NULL,
    role_id  BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (guild_id)
) DEFAULT CHARSET = utf8mb4;

-- The DM carrying each OAuth link, so the link can be marked expired.
CREATE TABLE IF NOT EXISTS auth_messages (
    state      VARCHAR(64)     NOT NULL,
    message_id BIGINT UNSIGNED NOT NULL,
    timestamp  DATETIME        NOT NULL,
    PRIMARY KEY (state)
) DEFAULT CHARSET = utf8mb4;

-- Per-guild grace flag for members holding the role without an authorization.
CREATE TABLE IF NOT EXISTS unauthorized_users (
    user_id     BIGINT UNSIGNED NOT NULL,
    guild_id    BIGINT UNSIGNED NOT NULL,
    notified_at DATETIME        NOT NULL,
    PRIMARY KEY (user_id, guild_id)
) DEFAULT CHARSET = utf8mb4;

-- Audit log of lapsed memberships. Same definition as MyClient._ensure_schema creates.
CREATE TABLE IF NOT EXISTS expired_members (
    discord_user_id       BIGINT PRIMARY KEY,
    membership_number     VARCHAR(255),
    membership_expiration DATE,
    recorded_at           DATETIME NOT NULL
) DEFAULT CHARSET = utf8mb4;

-- Once-per-day gate per section of daily_task.
CREATE TABLE IF NOT EXISTS daily_tasks (
    task_name     VARCHAR(64) NOT NULL,
    last_run_date DATE        NOT NULL,
    PRIMARY KEY (task_name)
) DEFAULT CHARSET = utf8mb4;

-- Global ban and unban lists, maintained outside mesbot.
CREATE TABLE IF NOT EXISTS banned_users (
    user_id BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (user_id)
) DEFAULT CHARSET = utf8mb4;

CREATE TABLE IF NOT EXISTS unbanned_users (
    user_id BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (user_id)
) DEFAULT CHARSET = utf8mb4;

-- ---------------------------------------------------------------------------------------
-- Portal database `mes-portal`, owned by the membership portal (read-only to mesbot)
-- ---------------------------------------------------------------------------------------

CREATE DATABASE IF NOT EXISTS `mes-portal` DEFAULT CHARACTER SET utf8mb4;

-- membershipType also lives here but mesbot reads it from the user-info API, never by SQL.
CREATE TABLE IF NOT EXISTS `mes-portal`.User (
    id                   INT          NOT NULL AUTO_INCREMENT,
    membershipNumber     VARCHAR(255) NULL,
    emailAddress         VARCHAR(255) NULL,
    firstName            VARCHAR(255) NULL,
    lastName             VARCHAR(255) NULL,
    nickname             VARCHAR(255) NULL,
    membershipExpiration DATE         NULL,
    PRIMARY KEY (id),
    KEY idx_user_membership_number (membershipNumber)
) DEFAULT CHARSET = utf8mb4;

CREATE TABLE IF NOT EXISTS `mes-portal`.PortalEvent (
    id               INT          NOT NULL AUTO_INCREMENT,
    name             VARCHAR(255) NOT NULL,
    zeffyTicketingId VARCHAR(255) NULL,
    PRIMARY KEY (id)
) DEFAULT CHARSET = utf8mb4;

-- user_id is the portal-resolved attendee (-> User.id); membershipNumberSubmitted is the
-- raw number the buyer typed on the Zeffy form.
CREATE TABLE IF NOT EXISTS `mes-portal`.EventAttendee (
    id                        INT          NOT NULL AUTO_INCREMENT,
    event_id                  INT          NOT NULL,
    user_id                   INT          NULL,
    membershipNumberSubmitted VARCHAR(255) NULL,
    PRIMARY KEY (id),
    KEY idx_event_attendee_event (event_id)
) DEFAULT CHARSET = utf8mb4;

-- Raw Zeffy import; status is new / error / user-choice / completed / NA.
CREATE TABLE IF NOT EXISTS `mes-portal`.ZeffyDonation (
    id           INT          NOT NULL AUTO_INCREMENT,
    email        VARCHAR(255) NULL,
    status       VARCHAR(32)  NULL,
    ticketing_id VARCHAR(255) NULL,
    PRIMARY KEY (id)
) DEFAULT CHARSET = utf8mb4;
