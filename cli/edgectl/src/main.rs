//! Customer-owned PublicEdge runtime client. kubectl supplies transport and credentials.
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    io::{Read, Write},
    process::{Command, Stdio},
};
const LIMIT: usize = 1024 * 1024;
const SCHEMA: &str = "public-edge.dev/runtime-backup/v1";
const KEYS: &[&str] = &[
    "capacityWeight",
    "localAreaBonus",
    "priorityWeight",
    "latencyDivisorMs",
    "latencyPenaltyCap",
    "localNodeBonus",
];
type Result<T> = std::result::Result<T, String>;
#[derive(Debug)]
struct Args {
    cmd: String,
    pos: Vec<String>,
    opts: BTreeMap<String, String>,
    apply: bool,
}
fn parse(raw: Vec<String>) -> Result<Args> {
    let commands = [
        "status",
        "doctor",
        "service-register",
        "service-delete",
        "service-reset",
        "model-set",
        "model-unset",
        "route-set",
        "route-delete",
        "runtime-export",
        "runtime-restore",
        "runtime-reset",
    ];
    let mut a = Args {
        cmd: String::new(),
        pos: vec![],
        opts: BTreeMap::new(),
        apply: false,
    };
    let mut iter = raw.into_iter();
    while let Some(s) = iter.next() {
        if s == "--apply" {
            if a.apply {
                return Err("duplicate --apply".into());
            }
            a.apply = true;
        } else if s.starts_with("--") {
            let (key, val) = if let Some((k, v)) = s.split_once('=') {
                (k.to_owned(), v.to_owned())
            } else {
                (s, iter.next().ok_or("missing option value")?)
            };
            if val.is_empty() || val.starts_with("--") || a.opts.insert(key, val).is_some() {
                return Err("empty or duplicate option".into());
            }
        } else if a.cmd.is_empty() {
            if !commands.contains(&s.as_str()) {
                return Err("unknown command; see docs/RUST-CLI.md".into());
            }
            a.cmd = s;
        } else {
            a.pos.push(s);
        }
    }
    if a.cmd.is_empty() {
        return Err("command required; see docs/RUST-CLI.md".into());
    }
    let common = [
        "--kubeconfig",
        "--context",
        "--namespace",
        "--configmap",
        "--expected-cluster-uid",
        "--expected-configmap-uid",
        "--expected-resource-version",
    ];
    let specific: &[&str] = match a.cmd.as_str() {
        "service-register" => &[
            "--service",
            "--class",
            "--probe-path",
            "--probe-host",
            "--accepted-statuses",
        ],
        "runtime-reset" => &["--section"],
        "doctor" => &["--max-age-seconds"],
        _ => &[],
    };
    for k in a.opts.keys() {
        if !common.contains(&k.as_str()) && !specific.contains(&k.as_str()) {
            return Err(format!("unknown option {k}"));
        }
    }
    for k in ["--kubeconfig", "--context", "--namespace"] {
        if !a.opts.contains_key(k) {
            return Err(format!("explicit {k} required"));
        }
    }
    let n = a.pos.len();
    let valid = match a.cmd.as_str() {
        "status" | "doctor" | "runtime-export" | "runtime-reset" => n == 0,
        "model-set" => n == 2,
        "route-set" => n >= 2,
        _ => n == 1,
    };
    if !valid {
        return Err("incorrect positional arguments".into());
    }
    if a.apply && matches!(a.cmd.as_str(), "status" | "doctor" | "runtime-export") {
        return Err("read-only command rejects --apply".into());
    }
    if a.apply {
        for k in [
            "--expected-cluster-uid",
            "--expected-configmap-uid",
            "--expected-resource-version",
        ] {
            if !a.opts.contains_key(k) {
                return Err(format!("--apply requires {k}"));
            }
        }
    }
    if !dns_label(a.opt("--namespace", ""))
        || !dns_label(a.opt("--configmap", "public-edge-runtime"))
    {
        return Err("invalid namespace or ConfigMap name".into());
    }
    if a.opt("--context", "").starts_with('-') {
        return Err("invalid context".into());
    }
    Ok(a)
}
impl Args {
    fn opt<'a>(&'a self, k: &str, d: &'a str) -> &'a str {
        self.opts.get(k).map(String::as_str).unwrap_or(d)
    }
}
fn dns_label(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 63
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        && s.as_bytes()[0] != b'-'
        && !s.ends_with('-')
}
fn domain(s: &str) -> Result<String> {
    let s = s.trim_end_matches('.').to_ascii_lowercase();
    if s.len() > 253 || !s.split('.').all(dns_label) {
        return Err("invalid DNS name".into());
    }
    Ok(format!("{s}."))
}
fn text(s: &str) -> bool {
    !s.trim().is_empty() && s.len() <= 4096 && !s.chars().any(char::is_control)
}
fn model(k: &str, v: &Value) -> Result<()> {
    if !KEYS.contains(&k)
        || v.as_u64().is_none()
        || (k == "latencyDivisorMs" && v.as_u64() == Some(0))
    {
        Err(
            "unknown model key or invalid nonnegative integer (latencyDivisorMs must be positive)"
                .into(),
        )
    } else {
        Ok(())
    }
}
fn validate(v: &Value) -> Result<()> {
    let obj = v.as_object().ok_or("runtime must be object")?;
    if obj.len() != 3
        || ["services", "model", "routes"]
            .iter()
            .any(|k| !v[*k].is_object())
    {
        return Err("runtime must contain exactly services/model/routes objects".into());
    }
    for (k, x) in v["model"].as_object().unwrap() {
        model(k, x)?;
    }
    for (name, x) in v["services"].as_object().unwrap() {
        domain(name)?;
        if x.is_null() {
            continue;
        }
        let o = x
            .as_object()
            .ok_or("service must be definition object or null tombstone")?;
        if o.keys().any(|k| {
            ![
                "service",
                "class",
                "probePath",
                "probeHost",
                "acceptedStatuses",
            ]
            .contains(&k.as_str())
        }) {
            return Err("unknown service definition field".into());
        }
        if !x["service"].as_str().is_some_and(text)
            || !x
                .get("class")
                .unwrap_or(&json!("web"))
                .as_str()
                .is_some_and(text)
        {
            return Err("service/class required".into());
        }
        let path = x["probePath"].as_str().unwrap_or("/");
        if !path.starts_with('/') || !text(path) {
            return Err("invalid probe path".into());
        }
        if let Some(host) = x.get("probeHost") {
            domain(host.as_str().ok_or("invalid probe host")?)?;
        }
        if let Some(statuses) = x.get("acceptedStatuses") {
            if !statuses
                .as_array()
                .ok_or("HTTP statuses must be array")?
                .iter()
                .all(|v| v.as_u64().is_some_and(|n| (100..=599).contains(&n)))
            {
                return Err("HTTP status outside100..599".into());
            }
        }
    }
    for (k, p) in v["routes"].as_object().unwrap() {
        if !text(k) || !p.is_array() {
            return Err("routes require nonempty service and path array".into());
        }
    }
    if serde_json::to_vec(v).map_err(|e| e.to_string())?.len() > LIMIT {
        return Err("runtime exceeds1MiB".into());
    }
    Ok(())
}
fn intent(a: &Args) -> Result<Option<Value>> {
    match a.cmd.as_str() {
        "service-register" | "service-delete" | "service-reset" => {
            domain(&a.pos[0])?;
            if a.cmd == "service-register" {
                let mut d = json!({"service":a.opt("--service",""),"class":a.opt("--class","web"),"probePath":a.opt("--probe-path","/")});
                if a.opts.contains_key("--probe-host") {
                    d["probeHost"] =
                        json!(domain(a.opt("--probe-host", ""))?.trim_end_matches('.'));
                }
                if a.opts.contains_key("--accepted-statuses") {
                    let statuses = a
                        .opt("--accepted-statuses", "")
                        .split(',')
                        .map(|s| {
                            s.parse::<u64>()
                                .map_err(|_| "invalid HTTP code".to_string())
                        })
                        .collect::<Result<Vec<_>>>()?;
                    d["acceptedStatuses"] = json!(statuses);
                }
                let tmp = json!({"services":{a.pos[0].clone():d.clone()},"model":{},"routes":{}});
                validate(&tmp)?;
                return Ok(Some(d));
            }
        }
        "model-set" => {
            let v =
                serde_json::from_str::<Value>(&a.pos[1]).map_err(|_| "model requires integer")?;
            model(&a.pos[0], &v)?;
            return Ok(Some(v));
        }
        "model-unset" => {
            if !KEYS.contains(&a.pos[0].as_str()) {
                return Err("unknown model key".into());
            }
        }
        "route-set" => {
            if !text(&a.pos[0]) {
                return Err("empty service".into());
            }
            let paths = a.pos[1..]
                .iter()
                .map(|s| Ok(serde_json::from_str::<Value>(s).unwrap_or_else(|_| json!(s))))
                .collect::<Result<Vec<_>>>()?;
            return Ok(Some(json!(paths)));
        }
        "route-delete" => {
            if !text(&a.pos[0]) {
                return Err("empty service".into());
            }
        }
        "runtime-reset" => {
            if !["services", "model", "routes", "all"].contains(&a.opt("--section", "")) {
                return Err("--section services/model/routes/all required".into());
            }
        }
        "doctor" => {
            let n = a
                .opt("--max-age-seconds", "90")
                .parse::<u64>()
                .map_err(|_| "invalid max age")?;
            if !(1..=3600).contains(&n) {
                return Err("max age must be1..3600".into());
            }
        }
        "runtime-restore" => {
            return Ok(Some(read_backup(&a.pos[0])?));
        }
        _ => {}
    }
    Ok(None)
}
fn read_backup(path: &str) -> Result<Value> {
    if path == "-" {
        return Err("restore requires a private regular file, not stdin".into());
    }
    let meta = fs::symlink_metadata(path).map_err(|e| e.to_string())?;
    if !meta.is_file() || meta.len() > LIMIT as u64 {
        return Err("backup must be regular file <=1MiB".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if meta.permissions().mode() & 0o077 != 0 {
            return Err("backup file must have private permissions0600".into());
        }
    }
    let mut b = Vec::new();
    fs::File::open(path)
        .map_err(|e| e.to_string())?
        .take((LIMIT + 1) as u64)
        .read_to_end(&mut b)
        .map_err(|e| e.to_string())?;
    if b.len() > LIMIT {
        return Err("backup exceeds1MiB".into());
    }
    let v: Value = serde_json::from_slice(&b).map_err(|e| e.to_string())?;
    if v["schemaVersion"] != SCHEMA {
        return Err("unsupported backup schema".into());
    }
    validate(&v["runtime"])?;
    Ok(v)
}
struct Kube<'a>(&'a Args);
impl Kube<'_> {
    fn run(&self, tail: &[&str], input: Option<&[u8]>) -> Result<Value> {
        let a = self.0;
        let mut cmd = Command::new("kubectl");
        cmd.args([
            format!("--kubeconfig={}", a.opt("--kubeconfig", "")),
            format!("--context={}", a.opt("--context", "")),
            format!("--namespace={}", a.opt("--namespace", "")),
            "--request-timeout=20s".into(),
        ]);
        cmd.args(tail)
            .stdin(if input.is_some() {
                Stdio::piped()
            } else {
                Stdio::null()
            })
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            cmd.process_group(0);
        }
        let mut child = cmd.spawn().map_err(|e| format!("kubectl: {e}"))?;
        let writer = input.map(|b| {
            let bytes = b.to_vec();
            let mut stdin = child.stdin.take().unwrap();
            std::thread::spawn(move || stdin.write_all(&bytes))
        });
        let stdout = child.stdout.take().unwrap();
        let stderr = child.stderr.take().unwrap();
        let output = std::thread::spawn(move || {
            let mut v = Vec::new();
            stdout
                .take(16 * 1024 * 1024 + 1)
                .read_to_end(&mut v)
                .map(|_| v)
        });
        let errors = std::thread::spawn(move || {
            let mut v = Vec::new();
            stderr.take(65537).read_to_end(&mut v).map(|_| v)
        });
        let start = std::time::Instant::now();
        let mut exited = None;
        let status = loop {
            if exited.is_none() {
                exited = child.try_wait().map_err(|e| e.to_string())?;
            }
            if exited.is_some()
                && output.is_finished()
                && errors.is_finished()
                && writer.as_ref().map_or(true, |w| w.is_finished())
            {
                break exited.unwrap();
            }
            if start.elapsed() > std::time::Duration::from_secs(30) {
                #[cfg(unix)]
                {
                    extern "C" {
                        fn kill(pid: i32, sig: i32) -> i32;
                    }
                    unsafe {
                        kill(-(child.id() as i32), 9);
                    }
                }
                let _ = child.kill();
                let _ = child.wait();
                return Err("kubectl exceeded hard30second timeout; state unconfirmed".into());
            }
            std::thread::sleep(std::time::Duration::from_millis(25));
        };
        if let Some(w) = writer {
            w.join()
                .map_err(|_| "kubectl input thread failed")?
                .map_err(|_| "kubectl input failed")?;
        }
        let stdout = output
            .join()
            .map_err(|_| "kubectl output thread failed")?
            .map_err(|_| "kubectl output failed")?;
        let stderr = errors
            .join()
            .map_err(|_| "kubectl error thread failed")?
            .map_err(|_| "kubectl stderr failed")?;
        if stdout.len() > 16 * 1024 * 1024 || stderr.len() > 65536 {
            return Err("kubectl output exceeds bound".into());
        }
        if !status.success() {
            let err = String::from_utf8_lossy(&stderr);
            let category = if err.contains("(NotFound)") || err.contains("404 Not Found") {
                "NotFound"
            } else if err.contains("(Forbidden)") {
                "Forbidden"
            } else if err.contains("(Unauthorized)") {
                "Unauthorized"
            } else if err.contains("(Conflict)") || err.contains("object has been modified") {
                "Conflict"
            } else {
                "transport, API, or credential-provider failure (details withheld)"
            };
            return Err(format!("kubectl failed: {category}"));
        }
        serde_json::from_slice(&stdout).map_err(|e| format!("invalid kubectl JSON: {e}"))
    }
    fn cm(&self) -> Result<Value> {
        self.run(
            &[
                "get",
                "configmap",
                self.0.opt("--configmap", "public-edge-runtime"),
                "-o",
                "json",
            ],
            None,
        )
    }
    fn cluster(&self) -> Result<String> {
        let v = self.run(
            &[
                "get",
                "service",
                "kubernetes",
                "--namespace=default",
                "-o",
                "json",
            ],
            None,
        )?;
        v["metadata"]["uid"]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(String::from)
            .ok_or("missing cluster UID".into())
    }
    fn optional(&self, path: &str) -> Result<Value> {
        match self.run(&["get", "--raw", path], None) {
            Ok(v) => Ok(v),
            Err(e) if e == "kubectl failed: NotFound" => Ok(json!({"items":[],"unavailable":true})),
            Err(e) => Err(e),
        }
    }
}
fn target(a: &Args, cm: &Value, cluster: &str) -> Result<Value> {
    let m = &cm["metadata"];
    for k in ["uid", "resourceVersion"] {
        if m[k].as_str().unwrap_or("").is_empty() {
            return Err(format!("missing ConfigMap {k}"));
        }
    }
    Ok(
        json!({"namespace":a.opt("--namespace",""),"configMap":a.opt("--configmap","public-edge-runtime"),"uid":m["uid"],"resourceVersion":m["resourceVersion"],"clusterUID":cluster}),
    )
}
fn runtime(cm: &Value) -> Result<Value> {
    serde_json::from_str(
        cm["data"]["runtime.json"]
            .as_str()
            .ok_or("missing runtime.json")?,
    )
    .map_err(|e| format!("invalid runtime.json; restore a validated backup: {e}"))
}
fn check_identity(a: &Args, t: &Value) -> Result<()> {
    for (flag, key) in [
        ("--expected-cluster-uid", "clusterUID"),
        ("--expected-configmap-uid", "uid"),
        ("--expected-resource-version", "resourceVersion"),
    ] {
        if let Some(want) = a.opts.get(flag) {
            if t[key].as_str() != Some(want) {
                return Err(format!("{flag} does not match live target; no mutation"));
            }
        }
    }
    Ok(())
}
// Parse RFC3339 observation timestamps without a runtime or date subprocess.
fn timestamp(s: &str) -> Option<f64> {
    let b = s.as_bytes();
    if b.len() < 20
        || b[4] != b'-'
        || b[7] != b'-'
        || b[10] != b'T'
        || b[13] != b':'
        || b[16] != b':'
    {
        return None;
    }
    let num = |r: std::ops::Range<usize>| s.get(r)?.parse::<i64>().ok();
    let (mut y, m, d, h, min, sec) = (
        num(0..4)?,
        num(5..7)?,
        num(8..10)?,
        num(11..13)?,
        num(14..16)?,
        num(17..19)?,
    );
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) || h > 23 || min > 59 || sec > 60 {
        return None;
    }
    let rest = &s[19..];
    let (frac, zone) = if let Some(r) = rest.strip_prefix('.') {
        let end = r.find(|c: char| !c.is_ascii_digit())?;
        let fraction = format!("0.{}", &r[..end]).parse::<f64>().ok()?;
        (fraction, &r[end..])
    } else {
        (0.0, rest)
    };
    let offset = if zone == "Z" {
        0
    } else {
        if zone.len() != 6
            || !matches!(zone.as_bytes()[0], b'+' | b'-')
            || zone.as_bytes()[3] != b':'
        {
            return None;
        }
        let zh = zone[1..3].parse::<i64>().ok()?;
        let zm = zone[4..6].parse::<i64>().ok()?;
        if zh > 23 || zm > 59 {
            return None;
        }
        (zh * 3600 + zm * 60) * if zone.starts_with('-') { -1 } else { 1 }
    };
    y -= if m <= 2 { 1 } else { 0 };
    let era = y.div_euclid(400);
    let yo = y - era * 400;
    let mp = m + if m > 2 { -3 } else { 9 };
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yo * 365 + yo / 4 - yo / 100 + doy;
    Some(((era * 146097 + doe - 719468) * 86400 + h * 3600 + min * 60 + sec - offset) as f64 + frac)
}
fn diagnose(edges: &Value, max: u64) -> Value {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);
    let observations=edges.as_array().unwrap_or(&vec![]).iter().map(|edge|{
 let status=&edge["status"];let age=status["observedAt"].as_str().and_then(timestamp).map(|t|now-t);
 let state=match age {None=>"Missing",Some(a) if a < -5.0=>"ClockSkew",Some(a) if a>max as f64=>"Stale",_=>"Fresh"};
 json!({"edge":edge["metadata"]["name"],"observation":state,"ageSeconds":age,"transport":status["protocolProbes"],"gatewayReachable":status["gatewayPath"]["reachable"],"services":status["services"]})
 }).collect::<Vec<_>>();
    json!({"mutation":false,"maxAgeSeconds":max,"observations":observations})
}
fn execute(a: &Args) -> Result<Value> {
    let supplied = intent(a)?; // Reject all malformed intent and backup files before any API request.
    let k = Kube(a);
    let cluster = k.cluster()?;
    let cm = k.cm()?;
    let t = target(a, &cm, &cluster)?;
    check_identity(a, &t)?;
    if a.cmd == "runtime-export" {
        let doc = runtime(&cm)?;
        validate(&doc)?;
        return Ok(json!({"schemaVersion":SCHEMA,"target":t,"runtime":doc}));
    }
    if a.cmd == "status" || a.cmd == "doctor" {
        let r = runtime(&cm)?;
        let edges = k.optional("/apis/networking.re8ch.com/v1alpha1/publicedges")?;
        let gateways = k.optional("/apis/gateway.networking.k8s.io/v1/gateways")?;
        let mut out = json!({"target":t,"runtime":r,"edges":edges["items"],"gateways":gateways["items"],"unavailableResources":[]});
        for (name, obj) in [("publicedges", &edges), ("gateways", &gateways)] {
            if obj["unavailable"] == true {
                out["unavailableResources"]
                    .as_array_mut()
                    .unwrap()
                    .push(json!(name));
            }
        }
        if a.cmd == "doctor" {
            out["diagnostics"] = diagnose(
                &edges["items"],
                a.opt("--max-age-seconds", "90").parse::<u64>().unwrap(),
            );
        }
        return Ok(out);
    }
    let mut desired = if a.cmd == "runtime-restore" {
        let backup = supplied.as_ref().unwrap();
        for key in ["namespace", "configMap", "uid", "clusterUID"] {
            if backup["target"][key] != t[key] {
                return Err(format!("backup target {key} mismatch"));
            }
        }
        backup["runtime"].clone()
    } else {
        runtime(&cm)?
    };
    validate(&desired)?;
    match a.cmd.as_str() {
        "service-register" => {
            desired["services"][domain(&a.pos[0])?] = supplied.unwrap();
        }
        "service-delete" => {
            desired["services"][domain(&a.pos[0])?] = Value::Null;
        }
        "service-reset" => {
            desired["services"]
                .as_object_mut()
                .unwrap()
                .remove(&domain(&a.pos[0])?);
        }
        "model-set" => {
            desired["model"][&a.pos[0]] = supplied.unwrap();
        }
        "model-unset" => {
            desired["model"].as_object_mut().unwrap().remove(&a.pos[0]);
        }
        "route-set" => {
            desired["routes"][&a.pos[0]] = supplied.unwrap();
        }
        "route-delete" => {
            desired["routes"].as_object_mut().unwrap().remove(&a.pos[0]);
        }
        "runtime-reset" => {
            for section in ["services", "model", "routes"] {
                if a.opt("--section", "") == "all" || a.opt("--section", "") == section {
                    desired[section] = json!({});
                }
            }
        }
        _ => {}
    }
    validate(&desired)?;
    let patch = json!({"metadata":{"uid":t["uid"],"resourceVersion":t["resourceVersion"]},"data":{"runtime.json":serde_json::to_string(&desired).map_err(|e|e.to_string())?}});
    let bytes = serde_json::to_vec(&patch).map_err(|e| e.to_string())?;
    let mut args = vec![
        "patch",
        "configmap",
        a.opt("--configmap", "public-edge-runtime"),
        "--type=merge",
        "--patch-file=/dev/stdin",
        "-o",
        "json",
    ];
    if !a.apply {
        args.push("--dry-run=server");
    }
    let result = k.run(&args, Some(&bytes))?;
    if result["metadata"]["uid"] != t["uid"] || runtime(&result)? != desired {
        return Err("patch response differs from intended runtime".into());
    }
    let after = k.cm()?;
    if after["metadata"]["uid"] != t["uid"] {
        return Err("ConfigMap identity changed during operation".into());
    }
    if a.apply && runtime(&after)? != desired {
        return Err("applied runtime readback differs; functional state unconfirmed".into());
    }
    if !a.apply
        && (after["metadata"]["resourceVersion"] != t["resourceVersion"]
            || after["data"] != cm["data"])
    {
        return Err("live runtime changed concurrently during preview; refresh preview".into());
    }
    Ok(
        json!({"delivery":if a.apply{"applied"}else{"server-dry-run"},"target":t,"afterTarget":target(a,&after,&cluster)?,"desiredRuntime":desired,"functionalVerification":"unverified"}),
    )
}
fn main() {
    let raw: Vec<String> = std::env::args().skip(1).collect();
    if raw == ["--version"] || raw == ["-V"] {
        println!(
            "edgectl {} Rust source={}",
            env!("CARGO_PKG_VERSION"),
            option_env!("EDGECTL_SOURCE_COMMIT").unwrap_or("development")
        );
        return;
    }
    if raw.iter().any(|s| s == "--help" || s == "-h") {
        println!("edgectl: native Rust PublicEdge runtime client. Commands: status doctor service-register service-delete service-reset model-set model-unset route-set route-delete runtime-export runtime-restore runtime-reset. See docs/RUST-CLI.md. Explicit --kubeconfig --context --namespace required. Writes default to server dry-run. --apply requires --expected-cluster-uid --expected-configmap-uid --expected-resource-version.");
        return;
    }
    match parse(raw).and_then(|a| execute(&a)) {
        Ok(v) => println!("{}", serde_json::to_string_pretty(&v).unwrap()),
        Err(e) => {
            eprintln!("edgectl: {e}");
            std::process::exit(1)
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn args(command: &[&str]) -> Result<Args> {
        let mut v = vec![
            "--kubeconfig",
            "/tmp/owned",
            "--context",
            "test",
            "--namespace",
            "public-edge-system",
        ];
        v.extend_from_slice(command);
        parse(v.iter().map(|s| s.to_string()).collect())
    }
    #[test]
    fn reject_before_transport() {
        for c in [
            vec!["model-set", "latencyDivisorMs", "0"],
            vec!["service-delete", "bad/name"],
            vec!["model-set", "capacityWeight", "-1"],
            vec!["service-register", "ok.example", "--service", ""],
            vec!["runtime-reset", "--section", "wrong"],
        ] {
            assert!(args(&c).and_then(|a| intent(&a)).is_err(), "{c:?}");
        }
    }
    #[test]
    fn all_apply_requires_three_preconditions() {
        assert!(args(&["model-set", "capacityWeight", "2", "--apply"]).is_err());
        assert!(args(&["status", "--apply"]).is_err());
    }
    #[test]
    fn model_and_tombstone_schema() {
        let d = json!({"services":{"test.example.":null},"model":{"latencyDivisorMs":1},"routes":{"test":[]}});
        assert!(validate(&d).is_ok());
        assert!(validate(&json!({"services":{},"model":{"bad":1},"routes":{}})).is_err());
    }
    #[test]
    fn timestamps() {
        assert_eq!(timestamp("1970-01-01T00:00:00Z"), Some(0.0));
        assert_eq!(timestamp("1970-01-01T01:00:00+01:00"), Some(0.0));
        assert_eq!(timestamp("2026-12-05T13:00:00Z"), Some(1796475600.0));
    }
    #[test]
    fn uid_and_rv_must_match() {
        let a = args(&[
            "model-set",
            "capacityWeight",
            "2",
            "--expected-resource-version",
            "old",
        ])
        .unwrap();
        assert!(check_identity(&a, &json!({"resourceVersion":"new"})).is_err());
    }
}
