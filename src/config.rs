use crate::capabilities::Capabilities;
use serde_json::{Map, Value};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct Config {
    pub root: PathBuf,
    pub capabilities: Capabilities,
    pub files: BTreeMap<String, Value>,
    pub errors: Vec<String>,
    /// Explicit in-memory deep-link declaration override used by deterministic
    /// parity scenarios. Normal scans leave this empty and retain file reloads.
    pub deeplink_override: Option<Value>,
}

impl Config {
    pub fn load(root: impl AsRef<Path>) -> Result<Self, String> {
        let root = root.as_ref().to_path_buf();
        let capabilities_raw = read_json(root.join("config/engine_capabilities.json"))?;
        let capabilities: Capabilities = serde_json::from_value(capabilities_raw)
            .map_err(|error| format!("invalid config/engine_capabilities.json: {error}"))?;
        let mut files = BTreeMap::new();
        let mut errors = Vec::new();
        for relative in [
            "config/bookmaker_markets.json",
            "config/generated/bookmaker_markets.json",
            "config/team_mappings.json",
            "config/league_mappings.json",
            "config/league_equivalences.json",
            "config/team_alias_allowlist.json",
            "config/bookmaker_deeplinks.json",
            "config/bookmaker_destinations.json",
        ] {
            match read_json(root.join(relative)) {
                Ok(value) => {
                    files.insert(relative.to_owned(), value);
                }
                Err(error) => errors.push(format!("{relative}: {error}")),
            }
        }
        Ok(Self {
            root,
            capabilities,
            files,
            errors,
            deeplink_override: None,
        })
    }

    pub fn file(&self, relative: &str) -> Option<&Value> {
        self.files.get(relative)
    }

    pub fn object(&self, relative: &str) -> Map<String, Value> {
        self.file(relative)
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default()
    }
}

pub fn read_json(path: impl AsRef<Path>) -> Result<Value, String> {
    let path = path.as_ref();
    let bytes = fs::read(path).map_err(|error| format!("{}: {error}", path.display()))?;
    serde_json::from_slice(&bytes).map_err(|error| format!("{}: {error}", path.display()))
}

pub fn json_string(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_owned()
}

pub fn json_strings(value: &Value, key: &str) -> Vec<String> {
    value
        .get(key)
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default()
}
