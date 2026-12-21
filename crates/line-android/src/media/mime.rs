use std::collections::HashMap;
use std::sync::OnceLock;

static TABLE: &str = include_str!("mime.types");

pub fn table() -> &'static HashMap<String, String> {
    static MAP: OnceLock<HashMap<String, String>> = OnceLock::new();
    MAP.get_or_init(|| {
        let mut map = HashMap::new();
        for line in TABLE.lines() {
            let mut fields = line.split(' ');
            let Some(mime) = fields.next() else { continue };
            let mime = mime.trim_start_matches('?').to_lowercase();
            for spec in fields {
                match spec.strip_prefix('?') {
                    Some(ext) => {
                        map.entry(ext.to_lowercase())
                            .or_insert_with(|| mime.clone());
                    }
                    None => {
                        map.insert(spec.to_lowercase(), mime.clone());
                    }
                }
            }
        }
        map
    })
}

pub fn from_extension(extension: &str) -> Option<&'static str> {
    table().get(&extension.to_lowercase()).map(String::as_str)
}
