pub use line_core::{LineError, Result};

pub struct Account {
    pub mid: String,
}

pub fn open_account() -> Result<Account> {
    Err(LineError::new("not implemented yet"))
}
