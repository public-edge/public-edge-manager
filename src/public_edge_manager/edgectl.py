#!/usr/bin/env python3
"""Cluster-local operator CLI for PublicEdge runtime intent and status."""

import argparse
import datetime
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request


SA = "/var/run/secrets/kubernetes.io/serviceaccount"
NAMESPACE = os.getenv("POD_NAMESPACE", "regional-routing")
CONFIGMAP = os.getenv("RUNTIME_CONFIGMAP", "public-edge-runtime")
API_GROUP = os.getenv("API_GROUP", "networking.re8ch.com")
GATEWAY_NAMESPACE = os.getenv("GATEWAY_NAMESPACE", "")


def api(path, method="GET", payload=None):
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    port = os.getenv("KUBERNETES_SERVICE_PORT_HTTPS", "443")
    with open(f"{SA}/token", encoding="utf-8") as stream:
        token = stream.read().strip()
    request = urllib.request.Request(
        f"https://{host}:{port}{path}", method=method,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/merge-patch+json"},
    )
    context = ssl.create_default_context(cafile=f"{SA}/ca.crt")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, context=context, timeout=10) as response:
                return {} if response.status == 204 else json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == 3:
                raise
            time.sleep(min(3, int(exc.headers.get("Retry-After", "1"))))


def load_runtime():
    obj = api(f"/api/v1/namespaces/{NAMESPACE}/configmaps/{CONFIGMAP}")
    return obj, json.loads(obj.get("data", {}).get("runtime.json", "{}"))


def save_runtime(obj, document):
    payload = {"metadata": {"resourceVersion": obj["metadata"]["resourceVersion"]},
               "data": {"runtime.json": json.dumps(document, sort_keys=True, separators=(",", ":"))}}
    if obj["metadata"].get("uid"):
        payload["metadata"]["uid"] = obj["metadata"]["uid"]
    api(f"/api/v1/namespaces/{NAMESPACE}/configmaps/{CONFIGMAP}", "PATCH", payload)


def json_value(value):
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


MODEL_KEYS = {"capacityWeight", "localAreaBonus", "priorityWeight", "latencyDivisorMs", "latencyPenaltyCap", "localNodeBonus"}


def dns_name(value):
    if not isinstance(value, str):
        raise ValueError("expected a valid DNS hostname")
    name = value.rstrip(".").lower()
    if len(name) > 253 or not name or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in name.split(".")):
        raise ValueError("expected a valid DNS hostname")
    return name


def validate(args):
    """Reject invalid operational intent before fetching or changing cluster state."""
    if args.command in ("service-register", "service-delete", "service-reset"):
        dns_name(args.domain)
    if args.command == "service-register":
        if not args.service.strip() or not args.service_class.strip():
            raise ValueError("service and class must not be empty")
        if not args.probe_path.startswith("/") or any(c in args.probe_path for c in "\r\n"):
            raise ValueError("probe path must start with / and contain no line breaks")
        if args.probe_host:
            dns_name(args.probe_host)
        if args.accepted_statuses:
            try:
                statuses = [int(value) for value in args.accepted_statuses.split(",")]
            except ValueError as exc:
                raise ValueError("accepted statuses must be comma-separated HTTP codes") from exc
            if any(value < 100 or value > 599 for value in statuses):
                raise ValueError("accepted statuses must be HTTP codes from 100 to 599")
    if args.command in ("model-set", "model-unset"):
        if args.key not in MODEL_KEYS:
            raise ValueError("unknown runtime model key")
        if args.command == "model-set":
            value = json_value(args.value)
            if type(value) is not int or value < 0 or (args.key == "latencyDivisorMs" and value == 0):
                raise ValueError("runtime model value must be a nonnegative integer (latencyDivisorMs must be positive)")


def mutate(args):
    validate(args)
    obj, document = load_runtime()
    document.setdefault("services", {})
    document.setdefault("model", {})
    document.setdefault("routes", {})
    if args.command == "service-register":
        definition = {"service": args.service, "class": args.service_class, "probePath": args.probe_path}
        if args.probe_host:
            definition["probeHost"] = args.probe_host.rstrip(".").lower()
        if args.accepted_statuses:
            definition["acceptedStatuses"] = [int(value) for value in args.accepted_statuses.split(",")]
        document["services"][f"{args.domain.rstrip('.').lower()}."] = definition
    elif args.command == "service-delete":
        document["services"][f"{args.domain.rstrip('.').lower()}."] = None
    elif args.command == "service-reset":
        document["services"].pop(f"{args.domain.rstrip('.').lower()}.", None)
    elif args.command == "model-set":
        document["model"][args.key] = json_value(args.value)
    elif args.command == "model-unset":
        document["model"].pop(args.key, None)
    elif args.command == "route-set":
        document["routes"][args.service] = [json_value(value) for value in args.paths]
    elif args.command == "route-delete":
        document["routes"].pop(args.service, None)
    save_runtime(obj, document)
    print(json.dumps(document, indent=2, sort_keys=True))


