-- FR-03: MySQL contract schema for mesbot (consumer side).
-- Part 1 is mesbot's own database (the connection's default database).
-- Part 2 is the mes-portal database, limited to the columns mesbot reads.
-- When the portal team changes their schema, this file is the reference to update.
-- Statements are separated by a semicolon at the end of a line. Do not put a semicolon inside a comment.

DROP TABLE IF EXISTS user_states;
CREATE TABLE user_states (
    state VARCHAR(64) NOT NULL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    guild_id BIGINT NOT NULL,
    timestamp DATETIME NOT NULL
);

DROP TABLE IF EXISTS user_authorizations;
CREATE TABLE user_authorizations (
    discord_user_id BIGINT NOT NULL PRIMARY KEY,
    last_authorized DATETIME NULL,
    access_token VARCHAR(255) NULL
);

DROP TABLE IF EXISTS server_roles;
CREATE TABLE server_roles (
    guild_id BIGINT NOT NULL PRIMARY KEY,
    role_id BIGINT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE
);

DROP TABLE IF EXISTS server_logging;
CREATE TABLE server_logging (
    guild_id BIGINT NOT NULL PRIMARY KEY,
    channel_id BIGINT NOT NULL
);

DROP TABLE IF EXISTS server_verification;
CREATE TABLE server_verification (
    guild_id BIGINT NOT NULL PRIMARY KEY,
    channel_id BIGINT NOT NULL
);

DROP TABLE IF EXISTS server_event_roles;
CREATE TABLE server_event_roles (
    guild_id BIGINT NOT NULL PRIMARY KEY,
    event_id BIGINT NOT NULL,
    role_id BIGINT NOT NULL
);

DROP TABLE IF EXISTS auth_messages;
CREATE TABLE auth_messages (
    state VARCHAR(64) NOT NULL PRIMARY KEY,
    message_id BIGINT NOT NULL,
    timestamp DATETIME NOT NULL
);

DROP TABLE IF EXISTS unauthorized_users;
CREATE TABLE unauthorized_users (
    user_id BIGINT NOT NULL,
    guild_id BIGINT NOT NULL,
    notified_at DATETIME NOT NULL,
    PRIMARY KEY (user_id, guild_id)
);

DROP TABLE IF EXISTS expired_members;
CREATE TABLE expired_members (
    discord_user_id BIGINT PRIMARY KEY,
    membership_number VARCHAR(255),
    membership_expiration DATE,
    recorded_at DATETIME NOT NULL
);

DROP TABLE IF EXISTS daily_tasks;
CREATE TABLE daily_tasks (
    task_name VARCHAR(255) NOT NULL PRIMARY KEY,
    last_run_date DATE NULL
);

DROP TABLE IF EXISTS banned_users;
CREATE TABLE banned_users (
    user_id BIGINT NOT NULL PRIMARY KEY
);

DROP TABLE IF EXISTS unbanned_users;
CREATE TABLE unbanned_users (
    user_id BIGINT NOT NULL PRIMARY KEY
);

CREATE DATABASE IF NOT EXISTS `mes-portal`;

DROP TABLE IF EXISTS `mes-portal`.EventAttendee;
DROP TABLE IF EXISTS `mes-portal`.ZeffyDonation;
DROP TABLE IF EXISTS `mes-portal`.PortalEvent;
DROP TABLE IF EXISTS `mes-portal`.User;

CREATE TABLE `mes-portal`.User (
    id INT NOT NULL PRIMARY KEY,
    firstName VARCHAR(255) NULL,
    lastName VARCHAR(255) NULL,
    nickname VARCHAR(255) NULL,
    emailAddress VARCHAR(255) NULL,
    membershipNumber VARCHAR(255) NULL,
    membershipExpiration DATE NULL
);

CREATE TABLE `mes-portal`.PortalEvent (
    id INT NOT NULL PRIMARY KEY,
    name VARCHAR(255) NULL,
    zeffyTicketingId VARCHAR(255) NULL
);

CREATE TABLE `mes-portal`.EventAttendee (
    id INT NOT NULL PRIMARY KEY,
    event_id INT NOT NULL,
    user_id INT NULL,
    membershipNumberSubmitted VARCHAR(255) NULL
);

CREATE TABLE `mes-portal`.ZeffyDonation (
    id INT NOT NULL PRIMARY KEY,
    ticketing_id VARCHAR(255) NULL,
    status VARCHAR(64) NULL,
    email VARCHAR(255) NULL
);
