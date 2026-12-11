//! The estate's settings (row medulla-settings, increment 3): the set-points state/genome/settings.yml
//! names, held as MEDULLA_DATA_DIR/estate/<name>.json (store.rs writes it: 0700/0600, tmp + rename).
//! serve alone writes one, after its tier-1 and decider check; a reader reads the file and never
//! repairs it. A key the genome does not name is refused.
use serde_json::{json, Map, Value};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use nos_contract::wire::one_line;

pub const GENOME: &str = "state/genome/settings.yml";

pub struct Setting {
    pub name: String,
    pub scope: String,
    pub kind: String,
    pub default: Value,
    pub tier: u64,
}

pub fn genome(repo: &Path) -> Result<Vec<Setting>, String> {
    let path = repo.join(GENOME);
    let text = std::fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let doc: Value = serde_yaml_ng::from_str(&text).map_err(|e| format!("{}: {e}", path.display()))?;
    let all = doc["settings"].as_object().ok_or_else(|| format!("{}: no settings map", path.display()))?;
    Ok(all.iter().map(|(name, s)| Setting {
        name: name.clone(),
        scope: s["scope"].as_str().unwrap_or_default().into(),
        kind: s["type"].as_str().unwrap_or_default().into(),
        default: s["default"].clone(),
        tier: s["set_by"]["tier"].as_u64().unwrap_or(0),
    }).collect())
}

/// MEDULLA_DATA_DIR (default.config.yml medulla_data_dir), in the thalamus's, Wing's and medulla-pulse's
/// env; unset is no store.
pub fn data_dir() -> Option<PathBuf> {
    std::env::var_os("MEDULLA_DATA_DIR").filter(|v| !v.is_empty()).map(PathBuf::from)
}

pub fn estate_file(data: &Path, name: &str) -> PathBuf {
    data.join("estate").join(format!("{name}.json"))
}

/// Ok(None) when there is no file; Err when it does not read or decode, the file left as it is.
fn load(path: &Path) -> Result<Option<Value>, String> {
    match std::fs::read_to_string(path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(format!("{}: {e}", path.display())),
        Ok(t) => serde_json::from_str(&t).map(Some).map_err(|e| format!("{} does not decode: {e}", path.display())),
    }
}

/// The state's `settings`: each estate setting's value (its default while no file holds one), null when
/// its file cannot be read or no store is rendered; None when the genome cannot be read. A sentinel is
/// left out: the state's own set-point (loops_paused) reads its file.
pub fn read(repo: Option<&Path>) -> Option<BTreeMap<String, Value>> {
    let data = data_dir();
    Some(genome(repo?).ok()?.into_iter().filter(|s| s.scope == "estate" && s.kind != "sentinel").map(|s| {
        let v = match data.as_deref().map(|d| load(&estate_file(d, &s.name))) {
            Some(Ok(Some(v))) => v,
            Some(Ok(None)) => s.default,
            None | Some(Err(_)) => Value::Null,
        };
        (s.name, v)
    }).collect())
}

/// Why `job` is held by pulse.paused, or None. A store that does not read holds every job (fails closed),
/// as PulseRepository::listDue does.
pub fn paused(job: &str) -> Option<String> {
    match load(&estate_file(&data_dir()?, "pulse.paused")) {
        Ok(None) => None,
        Ok(Some(Value::Object(m))) => m.get(job).map(|e| format!("paused by {}", e["by"].as_str().unwrap_or("?"))),
        Ok(Some(_)) => Some("pulse.paused holds no map".into()),
        Err(e) => Some(format!("pulse.paused unreadable ({e})")),
    }
}

/// One store, one writer at a time: a change reads, merges and writes the whole file.
static WRITING: Mutex<()> = Mutex::new(());