def target(obj):
    metadata = obj.get("metadata", {})
    return {"namespace": NAMESPACE, "configMap": CONFIGMAP,
            "uid": metadata.get("uid"), "resourceVersion": metadata.get("resourceVersion")}


def status_document():
    obj, runtime = load_runtime()
    edges = api(f"/apis/{API_GROUP}/v1alpha1/publicedges").get("items", [])
    gateway_path = "/apis/gateway.networking.k8s.io/v1/gateways"
    if GATEWAY_NAMESPACE:
        gateway_path = f"/apis/gateway.networking.k8s.io/v1/namespaces/{GATEWAY_NAMESPACE}/gateways"
    unavailable = []
    try:
        gateways = api(gateway_path).get("items", [])
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        gateways = []
        unavailable.append("gateway.networking.k8s.io/v1/gateways")
    output = {
        "target": target(obj),
        "runtime": runtime,
        "unavailableResources": unavailable,
        "edges": [{"name": item["metadata"]["name"], "spec": item.get("spec", {}),
                   "status": item.get("status", {})} for item in edges],
        "gateways": [{"namespace": item["metadata"]["namespace"], "name": item["metadata"]["name"],
                      "addresses": item.get("status", {}).get("addresses", []),
                      "conditions": item.get("status", {}).get("conditions", [])} for item in gateways
                     if item.get("metadata", {}).get("labels", {}).get("networking.re8ch.com/public-edge-gateway") == "true"],
    }
    return output


def status(_args):
    print(json.dumps(status_document(), indent=2, sort_keys=True))


def doctor(args):
    if not 1 <= args.max_age_seconds <= 3600:
        raise ValueError("max-age-seconds must be between 1 and 3600")
    output = status_document()
    diagnostics = []
    for edge in output["edges"]:
        observed = edge["status"].get("observedAt")
        age = None
        try:
            date = datetime.datetime.fromisoformat(observed.replace("Z", "+00:00"))
            if date.tzinfo is not None:
                age = time.time() - date.timestamp()
        except (AttributeError, ValueError, TypeError):
            pass
        observation = "Missing" if age is None else ("ClockSkew" if age < -5 else ("Stale" if age > args.max_age_seconds else "Fresh"))
        diagnostics.append({"edge": edge["name"], "observation": observation,
                            "ageSeconds": None if age is None else round(age, 2),
                            "transport": edge["status"].get("protocolProbes", {}),
                            "gatewayReachable": edge["status"].get("gatewayPath", {}).get("reachable"),
                            "services": edge["status"].get("services", {})})
    output["diagnostics"] = {"maxAgeSeconds": args.max_age_seconds,
                             "observations": diagnostics, "mutation": False}
    print(json.dumps(output, indent=2, sort_keys=True))


BACKUP_SCHEMA = "public-edge.dev/runtime-backup/v1"


def validate_document(document):
    if not isinstance(document, dict) or set(document) != {"services", "model", "routes"}:
        raise ValueError("backup runtime must contain exactly services, model and routes")
    if any(not isinstance(value, dict) for value in document.values()):
        raise ValueError("runtime sections must be objects")
    json.dumps(document, allow_nan=False)
    for key, value in document["model"].items():
        validate(argparse.Namespace(command="model-set", key=key, value=json.dumps(value)))
    for domain, definition in document["services"].items():
        dns_name(domain)
        if definition is None:
            continue
        allowed = {"service", "class", "probePath", "probeHost", "acceptedStatuses"}
        if not isinstance(definition, dict) or set(definition) - allowed:
            raise ValueError("unknown service backup fields")
        if any(not isinstance(definition.get(key, default), str) for key, default in (("service", ""), ("class", "web"), ("probePath", "/"), ("probeHost", ""))):
            raise ValueError("service backup fields must be strings")
        statuses = definition.get("acceptedStatuses", [])
        if not isinstance(statuses, list) or any(type(value) is not int for value in statuses):
            raise ValueError("acceptedStatuses must contain integer HTTP codes")
        validate(argparse.Namespace(command="service-register", domain=domain,
                 service=definition.get("service", ""), service_class=definition.get("class", "web"),
                 probe_path=definition.get("probePath", "/"), probe_host=definition.get("probeHost", ""),
                 accepted_statuses=",".join(str(value) for value in statuses)))
    for service, paths in document["routes"].items():
        if not isinstance(service, str) or not service.strip() or not isinstance(paths, list):
            raise ValueError("route backup must map nonempty service names to path lists")


