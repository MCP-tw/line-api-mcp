use rusqlite::{Connection, TransactionBehavior};

use crate::Result;

const MIGRATIONS: &[&str] = &[V1];

const V1: &str = "
CREATE TABLE tokens (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mid TEXT,
    auth_token TEXT,
    refresh_token TEXT,
    token_v3 TEXT NOT NULL DEFAULT '{}',
    saved_at INTEGER,
    login_at REAL,
    device_type TEXT,
    app TEXT,
    generation INTEGER NOT NULL DEFAULT 0);

CREATE TABLE device (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL);

CREATE TABLE config (
    mid TEXT PRIMARY KEY,
    config_map TEXT NOT NULL DEFAULT '{}',
    revision INTEGER NOT NULL DEFAULT 0,
    saved_at INTEGER,
    e2ee_enable INTEGER NOT NULL DEFAULT 0);

CREATE TABLE media_flow (
    mid TEXT NOT NULL,
    chat_mid TEXT NOT NULL,
    image INTEGER NOT NULL,
    video INTEGER NOT NULL,
    audio INTEGER NOT NULL,
    file INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (mid, chat_mid));

CREATE TABLE obs_cache (
    mid TEXT NOT NULL,
    tbl TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    sampled_data_hash TEXT NOT NULL,
    row TEXT NOT NULL,
    PRIMARY KEY (mid, tbl, file_hash));
CREATE INDEX obs_cache_by_sample ON obs_cache (mid, tbl, sampled_data_hash);

CREATE TABLE counter (
    mid TEXT NOT NULL,
    name TEXT NOT NULL,
    value INTEGER NOT NULL,
    PRIMARY KEY (mid, name));

CREATE TABLE local (
    mid TEXT NOT NULL,
    section TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (mid, section, key));

CREATE TABLE e2ee_key (
    mid TEXT NOT NULL,
    key_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    public_key BLOB NOT NULL,
    private_key BLOB NOT NULL,
    created_time INTEGER NOT NULL,
    PRIMARY KEY (mid, key_id));

CREATE TABLE sync_state (
    mid TEXT PRIMARY KEY,
    local_revision INTEGER NOT NULL DEFAULT 0,
    global_revision INTEGER NOT NULL DEFAULT 0,
    individual_revision INTEGER NOT NULL DEFAULT 0,
    initial_full_sync_prepared INTEGER NOT NULL DEFAULT 0,
    other_full_sync_requested INTEGER NOT NULL DEFAULT 0,
    last_partial_full_syncs TEXT NOT NULL DEFAULT '{}');

CREATE TABLE full_sync (
    mid TEXT PRIMARY KEY,
    next_local_revision INTEGER NOT NULL,
    trigger_reasons TEXT NOT NULL,
    categories TEXT NOT NULL,
    requested_at INTEGER NOT NULL,
    progress TEXT NOT NULL DEFAULT '{}');

CREATE TABLE chat (
    mid TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    type INTEGER,
    last_from_mid TEXT,
    last_message TEXT,
    last_message_id TEXT,
    last_created_time INTEGER,
    message_count INTEGER NOT NULL DEFAULT 0,
    read_message_count INTEGER NOT NULL DEFAULT 0,
    read_up TEXT,
    is_archived INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (mid, chat_id));
CREATE INDEX chat_by_time ON chat (mid, last_created_time DESC);

CREATE TABLE chat_history (
    mid TEXT NOT NULL,
    server_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    from_mid TEXT,
    type INTEGER,
    content TEXT,
    created_time INTEGER,
    delivered_time INTEGER,
    parameter TEXT,
    message TEXT NOT NULL,
    kind TEXT,
    status TEXT,
    PRIMARY KEY (mid, server_id));
CREATE INDEX history_by_chat ON chat_history (mid, chat_id, created_time);

CREATE TABLE uen_job (
    mid TEXT NOT NULL,
    job_key TEXT NOT NULL,
    execution_time INTEGER NOT NULL,
    PRIMARY KEY (mid, job_key));

CREATE TABLE reactions (
    mid TEXT NOT NULL,
    server_message_id INTEGER NOT NULL,
    member_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    reaction_time_millis INTEGER NOT NULL,
    reaction_type TEXT NOT NULL,
    custom_reaction TEXT,
    PRIMARY KEY (mid, server_message_id, member_id));
CREATE INDEX reactions_by_time ON reactions (mid, server_message_id, reaction_time_millis);
CREATE INDEX reactions_by_chat ON reactions (mid, chat_id);

CREATE TABLE sticker (
    package_id TEXT NOT NULL,
    sticker_id TEXT NOT NULL,
    description TEXT,
    described_at INTEGER,
    image BLOB,
    image_ext TEXT,
    PRIMARY KEY (package_id, sticker_id));

CREATE TABLE package (
    owner TEXT NOT NULL,
    package_id TEXT NOT NULL,
    name TEXT,
    version INTEGER,
    hash TEXT,
    resource_type INTEGER,
    granted_by_default INTEGER,
    valid_until INTEGER,
    availability INTEGER,
    fetched_at INTEGER,
    PRIMARY KEY (owner, package_id));

CREATE TABLE package_sticker (
    package_id TEXT NOT NULL,
    sticker_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
    PRIMARY KEY (package_id, sticker_id));

CREATE TABLE watch_session (
    claude_pid INTEGER PRIMARY KEY,
    owner INTEGER NOT NULL,
    claude_start TEXT NOT NULL,
    channel INTEGER NOT NULL,
    cursor INTEGER NOT NULL,
    subs TEXT NOT NULL,
    pending TEXT NOT NULL);

CREATE TABLE watch_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claude_pid INTEGER NOT NULL,
    event TEXT NOT NULL);
CREATE INDEX watch_event_by_pid ON watch_event (claude_pid, id);

CREATE TABLE watch_offset (
    claude_pid INTEGER NOT NULL,
    reader TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    PRIMARY KEY (claude_pid, reader));

CREATE TABLE lease (
    name TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    expires_at INTEGER NOT NULL);
";

pub const VERSION: i64 = MIGRATIONS.len() as i64;

pub fn migrate(conn: &mut Connection) -> Result<()> {
    let current: i64 = conn.pragma_query_value(None, "user_version", |r| r.get(0))?;
    if current >= VERSION {
        return Ok(());
    }
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let current: i64 = tx.pragma_query_value(None, "user_version", |r| r.get(0))?;
    for sql in &MIGRATIONS[current.max(0) as usize..] {
        tx.execute_batch(sql)?;
    }
    tx.pragma_update(None, "user_version", VERSION)?;
    tx.commit()?;
    Ok(())
}
