use publicedge_management::*;
use serde_json::{json, Value};
use std::collections::BTreeMap;
#[tokio::main]
async fn main() {
    if let Err(e) = run().await {
        eprintln!("edgectl-http: {e}");
        std::process::exit(1)
    }
}
async fn call(
    c: &reqwest::Client,
    endpoint: &str,
    token: &str,
    path: &str,
    body: Option<Value>,
    headers: Vec<(&str, String)>,
) -> Result<Value, String> {
    let mut r = if body.is_some() {
        c.post(format!("{endpoint}{path}"))
    } else {
        c.get(format!("{endpoint}{path}"))
    };
    r = r.bearer_auth(token);
    for (k, v) in headers {
        r = r.header(k, v);
    }
    if let Some(v) = body {
        r = r.json(&v);
    }
    let mut reply = r
        .send()
        .await
        .map_err(|_| "product API transport failure")?;
    let status = reply.status();
    let mut b = Vec::new();
    while let Some(chunk) = reply
        .chunk()
        .await
        .map_err(|_| "product API read failure")?
    {
        if b.len() + chunk.len() > 2 * LIMIT {
            return Err("product API payload too large".into());
        }
        b.extend_from_slice(&chunk);
    }
    let v: Value = serde_json::from_slice(&b).map_err(|_| "product API did not return JSON")?;
    if !status.is_success() {
        let code = v["error"]["code"]
            .as_str()
            .filter(|s| s.len() < 128 && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_'))
            .unwrap_or("request_failed");
        return Err(format!("product API HTTP{} {code}", status.as_u16()));
    }
    Ok(v)
}
async fn run() -> Result<(), String> {
    let mut opts = BTreeMap::<String, String>::new();
    let mut pos = vec![];
    let mut raw = std::env::args().skip(1);
    while let Some(s) = raw.next() {
        if s == "--help" || s == "-h" {
            println!("edgectl-http native Rust HTTP client. --endpoint HTTPS_URL --token-file PRIVATE_FILE (or --profile PRIVATE_JSON). Commands: status doctor runtime-export service-register DOMAIN --definition-file JSON service-delete DOMAIN service-reset DOMAIN model-set KEY INTEGER model-unset KEY route-set SERVICE JSON... route-delete SERVICE runtime-reset SECTION runtime-restore PRIVATE_BACKUP apply --plan-file PRIVATE_PLAN --plan-digest SHA --if-match ETAG --idempotency-key KEY operation ID. Writes produce reviewed plans; only apply commits.");
            return Ok(());
        }
        if s == "--version" {
            println!(
                "edgectl-http {} Rust source={}",
                env!("CARGO_PKG_VERSION"),
                option_env!("PUBLICEDGE_API_SOURCE_COMMIT").unwrap_or("development")
            );
            return Ok(());
        }
        if s.starts_with("--") {
            let (k, v) = if let Some((k, v)) = s.split_once('=') {
                (k.into(), v.into())
            } else {
                (s, raw.next().ok_or("missing flag value")?)
            };
            if opts.insert(k, v).is_some() {
                return Err("duplicate flag".into());
            }
        } else {
            pos.push(s);
        }
    }
    for k in opts.keys() {
        if ![
            "--endpoint",
            "--token-file",
            "--profile",
            "--ca-file",
            "--definition-file",
            "--plan-file",
            "--plan-digest",
            "--if-match",
            "--idempotency-key",
        ]
        .contains(&k.as_str())
        {
            return Err(format!("unknown option {k}"));
        }
    }
    if let Some(path) = opts.get("--profile") {
        let p: Value =
            serde_json::from_slice(&private_file(path)?).map_err(|_| "invalid profile JSON")?;
        let o = p.as_object().ok_or("profile must be object")?;
        if o.keys()
            .any(|k| !["endpoint", "tokenFile", "caFile"].contains(&k.as_str()))
        {
            return Err("unknown profile fields".into());
        }
        for (key, flag) in [
            ("endpoint", "--endpoint"),
            ("tokenFile", "--token-file"),
            ("caFile", "--ca-file"),
        ] {
            if !opts.contains_key(flag) {
                if let Some(v) = p[key].as_str() {
                    opts.insert(flag.into(), v.into());
                }
            }
        }
    }
    let ep = opts
        .get("--endpoint")
        .ok_or("--endpoint or --profile required")?
        .trim_end_matches('/')
        .to_string();
    endpoint(&ep)?;
    let command = pos.first().ok_or("command required")?;
    let n = pos.len();
    let empty = json!({"services":{},"model":{},"routes":{}});
    let intent = match command.as_str() {
        "status" | "doctor" | "runtime-export" if n == 1 => None,
        "operation" if n == 2 => None,
        "apply" if n == 1 => None,
        "model-set" if n == 3 => Some((
            "model.set",
            json!({"key":pos[1],"value":serde_json::from_str::<Value>(&pos[2]).map_err(|_|"integer model value required")?}),
        )),
        "model-unset" if n == 2 => Some(("model.unset", json!({"key":pos[1]}))),
        "service-delete" if n == 2 => Some(("service.delete", json!({"domain":pos[1]}))),
        "service-reset" if n == 2 => Some(("service.reset", json!({"domain":pos[1]}))),
        "service-register" if n == 2 => {
            let path = opts
                .get("--definition-file")
                .ok_or("--definition-file required")?;
            let definition: Value = serde_json::from_slice(&private_file(path)?)
                .map_err(|_| "invalid definition JSON")?;
            Some((
                "service.register",
                json!({"domain":pos[1],"definition":definition}),
            ))
        }
        "route-set" if n >= 3 => Some((
            "route.set",
            json!({"service":pos[1],"paths":pos[2..].iter().map(|s|serde_json::from_str::<Value>(s).unwrap_or_else(|_|json!(s))).collect::<Vec<_>>()}),
        )),
        "route-delete" if n == 2 => Some(("route.delete", json!({"service":pos[1]}))),
        "runtime-reset" if n == 2 => Some(("runtime.reset", json!({"section":pos[1]}))),
        "runtime-restore" if n == 2 => {
            let backup: Value = serde_json::from_slice(&private_file(&pos[1])?)
                .map_err(|_| "invalid backup JSON")?;
            if backup["schemaVersion"] != "public-edge.dev/api-runtime-backup/v1" {
                return Err("unsupported backup schema".into());
            }
            Some(("runtime.restore", json!({"backup":backup})))
        }
        _ => return Err("unknown command or invalid arguments; use --help".into()),
    };
    if let Some((action, parameters)) = &intent {
        desired(&empty, action, parameters)?;
    }
    let mut builder = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(30));
    if let Some(ca) = opts.get("--ca-file") {
        builder = builder.add_root_certificate(
            reqwest::Certificate::from_pem(&std::fs::read(ca).map_err(|_| "cannot read CA")?)
                .map_err(|_| "invalid CA")?,
        );
    }
    let c = builder
        .build()
        .map_err(|_| "cannot initialize HTTP client")?;
    let token = String::from_utf8(private_file(
        opts.get("--token-file").ok_or("--token-file required")?,
    )?)
    .map_err(|_| "invalid token file")?;
    let token = token.trim();
    if token.is_empty() || token.len() > 4096 {
        return Err("invalid token file".into());
    }
    let value = if let Some((action, parameters)) = intent {
        let status = call(
            &c,
            &ep,
            token,
            if command == "runtime-restore" {
                "/v1/doctor"
            } else {
                "/v1/status"
            },
            None,
            vec![],
        )
        .await?;
        if command == "runtime-restore" {
            let b: Value =
                serde_json::from_slice(&private_file(&pos[1])?).map_err(|_| "invalid backup")?;
            if b["target"]["uid"] != status["target"]["uid"] {
                return Err("backup targets another product runtime".into());
            }
        }
        call(
            &c,
            &ep,
            token,
            "/v1/plans",
            Some(json!({"action":action,"target":status["target"],"parameters":parameters})),
            vec![],
        )
        .await?
    } else if command == "apply" {
        let plan: Value = serde_json::from_slice(&private_file(
            opts.get("--plan-file").ok_or("--plan-file required")?,
        )?)
        .map_err(|_| "invalid plan file")?;
        let pd = opts
            .get("--plan-digest")
            .ok_or("explicit --plan-digest required")?;
        let etag = opts
            .get("--if-match")
            .ok_or("explicit --if-match required")?;
        let key = opts
            .get("--idempotency-key")
            .ok_or("--idempotency-key required")?;
        if plan["planDigest"].as_str() != Some(pd) || plan["etag"].as_str() != Some(etag) {
            return Err("reviewed plan digest or ETag differs".into());
        }
        call(
            &c,
            &ep,
            token,
            "/v1/operations",
            Some(json!({"planID":plan["planID"],"planDigest":pd})),
            vec![("if-match", etag.clone()), ("idempotency-key", key.clone())],
        )
        .await?
    } else {
        let path = match command.as_str() {
            "status" => "/v1/status".into(),
            "doctor" => "/v1/doctor".into(),
            "runtime-export" => "/v1/runtime/export".into(),
            "operation" => {
                if pos[1].len() != 64 || !pos[1].bytes().all(|b| b.is_ascii_hexdigit()) {
                    return Err("invalid operation ID".into());
                }
                format!("/v1/operations/{}", pos[1])
            }
            _ => unreachable!(),
        };
        call(&c, &ep, token, &path, None, vec![]).await?
    };
    println!("{}", serde_json::to_string_pretty(&value).unwrap());
    Ok(())
}