def runtime_export(_args):
    obj, document = load_runtime()
    validate_document(document)
    if not target(obj)["uid"]:
        raise ValueError("ConfigMap UID is required for a recoverable backup")
    # Export only this runtime ConfigMap's intent, never SA credentials or Secrets.
    print(json.dumps({"schemaVersion": BACKUP_SCHEMA, "target": target(obj),
                      "runtime": document}, indent=2, sort_keys=True))


def runtime_change(args):
    if args.command == "runtime-restore":
        stream = sys.stdin if args.file == "-" else open(args.file, encoding="utf-8")
        try:
            body = stream.read(1024 * 1024 + 1)
        finally:
            if stream is not sys.stdin:
                stream.close()
        if len(body) > 1024 * 1024:
            raise ValueError("runtime backup exceeds 1 MiB")
        backup = json.loads(body)
        if not isinstance(backup, dict) or backup.get("schemaVersion") != BACKUP_SCHEMA:
            raise ValueError("unsupported runtime backup schema")
        if not isinstance(backup.get("target"), dict) or not backup["target"].get("uid") or "runtime" not in backup:
            raise ValueError("backup requires runtime and target identity")
        desired = backup["runtime"]
        validate_document(desired)
        obj = api(f"/api/v1/namespaces/{NAMESPACE}/configmaps/{CONFIGMAP}")
        identity = target(obj)
        if any(backup["target"].get(key) != identity[key] for key in ("uid", "namespace", "configMap")):
            raise ValueError("backup targets another runtime ConfigMap identity")
    else:
        obj, document = load_runtime()
        desired = json.loads(json.dumps(document))
        for section in (document if args.section == "all" else [args.section]):
            desired[section] = {}
        validate_document(desired)
        identity = target(obj)
        if args.apply and args.expected_configmap_uid != identity["uid"]:
            raise ValueError("reset requires the matching preview ConfigMap UID")
    if args.apply:
        if not args.expected_resource_version or args.expected_resource_version != identity["resourceVersion"]:
            raise ValueError("apply requires the matching preview resourceVersion")
        save_runtime(obj, desired)
        observed, document = load_runtime()
        if target(observed)["uid"] != identity["uid"] or document != desired:
            raise ValueError("runtime mutation readback differs from requested intent")
    print(json.dumps({"delivery": "applied" if args.apply else "preview", "target": identity,
                      "desiredRuntime": desired, "functionalVerification": "unverified"}, indent=2, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(prog="edgectl")
    sub = parser.add_subparsers(dest="command", required=True)
    register = sub.add_parser("service-register")
    register.add_argument("domain"); register.add_argument("--service", required=True)
    register.add_argument("--class", dest="service_class", default="web")
    register.add_argument("--probe-path", default="/"); register.add_argument("--accepted-statuses", default="")
    register.add_argument("--probe-host", default="")
    delete = sub.add_parser("service-delete"); delete.add_argument("domain")
    service_reset = sub.add_parser("service-reset"); service_reset.add_argument("domain")
    model = sub.add_parser("model-set"); model.add_argument("key"); model.add_argument("value")
    unset = sub.add_parser("model-unset"); unset.add_argument("key")
    route = sub.add_parser("route-set"); route.add_argument("service"); route.add_argument("paths", nargs="+")
    route_delete = sub.add_parser("route-delete"); route_delete.add_argument("service")
    sub.add_parser("status")
    diagnose = sub.add_parser("doctor")
    diagnose.add_argument("--max-age-seconds", type=int, default=90)
    sub.add_parser("runtime-export")
    restore = sub.add_parser("runtime-restore")
    restore.add_argument("file", help="runtime-export JSON, or - for stdin")
    reset = sub.add_parser("runtime-reset")
    reset.add_argument("--section", choices=("services", "model", "routes", "all"), required=True)
    reset.add_argument("--expected-configmap-uid")
    for operation in (restore, reset):
        operation.add_argument("--apply", action="store_true", help="default is read-only preview")
        operation.add_argument("--expected-resource-version")
    args = parser.parse_args()
    try:
        if args.command == "status": status(args)
        elif args.command == "doctor": doctor(args)
        elif args.command == "runtime-export": runtime_export(args)
        elif args.command in ("runtime-restore", "runtime-reset"): runtime_change(args)
        else: mutate(args)
    except ValueError as exc:
        parser.error(str(exc))
    except urllib.error.HTTPError as exc:
        parser.exit(1, f"edgectl: Kubernetes API returned HTTP {exc.code}; state was not confirmed\n")
    except OSError as exc:
        parser.exit(1, f"edgectl: input or API transport failed ({type(exc).__name__}); state was not confirmed\n")


if __name__ == "__main__":
    main()
