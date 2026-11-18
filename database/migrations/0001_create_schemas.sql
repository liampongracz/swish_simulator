-- The eight schemas of the Database schema tab, and the log of applied migrations.
-- Each component creates its own tables in a later migration, when it is built.

CREATE SCHEMA ops;
CREATE SCHEMA ref;
CREATE SCHEMA core;
CREATE SCHEMA pregame;
CREATE SCHEMA market;
CREATE SCHEMA model;
CREATE SCHEMA output;
CREATE SCHEMA api;

CREATE TABLE ops.schema_migrations (
    version INTEGER PRIMARY KEY,
    name VARCHAR NOT NULL,
    checksum VARCHAR NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL
);
