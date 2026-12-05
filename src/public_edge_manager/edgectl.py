#!/usr/bin/env python3
"""Cluster-local operator CLI for PublicEdge runtime intent and status."""

import argparse
import json
import os
import re
import ssl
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
    api(f"/api/v1/namespaces/{NAMESPACE}/configmaps/{CONFIGMAP}", "PATCH", payload)


def json_value(value):
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


MODEL_KEYS = {"capacityWeight", "localAreaBonus", "priorityWeight", "latencyDivisorMs", "latencyPenaltyCap", "localNodeBonus"}


def dns_name(value):
    name = value.rstrip(".").lower()
    if len(name) > 253 or not name or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in name.split(".")):
        raise ValueError("expected a valid DNS hostname")
    return name


def validate(args):
    """Reject invalid operational intent before fetching or changing cluster state."""
    if args.command in ("service-register", "service-delete"):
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


def status(_args):
    _, runtime = load_runtime()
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
        "runtime": runtime,
        "unavailableResources": unavailable,
        "edges": [{"name": item["metadata"]["name"], "spec": item.get("spec", {}),
                   "status": item.get("status", {})} for item in edges],
        "gateways": [{"namespace": item["metadata"]["namespace"], "name": item["metadata"]["name"],
                      "addresses": item.get("status", {}).get("addresses", []),
                      "conditions": item.get("status", {}).get("conditions", [])} for item in gateways
                     if item.get("metadata", {}).get("labels", {}).get("networking.re8ch.com/public-edge-gateway") == "true"],
    }
    print(json.dumps(output, indent=2, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(prog="edgectl")
    sub = parser.add_subparsers(dest="command", required=True)
    register = sub.add_parser("service-register")
    register.add_argument("domain"); register.add_argument("--service", required=True)
    register.add_argument("--class", dest="service_class", default="web")
    register.add_argument("--probe-path", default="/"); register.add_argument("--accepted-statuses", default="")
    register.add_argument("--probe-host", default="")
    delete = sub.add_parser("service-delete"); delete.add_argument("domain")
    model = sub.add_parser("model-set"); model.add_argument("key"); model.add_argument("value")
    unset = sub.add_parser("model-unset"); unset.add_argument("key")
    route = sub.add_parser("route-set"); route.add_argument("service"); route.add_argument("paths", nargs="+")
    route_delete = sub.add_parser("route-delete"); route_delete.add_argument("service")
    sub.add_parser("status")
    args = parser.parse_args()
    try:
        status(args) if args.command == "status" else mutate(args)
    except ValueError as exc:
        parser.error(str(exc))
    except urllib.error.HTTPError as exc:
        parser.exit(1, f"edgectl: Kubernetes API returned HTTP {exc.code}; state was not confirmed\n")


if __name__ == "__main__":
    main()
