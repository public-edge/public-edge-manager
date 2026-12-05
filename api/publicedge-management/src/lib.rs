use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
pub const LIMIT: usize = 1024 * 1024;
pub const LEDGER: &str = "public-edge.dev/api-operations-v1";
pub const MODEL: &[&str] = &[
    "capacityWeight",
    "localAreaBonus",
    "priorityWeight",
    "latencyDivisorMs",
    "latencyPenaltyCap",
    "localNodeBonus",
];
pub fn digest(v: &Value) -> String {
    hash(&serde_json::to_vec(v).unwrap())
}
pub fn hash(b: &[u8]) -> String {
    format!("{:x}", Sha256::digest(b))
}
pub fn now() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs()
}
pub fn flags() -> Result<BTreeMap<String, String>, String> {
    let mut map = BTreeMap::new();
    let mut a = std::env::args().skip(1);
    while let Some(k) = a.next() {
        if !k.starts_with("--") {
            return Err("expected --option value".into());
        }
        let v = a.next().ok_or("missing option value")?;
        if map.insert(k, v).is_some() {
            return Err("duplicate option".into());
        }
    }
    Ok(map)
}
pub fn private_file(path: &str) -> Result<Vec<u8>, String> {
    let m = std::fs::symlink_metadata(path).map_err(|_| "cannot read private file")?;
    if !m.is_file() || m.len() > LIMIT as u64 {
        return Err("private file must be regular <=1MiB".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if m.permissions().mode() & 0o077 != 0 {
            return Err("private file permissions required".into());
        }
    }
    std::fs::read(path).map_err(|_| "cannot read private file".into())
}
fn identifier(v: &Value) -> bool {
    nonempty(v) && v.as_str().is_some_and(|s| s.chars().count() <= 256)
}
fn nonempty(v: &Value) -> bool {
    v.as_str().is_some_and(|s| {
        !s.trim().is_empty() && s.chars().count() <= 4096 && !s.chars().any(char::is_control)
    })
}
pub fn domain(s: &str) -> Result<String, String> {
    let s = s.strip_suffix('.').unwrap_or(s).to_ascii_lowercase();
    if s.is_empty()
        || s.len() > 253
        || !s.split('.').all(|l| {
            !l.is_empty()
                && l.len() <= 63
                && !l.starts_with('-')
                && !l.ends_with('-')
                && l.bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        })
    {
        return Err("invalid domain".into());
    }
    Ok(format!("{s}."))
}
fn integer(v: &Value) -> Option<u64> {
    v.as_u64().or_else(|| {
        v.as_f64()
            .filter(|n| {
                n.is_finite() && *n >= 0.0 && *n < 18446744073709551616.0 && n.fract() == 0.0
            })
            .map(|n| n as u64)
    })
}
pub fn validate(v: &Value) -> Result<(), String> {
    let obj = v.as_object().ok_or("runtime must be object")?;
    if obj.len() != 3
        || ["services", "model", "routes"]
            .iter()
            .any(|k| !v[*k].is_object())
    {
        return Err("runtime requires exactly services/model/routes objects".into());
    }
    for (k, v) in v["model"].as_object().unwrap() {
        if !MODEL.contains(&k.as_str())
            || integer(v).is_none()
            || (k == "latencyDivisorMs" && integer(v) == Some(0))
        {
            return Err("invalid model key/value".into());
        }
    }
    for (k, v) in v["services"].as_object().unwrap() {
        domain(k)?;
        if v.is_null() {
            continue;
        }
        let o = v.as_object().ok_or("service must be object or tombstone")?;
        if o.keys().any(|k| {
            ![
                "service",
                "class",
                "probePath",
                "probeHost",
                "acceptedStatuses",
            ]
            .contains(&k.as_str())
        }) || !nonempty(&v["service"])
        {
            return Err("invalid service definition".into());
        }
        if let Some(x) = v.get("class") {
            if !nonempty(x) {
                return Err("invalid service class".into());
            }
        }
        if let Some(x) = v.get("probePath") {
            if !nonempty(x) || !x.as_str().unwrap().starts_with('/') {
                return Err("invalid probe path".into());
            }
        }
        if let Some(x) = v.get("probeHost") {
            domain(x.as_str().ok_or("invalid probe host")?)?;
        }
        if let Some(x) = v.get("acceptedStatuses") {
            if !x
                .as_array()
                .ok_or("invalid HTTP statuses")?
                .iter()
                .all(|v| integer(v).is_some_and(|n| (100..=599).contains(&n)))
            {
                return Err("invalid HTTP statuses".into());
            }
        }
    }
    for (k, v) in v["routes"].as_object().unwrap() {
        if !nonempty(&json!(k)) || !v.is_array() {
            return Err("invalid route paths".into());
        }
    }
    if serde_json::to_vec(v).unwrap().len() > LIMIT {
        return Err("runtime exceeds1MiB".into());
    }
    Ok(())
}
pub fn desired(current: &Value, action: &str, p: &Value) -> Result<Value, String> {
    let params = p.as_object().ok_or("parameters must be object")?;
    let allowed: &[&str] = match action {
        "model.set" => &["key", "value"],
        "model.unset" => &["key"],
        "service.register" => &["domain", "definition"],
        "service.delete" | "service.reset" => &["domain"],
        "route.set" => &["service", "paths"],
        "route.delete" => &["service"],
        "runtime.restore" => &["backup"],
        "runtime.reset" => &["section"],
        _ => return Err("unsupported action".into()),
    };
    if params.len() != allowed.len() || allowed.iter().any(|k| !params.contains_key(*k)) {
        return Err("unexpected or missing action parameters".into());
    }
    let mut out = if action == "runtime.restore" {
        let backup = &p["backup"];
        if backup["schemaVersion"] != "public-edge.dev/api-runtime-backup/v1"
            || backup.as_object().map_or(true, |b| b.len() != 3)
            || backup["target"].as_object().map_or(true, |t| t.len() != 2)
            || !identifier(&backup["target"]["uid"])
            || !identifier(&backup["target"]["revision"])
        {
            return Err("invalid backup schema/identity".into());
        }
        backup["runtime"].clone()
    } else {
        validate(current)?;
        current.clone()
    };
    let string = |k: &str| {
        p[k].as_str()
            .filter(|s| !s.trim().is_empty())
            .ok_or_else(|| format!("invalid {k}"))
    };
    match action {
        "model.set" => {
            out["model"][string("key")?] = p["value"].clone();
        }
        "model.unset" => {
            let k = string("key")?;
            if !MODEL.contains(&k) {
                return Err("unknown model key".into());
            }
            out["model"].as_object_mut().unwrap().remove(k);
        }
        "service.register" => {
            out["services"][domain(string("domain")?)?] = p["definition"].clone();
            if p["definition"].is_null() {
                return Err("register requires a service definition".into());
            }
        }
        "service.delete" => {
            out["services"][domain(string("domain")?)?] = Value::Null;
        }
        "service.reset" => {
            out["services"]
                .as_object_mut()
                .unwrap()
                .remove(&domain(string("domain")?)?);
        }
        "route.set" => {
            out["routes"][string("service")?] = p["paths"].clone();
        }
        "route.delete" => {
            out["routes"]
                .as_object_mut()
                .unwrap()
                .remove(string("service")?);
        }
        "runtime.reset" => {
            let section = string("section")?;
            if !["all", "services", "model", "routes"].contains(&section) {
                return Err("invalid reset section".into());
            }
            for s in ["services", "model", "routes"] {
                if section == "all" || section == s {
                    out[s] = json!({});
                }
            }
        }
        _ => {}
    }
    // Restore input is untrusted JSON: prove section shapes before mutable indexing.
    validate(&out)?;
    if let Some(m) = out["model"].as_object_mut() {
        for v in m.values_mut() {
            if let Some(n) = integer(v) {
                *v = json!(n);
            }
        }
    }
    if let Some(services) = out["services"].as_object_mut() {
        for def in services.values_mut() {
            if let Some(statuses) = def
                .get_mut("acceptedStatuses")
                .and_then(Value::as_array_mut)
            {
                for v in statuses {
                    if let Some(n) = integer(v) {
                        *v = json!(n);
                    }
                }
            }
        }
    }
    validate(&out)?;
    Ok(out)
}
pub fn endpoint(url: &str) -> Result<(), String> {
    let u = reqwest::Url::parse(url).map_err(|_| "invalid endpoint")?;
    if u.username() != "" || u.password().is_some() || u.query().is_some() || u.fragment().is_some()
    {
        return Err("endpoint must not contain credentials, query or fragment".into());
    }
    if u.scheme() != "https"
        && !(u.scheme() == "http"
            && matches!(u.host_str(), Some("127.0.0.1" | "localhost" | "[::1]")))
    {
        return Err("HTTPS required except loopback test endpoints".into());
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn actions() {
        let d = json!({"services":{},"model":{},"routes":{}});
        assert!(desired(
            &d,
            "model.set",
            &json!({"key":"latencyDivisorMs","value":0})
        )
        .is_err());
        assert!(desired(&d, "model.set", &json!({"key":"capacityWeight","value":2})).is_ok());
        assert!(desired(&d, "service.delete", &json!({"domain":"bad/name"})).is_err());
        assert_eq!(
            desired(&d, "service.delete", &json!({"domain":"Test.Example"})).unwrap()["services"]
                ["test.example."],
            Value::Null
        );
        assert!(desired(&d, "runtime.reset", &json!({"section":"all","extra":1})).is_err());
    }
    #[test]
    fn endpoints() {
        assert!(endpoint("http://127.0.0.1:18000").is_ok());
        assert!(endpoint("http://public.example").is_err());
        assert!(endpoint("https://token@public.example").is_err());
    }
}

#[cfg(test)]
mod boundary_tests {
    use super::*;
    #[test]
    fn unicode_limits_are_character_counts() {
        let d = json!({"services":{},"model":{},"routes":{}});
        let p = json!({"domain":"unicode.example","definition":{"service":"测".repeat(4096)}});
        assert!(desired(&d, "service.register", &p).is_ok());
        let p = json!({"domain":"unicode.example","definition":{"service":"测".repeat(4097)}});
        assert!(desired(&d, "service.register", &p).is_err());
    }
    #[test]
    fn json_integer_semantics_are_normalized() {
        let d = json!({"services":{},"model":{},"routes":{}});
        let out = desired(
            &d,
            "model.set",
            &json!({"key":"capacityWeight","value":1.0}),
        )
        .unwrap();
        assert_eq!(out["model"]["capacityWeight"].as_u64(), Some(1));
    }
    #[test]
    fn restore_version_and_identity_shape_are_required() {
        let d = json!({"services":{},"model":{},"routes":{}});
        assert!(desired(&d, "runtime.restore", &json!({"backup":{"runtime":d}})).is_err());
    }
}

#[cfg(test)]
mod identifier_tests {
    use super::*;
    #[test]
    fn opaque_identifiers_reject_control_and_excess_characters() {
        for s in [
            "wrong\u{10}uid".to_string(),
            " ".to_string(),
            "界".repeat(257),
        ] {
            assert!(!identifier(&json!(s)));
        }
        assert!(identifier(&json!("old-revision-opaque")));
        assert!(identifier(&json!("界".repeat(256))));
    }
}

#[cfg(test)]
mod malformed_backup_tests {
    use super::*;
    #[test]
    fn malformed_restore_fails_without_indexing_panic() {
        let empty = json!({"model":{},"routes":{},"services":{}});
        for bad in [
            json!([null, null]),
            Value::Null,
            json!(42),
            json!("invalid"),
            json!({"model":[],"routes":{},"services":{}}),
            json!({"model":{},"routes":{},"services":{"test.example.":[]}}),
        ] {
            let p = json!({"backup":{"schemaVersion":"public-edge.dev/api-runtime-backup/v1","target":{"uid":"0","revision":"0"},"runtime":bad}});
            let result = std::panic::catch_unwind(|| desired(&empty, "runtime.restore", &p));
            assert!(result.is_ok(), "restore input must not panic");
            assert!(
                result.unwrap().is_err(),
                "invalid runtime must fail validation"
            );
        }
    }
}
