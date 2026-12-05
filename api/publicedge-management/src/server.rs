#[path = "../../../delivery/kube_tls.rs"]
mod kube_tls;
#[path = "../../../delivery/tls.rs"]
mod product_tls;
use axum::{
    extract::{DefaultBodyLimit, Path, State},
    http::{header, HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use publicedge_management::*;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    io::Read,
    sync::{Arc, Mutex},
};
#[derive(Clone)]
struct App {
    http: kube_tls::Client,
    kube: String,
    sa: String,
    resource: String,
    auth_file: String,
    plans: Arc<Mutex<BTreeMap<String, Value>>>,
}
#[derive(Debug)]
struct Error(StatusCode, &'static str);
type Result<T> = std::result::Result<T, Error>;
impl IntoResponse for Error {
    fn into_response(self) -> Response {
        (
            self.0,
            Json(json!({"error":{"code":self.1,"message":self.1}})),
        )
            .into_response()
    }
}
fn error(code: StatusCode, s: &'static str) -> Error {
    Error(code, s)
}
fn equal(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0u8, |d, (a, b)| d | (a ^ b)) == 0
}
fn principal(a: &App, h: &HeaderMap, write: bool) -> Result<String> {
    let token = h
        .get(header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.strip_prefix("Bearer "))
        .filter(|s| !s.is_empty() && s.len() <= 4096)
        .ok_or(error(StatusCode::UNAUTHORIZED, "unauthorized"))?;
    let digest = hash(token.as_bytes());
    let config = read_auth(&a.auth_file).map_err(|_| {
        error(
            StatusCode::SERVICE_UNAVAILABLE,
            "auth_configuration_unavailable",
        )
    })?;
    for entry in config["tokens"]
        .as_array()
        .ok_or(error(StatusCode::INTERNAL_SERVER_ERROR, "auth_config"))?
    {
        if equal(
            digest.as_bytes(),
            entry["sha256"].as_str().unwrap_or("").as_bytes(),
        ) {
            if write && entry["role"] != "operator" {
                return Err(error(StatusCode::FORBIDDEN, "operator_required"));
            }
            return Ok(entry["subject"].as_str().unwrap_or("unknown").into());
        }
    }
    Err(error(StatusCode::UNAUTHORIZED, "unauthorized"))
}
impl App {
    async fn request(
        &self,
        method: reqwest::Method,
        patch: Option<Value>,
        dry: bool,
    ) -> Result<Value> {
        let token = std::fs::read_to_string(&self.sa).map_err(|_| {
            error(
                StatusCode::SERVICE_UNAVAILABLE,
                "service_identity_unavailable",
            )
        })?;
        let mut r = self
            .http
            .get()
            .map_err(|_| error(StatusCode::SERVICE_UNAVAILABLE, "cluster_trust_unavailable"))?
            .request(
                method,
                format!(
                    "{}{}{}",
                    self.kube,
                    self.resource,
                    if dry { "?dryRun=All" } else { "" }
                ),
            )
            .bearer_auth(token.trim());
        if let Some(p) = patch {
            r = r
                .header(header::CONTENT_TYPE, "application/merge-patch+json")
                .json(&p);
        }
        let mut reply = r
            .send()
            .await
            .map_err(|_| error(StatusCode::SERVICE_UNAVAILABLE, "cluster_transport_failure"))?;
        let status = reply.status();
        if !status.is_success() {
            return Err(match status.as_u16() {
                409 => error(StatusCode::CONFLICT, "revision_conflict"),
                404 => error(StatusCode::SERVICE_UNAVAILABLE, "runtime_not_installed"),
                401 | 403 => error(StatusCode::SERVICE_UNAVAILABLE, "cluster_identity_denied"),
                _ => error(StatusCode::BAD_GATEWAY, "cluster_rejected"),
            });
        }
        let mut b = Vec::new();
        while let Some(chunk) = reply
            .chunk()
            .await
            .map_err(|_| error(StatusCode::BAD_GATEWAY, "cluster_read_failure"))?
        {
            if b.len() + chunk.len() > 2 * LIMIT {
                return Err(error(StatusCode::BAD_GATEWAY, "cluster_payload_too_large"));
            }
            b.extend_from_slice(&chunk);
        }
        serde_json::from_slice(&b)
            .map_err(|_| error(StatusCode::BAD_GATEWAY, "cluster_invalid_json"))
    }
    async fn read(&self) -> Result<Value> {
        self.request(reqwest::Method::GET, None, false).await
    }
    async fn patch(&self, p: Value, dry: bool) -> Result<Value> {
        self.request(reqwest::Method::PATCH, Some(p), dry).await
    }
}
fn runtime(v: &Value) -> Result<Value> {
    serde_json::from_str(
        v["data"]["runtime.json"]
            .as_str()
            .ok_or(error(StatusCode::UNPROCESSABLE_ENTITY, "runtime_corrupt"))?,
    )
    .map_err(|_| error(StatusCode::UNPROCESSABLE_ENTITY, "runtime_corrupt"))
}
fn target(v: &Value) -> Result<Value> {
    let m = &v["metadata"];
    if m["uid"].as_str().unwrap_or("").is_empty()
        || m["resourceVersion"].as_str().unwrap_or("").is_empty()
    {
        return Err(error(StatusCode::BAD_GATEWAY, "runtime_identity_missing"));
    }
    Ok(json!({"uid":m["uid"],"revision":m["resourceVersion"]}))
}
fn etag(t: &Value) -> String {
    format!(
        "\"{}\"",
        hash(
            format!(
                "{}:{}",
                t["uid"].as_str().unwrap(),
                t["revision"].as_str().unwrap()
            )
            .as_bytes()
        )
    )
}
fn ledger(v: &Value) -> Result<Value> {
    let s = v["metadata"]["annotations"][LEDGER]
        .as_str()
        .unwrap_or("{}");
    let out: Value = serde_json::from_str(s)
        .map_err(|_| error(StatusCode::CONFLICT, "operation_ledger_corrupt"))?;
    if !out.is_object() {
        return Err(error(StatusCode::CONFLICT, "operation_ledger_corrupt"));
    }
    Ok(out)
}
fn patch(t: &Value, desired: &Value, records: Option<&Value>) -> Value {
    let mut p = json!({"metadata":{"uid":t["uid"],"resourceVersion":t["revision"]},"data":{"runtime.json":serde_json::to_string(desired).unwrap()}});
    if let Some(r) = records {
        p["metadata"]["annotations"] = json!({LEDGER:serde_json::to_string(r).unwrap()});
    }
    p
}
async fn status(State(a): State<App>, h: HeaderMap) -> Result<Response> {
    principal(&a, &h, false)?;
    let cm = a.read().await?;
    let t = target(&cm)?;
    let r = runtime(&cm)?;
    validate(&r).map_err(|_| error(StatusCode::UNPROCESSABLE_ENTITY, "runtime_invalid"))?;
    let value = json!({"product":"publicedge","apiVersion":"v1","target":t,"runtime":r,"desired":{"revision":digest(&r),"state":"accepted"},"observed":{"revision":null,"state":null},"delivery":{"state":"persisted","resourceRevision":t["revision"]},"verification":{"state":"not_run","evidence":[]}});
    Ok(([(header::ETAG, etag(&t))], Json(value)).into_response())
}
async fn doctor(State(a): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    principal(&a, &h, false)?;
    let cm = a.read().await?;
    let valid = runtime(&cm)
        .ok()
        .as_ref()
        .is_some_and(|r| validate(r).is_ok());
    Ok(Json(
        json!({"product":"publicedge","target":target(&cm)?,"runtimeValid":valid,"mutation":false,"observed":{"revision":null,"state":null},"delivery":{"state":"persisted","resourceRevision":cm["metadata"]["resourceVersion"]},"verification":{"state":"not_run","evidence":[],"reason":"DNS consumer observation is not configured; API persistence does not establish data-plane health"}}),
    ))
}
async fn export(State(a): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    principal(&a, &h, false)?;
    let cm = a.read().await?;
    let r = runtime(&cm)?;
    validate(&r).map_err(|_| error(StatusCode::UNPROCESSABLE_ENTITY, "runtime_invalid"))?;
    Ok(Json(
        json!({"schemaVersion":"public-edge.dev/api-runtime-backup/v1","target":target(&cm)?,"runtime":r}),
    ))
}
async fn plan(
    State(a): State<App>,
    h: HeaderMap,
    payload: std::result::Result<Json<Value>, axum::extract::rejection::JsonRejection>,
) -> Result<Json<Value>> {
    let Json(body) = payload.map_err(|_| error(StatusCode::BAD_REQUEST, "invalid_json"))?;
    let who = principal(&a, &h, true)?;
    let obj = body
        .as_object()
        .ok_or(error(StatusCode::BAD_REQUEST, "invalid_plan"))?;
    if obj.len() != 3
        || !["action", "target", "parameters"]
            .iter()
            .all(|k| obj.contains_key(*k))
    {
        return Err(error(StatusCode::BAD_REQUEST, "invalid_plan"));
    }
    let action = body["action"]
        .as_str()
        .ok_or(error(StatusCode::BAD_REQUEST, "invalid_action"))?;
    // Validate intent before touching Kubernetes, including schema and unsupported fields.
    desired(
        &json!({"model":{},"services":{},"routes":{}}),
        action,
        &body["parameters"],
    )
    .map_err(|_| error(StatusCode::BAD_REQUEST, "invalid_intent"))?;
    let cm = a.read().await?;
    let t = target(&cm)?;
    if body["target"] != t {
        return Err(error(StatusCode::CONFLICT, "target_changed"));
    }
    if action == "runtime.restore" && body["parameters"]["backup"]["target"]["uid"] != t["uid"] {
        return Err(error(StatusCode::CONFLICT, "backup_target_changed"));
    }
    let before = if action == "runtime.restore" {
        runtime(&cm).unwrap_or(Value::Null)
    } else {
        runtime(&cm)?
    };
    let want = desired(&before, action, &body["parameters"])
        .map_err(|_| error(StatusCode::UNPROCESSABLE_ENTITY, "runtime_invalid"))?;
    let dry = a.patch(patch(&t, &want, None), true).await?;
    if target(&dry)?["uid"] != t["uid"] || runtime(&dry)? != want {
        return Err(error(StatusCode::BAD_GATEWAY, "preview_differs"));
    }
    let expires = now() + 120;
    let canonical = json!({"action":action,"target":t,"parameters":body["parameters"],"desired":want,"expiresAt":expires});
    let pd = digest(&canonical);
    let mut random = [0; 32];
    std::fs::File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut random))
        .map_err(|_| error(StatusCode::INTERNAL_SERVER_ERROR, "entropy_unavailable"))?;
    let id = hash(&random);
    let delta = ["services", "model", "routes"]
        .iter()
        .filter(|s| before[**s] != want[**s])
        .map(|s| json!({"section":s,"before":before[*s],"after":want[*s]}))
        .collect::<Vec<_>>();
    let public = json!({"planID":id,"planDigest":pd,"target":t,"etag":etag(&t),"delta":delta,"desired":want,"expiresAt":expires});
    let mut plans = a
        .plans
        .lock()
        .map_err(|_| error(StatusCode::INTERNAL_SERVER_ERROR, "plan_lock"))?;
    let entry = json!({"public":public,"subject":who,"action":action});
    cache_plan(&mut plans, id, entry, now())?;
    Ok(Json(public))
}
fn cache_plan(
    plans: &mut BTreeMap<String, Value>,
    id: String,
    entry: Value,
    at: u64,
) -> Result<()> {
    plans.retain(|_, v| v["public"]["expiresAt"].as_u64().unwrap_or(0) > at);
    let bytes = serde_json::to_vec(&entry).unwrap().len();
    let cached: usize = plans
        .values()
        .map(|v| serde_json::to_vec(v).unwrap().len())
        .sum();
    if plans.len() >= 128 || cached + bytes > 8 * 1024 * 1024 {
        return Err(error(StatusCode::TOO_MANY_REQUESTS, "plan_capacity"));
    }
    plans.insert(id, entry);
    Ok(())
}
fn prune_receipts(records: &mut Value, at: u64) {
    records
        .as_object_mut()
        .unwrap()
        .retain(|_, v| v["expiresAt"].as_u64().unwrap_or(0) > at);
}
fn render(record: &Value, cm: &Value) -> Value {
    let current = runtime(cm).ok();
    let persisted = current
        .as_ref()
        .is_some_and(|v| digest(v) == record["desiredRevision"].as_str().unwrap_or(""));
    json!({"operationID":record["operationID"],"status":"reconciling","desired":{"revision":record["desiredRevision"],"state":"accepted"},"observed":{"revision":null,"state":null},"delivery":{"state":if persisted{"persisted"}else{"superseded"},"resourceRevision":null},"verification":{"state":"not_run","evidence":[]}})
}
async fn operate(
    State(a): State<App>,
    h: HeaderMap,
    payload: std::result::Result<Json<Value>, axum::extract::rejection::JsonRejection>,
) -> Result<Response> {
    let Json(body) = payload.map_err(|_| error(StatusCode::BAD_REQUEST, "invalid_json"))?;
    let who = principal(&a, &h, true)?;
    let o = body
        .as_object()
        .ok_or(error(StatusCode::BAD_REQUEST, "invalid_operation"))?;
    if o.len() != 2 || !body["planID"].is_string() || !body["planDigest"].is_string() {
        return Err(error(StatusCode::BAD_REQUEST, "invalid_operation"));
    }
    let id = body["planID"].as_str().unwrap();
    let pd = body["planDigest"].as_str().unwrap();
    let key = h
        .get("idempotency-key")
        .and_then(|v| v.to_str().ok())
        .filter(|s| {
            (8..=128).contains(&s.len())
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
        })
        .ok_or(error(StatusCode::BAD_REQUEST, "idempotency_key_required"))?;
    let matched = h
        .get(header::IF_MATCH)
        .and_then(|v| v.to_str().ok())
        .ok_or(error(
            StatusCode::PRECONDITION_REQUIRED,
            "if_match_required",
        ))?;
    let cm = a.read().await?;
    let mut records = ledger(&cm)?;
    prune_receipts(&mut records, now());
    let kh = hash(key.as_bytes());
    if let Some(old) = records.get(&kh) {
        if old["targetUID"] != cm["metadata"]["uid"] {
            return Err(error(StatusCode::CONFLICT, "idempotency_target_changed"));
        }
        if old["planID"] != id || old["planDigest"] != pd || old["subject"] != who {
            return Err(error(StatusCode::CONFLICT, "idempotency_key_reused"));
        }
        if old["etag"] != matched {
            return Err(error(StatusCode::PRECONDITION_FAILED, "etag_changed"));
        }
        return Ok((
            StatusCode::OK,
            [(
                header::LOCATION,
                format!(
                    "/v1/operations/{}",
                    old["operationID"].as_str().unwrap_or("")
                ),
            )],
            Json(render(old, &cm)),
        )
            .into_response());
    }
    let saved = a
        .plans
        .lock()
        .map_err(|_| error(StatusCode::INTERNAL_SERVER_ERROR, "plan_lock"))?
        .get(id)
        .cloned()
        .ok_or(error(
            StatusCode::NOT_FOUND,
            "plan_unknown_or_server_restarted",
        ))?;
    let p = &saved["public"];
    if saved["subject"] != who {
        return Err(error(StatusCode::FORBIDDEN, "plan_owner_required"));
    }
    if p["planDigest"] != pd {
        return Err(error(StatusCode::CONFLICT, "plan_digest_mismatch"));
    }
    if p["expiresAt"].as_u64().unwrap_or(0) <= now() {
        return Err(error(StatusCode::CONFLICT, "plan_expired"));
    }
    let t = target(&cm)?;
    if matched != p["etag"].as_str().unwrap_or("") || matched != etag(&t) {
        return Err(error(StatusCode::PRECONDITION_FAILED, "etag_changed"));
    }
    if p["target"] != t {
        return Err(error(StatusCode::CONFLICT, "target_changed"));
    }
    if records.as_object().unwrap().len() >= 128 {
        return Err(error(
            StatusCode::INSUFFICIENT_STORAGE,
            "operation_ledger_capacity",
        ));
    }
    let opid = hash(format!("{id}:{kh}").as_bytes());
    let rec = json!({"operationID":opid,"planID":id,"planDigest":pd,"etag":matched,"subject":who,"desiredRevision":digest(&p["desired"]),"targetUID":t["uid"],"createdAt":now(),"expiresAt":now()+86400});
    records[&kh] = rec.clone();
    if serde_json::to_vec(&records).unwrap().len() > 64 * 1024 {
        return Err(error(
            StatusCode::INSUFFICIENT_STORAGE,
            "operation_ledger_capacity",
        ));
    }
    let patched = a
        .patch(patch(&t, &p["desired"], Some(&records)), false)
        .await?;
    if target(&patched)?["uid"] != t["uid"] || runtime(&patched)? != p["desired"] {
        return Err(error(StatusCode::BAD_GATEWAY, "delivery_readback_differs"));
    }
    let read = a.read().await?;
    if target(&read)?["uid"] != t["uid"] {
        return Err(error(StatusCode::CONFLICT, "runtime_identity_changed"));
    }
    Ok((
        StatusCode::ACCEPTED,
        [(header::LOCATION, format!("/v1/operations/{opid}"))],
        Json(render(&rec, &read)),
    )
        .into_response())
}
async fn operation(
    State(a): State<App>,
    h: HeaderMap,
    Path(id): Path<String>,
) -> Result<Json<Value>> {
    let who = principal(&a, &h, false)?;
    let cm = a.read().await?;
    let records = ledger(&cm)?;
    let rec = records
        .as_object()
        .unwrap()
        .values()
        .find(|v| {
            v["operationID"] == id
                && v["subject"] == who
                && v["targetUID"] == cm["metadata"]["uid"]
                && v["expiresAt"].as_u64().unwrap_or(0) > now()
        })
        .ok_or(error(StatusCode::NOT_FOUND, "operation_not_found"))?;
    Ok(Json(render(rec, &cm)))
}
async fn openapi() -> Response {
    (
        [(header::CONTENT_TYPE, "application/json")],
        include_str!("../../openapi.json"),
    )
        .into_response()
}
async fn docs() -> Response {
    (
        [(header::CONTENT_TYPE, "text/html; charset=utf-8")],
        include_str!("../../docs/index.html"),
    )
        .into_response()
}
async fn scalar() -> Response {
    (
        [(header::CONTENT_TYPE, "application/javascript")],
        include_bytes!("../../docs/scalar-1.87.0.js").as_slice(),
    )
        .into_response()
}
fn read_auth(path: &str) -> std::result::Result<Value, String> {
    // Kubernetes projected Secrets use symlinks and a readable fsGroup. Follow the
    // current projection each request so revocations do not need a rollout.
    let meta = std::fs::metadata(path).map_err(|_| "cannot read auth file")?;
    if !meta.is_file() || meta.len() > LIMIT as u64 {
        return Err("invalid auth file".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if meta.permissions().mode() & 0o027 != 0 {
            return Err("auth file must not be writable by group or accessible to others".into());
        }
    }
    let auth: Value =
        serde_json::from_slice(&std::fs::read(path).map_err(|_| "cannot read auth file")?)
            .map_err(|_| "invalid auth configuration")?;
    let entries = auth["tokens"].as_array().ok_or("auth tokens required")?;
    if entries.is_empty()
        || entries.iter().any(|v| {
            v["sha256"].as_str().map_or(true, |s| {
                s.len() != 64 || !s.bytes().all(|b| b.is_ascii_hexdigit())
            }) || !["reader", "operator"].contains(&v["role"].as_str().unwrap_or(""))
                || !v["subject"].is_string()
        })
    {
        return Err("invalid auth entries".into());
    }
    Ok(auth)
}
#[tokio::main]
async fn main() {
    if let Err(e) = run().await {
        eprintln!("publicedge-api: {e}");
        std::process::exit(1)
    }
}
async fn run() -> std::result::Result<(), String> {
    let f = flags()?;
    let opt = |k: &str| f.get(k).cloned().ok_or_else(|| format!("required {k}"));
    let auth_file = opt("--auth-file")?;
    read_auth(&auth_file)?;
    let kube = opt("--kubernetes-url")?;
    endpoint(&kube)?;
    let ns = opt("--namespace")?;
    let name = opt("--runtime-configmap")?;
    for s in [&ns, &name] {
        if s.is_empty()
            || s.len() > 63
            || !s
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        {
            return Err("invalid namespace/ConfigMap".into());
        }
    }
    let http = kube_tls::Client::new(opt("--kubernetes-ca")?)?;
    let a = App {
        http,
        kube: kube.trim_end_matches('/').into(),
        sa: opt("--serviceaccount-token-file")?,
        resource: format!("/api/v1/namespaces/{ns}/configmaps/{name}"),
        auth_file,
        plans: Arc::new(Mutex::new(BTreeMap::new())),
    };
    let app = Router::new()
        .route(
            "/healthz",
            get(|| async { Json(json!({"status":"alive"})) }),
        )
        .route("/v1/status", get(status))
        .route("/v1/doctor", get(doctor))
        .route("/v1/runtime/export", get(export))
        .route("/v1/plans", post(plan))
        .route("/v1/operations", post(operate))
        .route("/v1/operations/{id}", get(operation))
        .route("/openapi.json", get(openapi))
        .route("/docs", get(docs))
        .route("/docs/", get(docs))
        .route("/docs/assets/scalar-1.87.0.js", get(scalar))
        .layer(DefaultBodyLimit::max(LIMIT))
        .with_state(a);
    product_tls::serve(
        f.get("--listen")
            .map(String::as_str)
            .unwrap_or("127.0.0.1:18080"),
        f.get("--tls-cert").cloned(),
        f.get("--tls-key").cloned(),
        app,
    )
    .await
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn plan_cache_total_bytes_and_expiry_gc() {
        let mut m = BTreeMap::new();
        let e = json!({"public":{"expiresAt":10},"payload":"x".repeat(5*1024*1024)});
        cache_plan(&mut m, "first".into(), e, 0).unwrap();
        let other = json!({"public":{"expiresAt":20},"payload":"y".repeat(4*1024*1024)});
        assert_eq!(
            cache_plan(&mut m, "second".into(), other.clone(), 0)
                .unwrap_err()
                .0,
            StatusCode::TOO_MANY_REQUESTS
        );
        assert_eq!(m.len(), 1);
        cache_plan(&mut m, "second".into(), other, 10).unwrap();
        assert_eq!(m.len(), 1);
        assert!(m.contains_key("second"));
    }
    #[test]
    fn plan_count_bound() {
        let mut m = BTreeMap::new();
        for i in 0..128 {
            cache_plan(&mut m, i.to_string(), json!({"public":{"expiresAt":20}}), 0).unwrap();
        }
        assert_eq!(
            cache_plan(
                &mut m,
                "overflow".into(),
                json!({"public":{"expiresAt":20}}),
                0
            )
            .unwrap_err()
            .0,
            StatusCode::TOO_MANY_REQUESTS
        );
        assert_eq!(m.len(), 128);
    }
    #[test]
    fn receipt_gc_only_expires() {
        let mut v = json!({"old":{"expiresAt":9},"current":{"expiresAt":11}});
        prune_receipts(&mut v, 10);
        assert!(v.get("old").is_none());
        assert!(v.get("current").is_some());
    }
    #[test]
    fn persistence_is_not_consumer_observation() {
        let runtime = json!({"services":{},"model":{},"routes":{}});
        let cm = json!({"data":{"runtime.json":serde_json::to_string(&runtime).unwrap()},"metadata":{"resourceVersion":"41"}});
        let out = render(
            &json!({"operationID":"test","desiredRevision":digest(&runtime)}),
            &cm,
        );
        assert_eq!(out["delivery"]["state"], "persisted");
        assert_eq!(out["delivery"]["resourceRevision"], Value::Null);
        assert_eq!(out["observed"]["revision"], Value::Null);
        assert_eq!(out["verification"]["state"], "not_run");
        assert_eq!(out["status"], "reconciling");
    }
}

#[cfg(all(test, unix))]
mod delivery_auth_tests {
    use super::*;
    use std::os::unix::{fs::symlink, fs::PermissionsExt};
    #[test]
    fn projected_secret_rotation_and_permission_boundaries() {
        let dir =
            std::env::temp_dir().join(format!("publicedge-projection-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("auth.json");
        let link = dir.join("projected-auth");
        let config =
            json!({"tokens":[{"subject":"fixture", "role":"operator", "sha256":"a".repeat(64)}]});
        std::fs::write(&file, config.to_string()).unwrap();
        std::fs::set_permissions(&file, std::fs::Permissions::from_mode(0o440)).unwrap();
        symlink(&file, &link).unwrap();
        assert!(read_auth(link.to_str().unwrap()).is_ok());
        std::fs::set_permissions(&file, std::fs::Permissions::from_mode(0o444)).unwrap();
        assert!(read_auth(link.to_str().unwrap()).is_err());
        std::fs::set_permissions(&file, std::fs::Permissions::from_mode(0o600)).unwrap();
        std::fs::write(&file, b"{\"tokens\":[]}").unwrap();
        assert!(read_auth(link.to_str().unwrap()).is_err());
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
