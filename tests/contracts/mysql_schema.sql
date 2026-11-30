-- FR-03. MySQL contract schema: every table and column mesbot reads or writes.
-- The mes-portal tables are limited to the columns mesbot uses. When the portal team changes
-- their schema, this file is the reference to update.
-- Statements are separated by a semicolon at the end of a line. The loader creates the two
-- databases (mesbot_test and `mes-portal`) first and runs these inside them.

CREATE TABLE user_states (
  state VARCHAR(255) NOT NULL PRIMARY KEY,
  user_id BIGINT NOT NULL,
  guild_id BIGINT NOT NULL,
  timestamp DATETIME NOT NULL
);

CREATE TABLE user_authorizations (
  discord_user_id BIGINT NOT NULL PRIMARY KEY,
  last_authorized TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
  access_token VARCHAR(255) NULL
);

CREATE TABLE server_roles (
  guild_id BIGINT NOT NULL PRIMARY KEY,
  role_id BIGINT NOT NULL,
  active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE server_logging (
  guild_id BIGINT NOT NULL PRIMARY KEY,
  channel_id BIGINT NOT NULL
);

CREATE TABLE server_verification (
  guild_id BIGINT NOT NULL PRIMARY KEY,
  channel_id BIGINT NOT NULL
);

CREATE TABLE server_event_roles (
  guild_id BIGINT NOT NULL PRIMARY KEY,
  event_id BIGINT NOT NULL,
  role_id BIGINT NOT NULL
);

CREATE TABLE auth_messages (
  state VARCHAR(255) NOT NULL PRIMARY KEY,
  message_id BIGINT NOT NULL,
  timestamp DATETIME NOT NULL
);

CREATE TABLE unauthorized_users (
  user_id BIGINT NOT NULL,
  guild_id BIGINT NOT NULL,
  notified_at DATETIME NOT NULL,
  PRIMARY KEY (user_id, guild_id)
);

CREATE TABLE expired_members (
  discord_user_id BIGINT PRIMARY KEY,
  membership_number VARCHAR(255),
  membership_expiration DATE,
  recorded_at DATETIME NOT NULL
);

CREATE TABLE daily_tasks (
  task_name VARCHAR(255) NOT NULL PRIMARY KEY,
  last_run_date DATE NOT NULL
);

CREATE TABLE banned_users (
  user_id BIGINT NOT NULL PRIMARY KEY
);

CREATE TABLE unbanned_users (
  user_id BIGINT NOT NULL PRIMARY KEY
);

CREATE TABLE `mes-portal`.User (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  emailAddress VARCHAR(255) NULL,
  firstName VARCHAR(255) NULL,
  lastName VARCHAR(255) NULL,
  nickname VARCHAR(255) NULL,
  membershipNumber VARCHAR(255) NULL,
  membershipExpiration DATE NULL,
  membershipType VARCHAR(32) NULL
);

CREATE TABLE `mes-portal`.EventAttendee (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  event_id INT NOT NULL,
  user_id INT NULL,
  membershipNumberSubmitted VARCHAR(255) NULL,
  zeffy_donation_id INT NULL,
  registeredAt DATETIME NULL
);

CREATE TABLE `mes-portal`.PortalEvent (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(255) NULL,
  startDate DATETIME NULL,
  zeffyTicketingId VARCHAR(255) NULL
);

CREATE TABLE `mes-portal`.ZeffyDonation (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  email VARCHAR(255) NULL,
  first_name VARCHAR(255) NULL,
  last_name VARCHAR(255) NULL,
  status VARCHAR(32) NULL,
  ticketing_id VARCHAR(255) NULL,
  amount DECIMAL(10,2) NULL,
  tickets_quantity INT NULL
);
