use rusqlite::{params, Connection, OptionalExtension, Transaction};
use serde_json::{Map, Value};

use crate::{now_secs, Result, Store};

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Tokens {
    pub mid: Option<String>,
    pub auth_token: Option<String>,
    pub refresh_token: Option<String>,
    pub token_v3: Map<String, Value>,
    pub saved_at: Option<i64>,
    pub login_at: Option<f64>,
    pub device_type: Option<String>,
    pub app: Option<String>,
    pub generation: i64,
}

impl Store {
    pub fn tokens(&self) -> Result<Option<Tokens>> {
        self.read(get)
    }

    pub fn token_generation(&self) -> Result<i64> {
        self.read(|c| {
            Ok(
                c.query_row("SELECT generation FROM tokens WHERE id = 1", [], |r| {
                    r.get(0)
                })
                .optional()?
                .unwrap_or(0),
            )
        })
    }

    pub fn save_tokens(&self, tokens: &Tokens) -> Result<Tokens> {
        self.write(|tx| put(tx, tokens))
    }

    pub fn save_token_v3(
        &self,
        token_v3: &Map<String, Value>,
        mid: Option<&str>,
    ) -> Result<Tokens> {
        self.write(|tx| {
            let mut t = get(tx)?.unwrap_or_default();
            t.token_v3
                .extend(token_v3.iter().map(|(k, v)| (k.clone(), v.clone())));
            let text = |k: &str| {
                t.token_v3
                    .get(k)
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(String::from)
            };
            if let Some(v) = text("accessToken") {
                t.auth_token = Some(v);
            }
            if let Some(v) = text("refreshToken") {
                t.refresh_token = Some(v);
            }
            t.saved_at = Some(now_secs());
            if let Some(mid) = mid.filter(|m| !m.is_empty()) {
                t.mid = Some(mid.to_string());
            }
            put(tx, &t)
        })
    }

    pub fn clear_tokens(&self) -> Result<bool> {
        self.write(|tx| Ok(tx.execute("DELETE FROM tokens", [])? > 0))
    }
}

fn get(c: &Connection) -> Result<Option<Tokens>> {
    let row = c
        .query_row(
            "SELECT mid, auth_token, refresh_token, token_v3, saved_at, login_at, device_type, app, generation \
             FROM tokens WHERE id = 1",
            [],
            |r| {
                Ok((
                    Tokens {
                        mid: r.get(0)?,
                        auth_token: r.get(1)?,
                        refresh_token: r.get(2)?,
                        token_v3: Map::new(),
                        saved_at: r.get(4)?,
                        login_at: r.get(5)?,
                        device_type: r.get(6)?,
                        app: r.get(7)?,
                        generation: r.get(8)?,
                    },
                    r.get::<_, String>(3)?,
                ))
            },
        )
        .optional()?;
    row.map(|(mut t, v3)| {
        t.token_v3 = serde_json::from_str(&v3)?;
        Ok(t)
    })
    .transpose()
}

fn put(tx: &Transaction, t: &Tokens) -> Result<Tokens> {
    let generation: i64 = tx
        .query_row("SELECT generation FROM tokens WHERE id = 1", [], |r| {
            r.get(0)
        })
        .optional()?
        .unwrap_or(0)
        + 1;
    tx.execute(
        "INSERT OR REPLACE INTO tokens (id, mid, auth_token, refresh_token, token_v3, saved_at, login_at, device_type, \
         app, generation) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        params![
            t.mid,
            t.auth_token,
            t.refresh_token,
            serde_json::to_string(&t.token_v3)?,
            t.saved_at,
            t.login_at,
            t.device_type,
            t.app,
            generation
        ],
    )?;
    Ok(Tokens {
        generation,
        ..t.clone()
    })
}