/// One change, applied by serve after its tier-1 and decider check. A map setting changes per entry:
/// {entry: {reason?}} sets it stamped {by, at, reason?}, {entry: null} removes it. Returns the change as
/// written, which is what Wing is sent. Refused: a key the genome does not name, a type not served yet,
/// a bad shape, no store, or a file that does not read (left as it is).
pub fn set(repo: &Path, key: &str, change: &Value, by: &str) -> Result<Value, String> {
    let g = genome(repo).map_err(|e| format!("the settings genome is unreadable ({e}), so no key is known"))?;
    let s = g.iter().find(|s| s.name == key).ok_or_else(|| format!("{key} is no setting the genome names ({GENOME})"))?;
    if (key, s.kind.as_str(), s.tier) == ("loops.paused", "sentinel", 1) {
        return loops_paused(key, change);
    }
    // ponytail: only the estate-map, tier-1 shape is served; a person scope or a scalar adds its branch here.
    if (s.scope.as_str(), s.kind.as_str(), s.tier) != ("estate", "map", 1) {
        return Err(format!("{key} is a {} {} set by tier {}: not served yet", s.scope, s.kind, s.tier));
    }
    let data = data_dir().ok_or("MEDULLA_DATA_DIR is unset (a converge with --tags thalamus renders it), so there is no store")?;
    let change = change.as_object().filter(|c| !c.is_empty() && c.len() <= 50)
        .ok_or_else(|| format!("{key}: a change is an object of 1 to 50 entries"))?;
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs() as i64);
    let at = crate::serve::iso(now);
    let mut stamped = Map::new();
    for (entry, v) in change {
        if entry.is_empty() || entry.len() > 128 || !entry.bytes().all(|b| b.is_ascii_alphanumeric() || b":._-".contains(&b)) {
            return Err(format!("{entry:?} is no entry name (letters, digits and :._- up to 128)"));
        }
        let e = match v {
            Value::Null => Value::Null,
            Value::Object(o) if o.keys().all(|k| k == "reason") => {
                let mut e = json!({"by": by, "at": at});
                match o.get("reason") {
                    None => {}
                    Some(Value::String(r)) if r.chars().count() <= 300 && one_line(r) => {
                        if !r.trim().is_empty() {
                            e["reason"] = r.trim().into();
                        }
                    }
                    Some(_) => return Err(format!("{key}.{entry}: a reason is one line of at most 300 chars")),
                }
                e
            }
            _ => return Err(format!("{key}.{entry}: an entry is {{\"reason\"?}} or null; serve names who and when")),
        };
        stamped.insert(entry.clone(), e);
    }
    let _one = WRITING.lock().unwrap_or_else(|p| p.into_inner());
    let path = estate_file(&data, key);
    let mut value = load(&path)?.unwrap_or_else(|| s.default.clone());
    let map = value.as_object_mut().ok_or_else(|| format!("{} holds no map; it is left as it is", path.display()))?;
    for (k, v) in &stamped {
        if v.is_null() {
            map.remove(k);
        } else {
            map.insert(k.clone(), v.clone());
        }
    }
    crate::store::write(&path, &value)?;
    Ok(Value::Object(stamped))
}

/// loops.paused: {reason?} writes NOS_LOOPS_PAUSED_FILE as `nos loops pause` does (since:/reason: lines,
/// tmp + rename), null deletes it; lifting a pause that is not there is done. Returns the change for Wing.
fn loops_paused(key: &str, change: &Value) -> Result<Value, String> {
    let path = crate::state::loops_paused_file();
    let e = |e: std::io::Error| format!("{}: {e}", path.display());
    let reason = match change {
        Value::Null => {
            return match std::fs::remove_file(&path) {
                Err(x) if x.kind() != std::io::ErrorKind::NotFound => Err(e(x)),
                _ => Ok(json!({"on": false})),
            };
        }
        Value::Object(o) if o.keys().all(|k| k == "reason") => match o.get("reason") {
            None => None,
            Some(Value::String(r)) if r.chars().count() <= 300 && one_line(r) => Some(r.trim()).filter(|r| !r.is_empty()),
            Some(_) => return Err(format!("{key}: a reason is one line of at most 300 chars")),
        },
        _ => return Err(format!("{key}: a change is {{\"reason\"?}} to pause or null to lift; serve names who and when")),
    };
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs() as i64);
    let since = crate::serve::iso(now);
    let mut text = format!("since: {since}\n");
    let mut written = json!({"on": true, "since": since});
    if let Some(r) = reason {
        text += &format!("reason: {r}\n");
        written["reason"] = r.into();
    }
    let _one = WRITING.lock().unwrap_or_else(|p| p.into_inner());
    std::fs::create_dir_all(path.parent().ok_or("the loops pause file has no directory")?).map_err(e)?;
    let tmp = path.with_extension(format!("tmp-{}", std::process::id()));
    std::fs::write(&tmp, text).map_err(e)?;
    std::fs::rename(&tmp, &path).map_err(|x| {
        let _ = std::fs::remove_file(&tmp);
        e(x)
    })?;
    Ok(written)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reason_with_a_bidi_control_is_refused() {
        let data = std::env::temp_dir().join(format!("settings-bidi-{}", std::process::id()));
        std::env::set_var("MEDULLA_DATA_DIR", &data);
        let repo = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..");
        let set = |r: &str| set(&repo, "pulse.paused", &json!({"a:plain": {"reason": r}}), "alice");
        assert!(set("a\u{2066}b").is_err_and(|e| e.contains("one line")), "a bidi isolate passed");
        assert!(set("výpadek dodavatele").is_ok());
        let _ = std::fs::remove_dir_all(&data);
    }
}
