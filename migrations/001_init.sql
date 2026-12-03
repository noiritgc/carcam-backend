-- CarCam Backend MVP (v1.1) — Supabase Postgres Schema
-- Run this script once in the Supabase SQL Editor.

CREATE TABLE IF NOT EXISTS analyses (
    analysis_id      TEXT PRIMARY KEY,
    user_id          TEXT NULL,
    vehicle_year     INTEGER NULL,
    vehicle_make     TEXT NULL,
    vehicle_model    TEXT NULL,
    user_description TEXT NULL,
    status           TEXT NOT NULL CHECK (status IN ('created', 'uploading', 'processing', 'done', 'failed')),
    error_message    TEXT NULL,
    result_json      JSONB NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS media_items (
    media_id         TEXT PRIMARY KEY,
    analysis_id      TEXT NOT NULL REFERENCES analyses(analysis_id) ON DELETE CASCADE,
    media_type       TEXT NOT NULL CHECK (media_type IN ('photo', 'video')),
    mime_type        TEXT NOT NULL,
    file_size_bytes  BIGINT NOT NULL,
    duration_seconds DOUBLE PRECISION NULL,
    storage_path     TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_analyses_user_id ON analyses(user_id);
CREATE INDEX IF NOT EXISTS idx_media_items_analysis_id ON media_items(analysis_id);
