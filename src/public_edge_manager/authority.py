#!/usr/bin/env python3
import http.client
import ipaddress
import json
import os
import hashlib
import re
import socket
import socketserver
import ssl
import struct
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from .route_snapshot import atomic_write_json, load_private_key, load_public_key, sign_snapshot, verify_snapshot
from .selection import ScoreModel, score_candidate, stable_rank
from .federation import resolve as resolve_federation, service_assessment, assess_service

NODE = os.getenv("NODE_NAME", "unknown")
PROBE_CONNECT_TIMEOUT = float(os.getenv("PROBE_CONNECT_TIMEOUT_SECONDS", "5"))
PROBE_RESPONSE_TIMEOUT = float(os.getenv("PROBE_RESPONSE_TIMEOUT_SECONDS", "12"))
PROBE_INTERVAL_SECONDS = max(1, int(os.getenv("PROBE_INTERVAL_SECONDS", "3")))
PROBE_MAX_WORKERS = max(1, int(os.getenv("PROBE_MAX_WORKERS", "8")))
HTTP_PORT = int(os.getenv("HTTP_PORT", "8080"))
DNS_PORT = int(os.getenv("DNS_PORT", "53"))
NAMESERVERS = os.getenv("NAMESERVERS", "").split()
NAMESERVERS_FILE = os.getenv("NAMESERVERS_FILE", "")
NAMESERVERS_DIGEST = ""
AUTHORITY_ZONES = sorted({
    f"{str(zone).rstrip('.').lower()}."
    for zone in json.loads(os.getenv("AUTHORITY_ZONES_JSON", "[]"))
    if str(zone).strip()
}, key=len, reverse=True)
EXTERNAL_RECORDS = {
    f"{name.rstrip('.').lower()}.": records
    for name, records in json.loads(os.getenv("EXTERNAL_RECORDS_JSON", "{}")).items()
}
CANDIDATES = json.loads(os.getenv("CANDIDATES_JSON", "[]"))
CANDIDATES_FILE = os.getenv("CANDIDATES_FILE", "")
CANDIDATES_DIGEST = ""
SERVICE_DEFINITIONS = json.loads(os.getenv("SERVICES_JSON", "{}"))
SERVICES = {name: definition["service"] for name, definition in SERVICE_DEFINITIONS.items()}
REGION = "unknown"
AREA = "GLOBAL"
CLIENT_AREA_CIDRS = json.loads(os.getenv("CLIENT_AREA_CIDRS_JSON", "{}"))
LOCK = threading.Lock()
HEALTH = {service: {} for service in SERVICES.values()}
KUBERNETES_API = os.getenv("KUBERNETES_SERVICE_HOST", "")
KUBERNETES_API_FALLBACK_URLS = json.loads(os.getenv("KUBERNETES_API_FALLBACK_URLS_JSON", "[]"))
API_GROUP = os.getenv("API_GROUP", "networking.re8ch.com")
SERVICE_ACCOUNT = "/var/run/secrets/kubernetes.io/serviceaccount"
PUBLICATION_REFS = json.loads(os.getenv("PUBLICATION_REFS_JSON", "{}"))
PUBLICATION_ADAPTERS = json.loads(os.getenv("PUBLICATION_ADAPTERS_JSON", "{}"))
PUBLICATION_ENABLED = os.getenv("PUBLICATION_ENABLED", "false").lower() == "true"
READINESS_GATES = json.loads(os.getenv("READINESS_GATES_JSON", "{}"))
SOA_RNAME = os.getenv("SOA_RNAME", "hostmaster.invalid.")
AXFR_ZONES = {f"{zone.rstrip('.').lower()}." for zone in json.loads(os.getenv("AXFR_ZONES_JSON", "[]"))}
AXFR_ALLOWED_CIDRS = [ipaddress.ip_network(value) for value in json.loads(os.getenv("AXFR_ALLOWED_CIDRS_JSON", "[]"))]
DNS_TRANSFER_ROLE = os.getenv("DNS_TRANSFER_ROLE", "disabled").lower()
XOT_LISTEN_ADDRESS = os.getenv("XOT_LISTEN_ADDRESS", "0.0.0.0:853")
XOT_SERVER_NAME = os.getenv("XOT_SERVER_NAME", "")
XOT_SECONDARIES = json.loads(os.getenv("XOT_SECONDARIES_JSON", "[]"))
XOT_TLS_DIRECTORY = "/etc/public-edge-xot"
ROUTING_POLICY = json.loads(os.getenv("ROUTING_POLICY_JSON", "{}"))
TRUSTED_ECS_PREFIXES = [ipaddress.ip_network(value) for value in json.loads(os.getenv("TRUSTED_ECS_PREFIXES_JSON", "[]"))]
ROUTE_SNAPSHOT_ENDPOINT = os.getenv("ROUTE_SNAPSHOT_ENDPOINT", "")
ROUTE_SNAPSHOT_LISTEN_ADDRESS = os.getenv("ROUTE_SNAPSHOT_LISTEN_ADDRESS", "0.0.0.0:8443")
ROUTE_SNAPSHOT_STATE_PATH = os.getenv("ROUTE_SNAPSHOT_STATE_PATH", "/var/lib/public-edge/route-snapshot.json")
ROUTE_SNAPSHOT_REFRESH_SECONDS = max(5, int(os.getenv("ROUTE_SNAPSHOT_REFRESH_SECONDS", "15")))
ROUTE_SNAPSHOT_MAX_STALE_SECONDS = max(0, int(os.getenv("ROUTE_SNAPSHOT_MAX_STALE_SECONDS", "900")))
ROUTE_SNAPSHOT = {}
ROUTE_SNAPSHOT_STATUS = {"revision": "", "lastSuccessfulSync": None, "error": "not configured"}
XOT_ZONE_SERIALS = {}
XOT_STATUS = {"lastSuccessfulSync": None, "error": "not configured"}
SECONDARY_NAMESERVERS_BY_ZONE = {
    f"{zone.rstrip('.').lower()}.": [f"{name.rstrip('.').lower()}." for name in names]
    for zone, names in json.loads(os.getenv("SECONDARY_NAMESERVERS_BY_ZONE_JSON", "{}")).items()
}
ZONE_SERIALS = {}
# Keep the first clock-based serial above the previously published YYYYMMDDNN
# values. The clock also keeps serials increasing across authority restarts.
SOA_SERIAL_UNIX_OFFSET = 300_000_000
USER_AGENT = os.getenv("PROBE_USER_AGENT", "public-edge-manager/0.3")
CANDIDATE_CAPACITY_WEIGHT = max(0, int(os.getenv("CANDIDATE_CAPACITY_WEIGHT", "10")))
CANDIDATE_LOCAL_AREA_BONUS = max(0, int(os.getenv("CANDIDATE_LOCAL_AREA_BONUS", "100000")))
CANDIDATE_PRIORITY_WEIGHT = max(0, int(os.getenv("CANDIDATE_PRIORITY_WEIGHT", "1")))
CANDIDATE_LATENCY_DIVISOR_MS = max(1, int(os.getenv("CANDIDATE_LATENCY_DIVISOR_MS", "20")))
CANDIDATE_LATENCY_PENALTY_CAP = max(0, int(os.getenv("CANDIDATE_LATENCY_PENALTY_CAP", "50")))
CANDIDATE_LOCAL_NODE_BONUS = max(0, int(os.getenv("CANDIDATE_LOCAL_NODE_BONUS", "5")))
CANDIDATE_FAILOVER_GRACE_SECONDS = max(0, int(os.getenv("CANDIDATE_FAILOVER_GRACE_SECONDS", "300")))
CANDIDATE_MIN_READY_SECONDS = max(0, int(os.getenv("CANDIDATE_MIN_READY_SECONDS", "120")))
CANDIDATE_MIN_HOLD_SECONDS = max(0, int(os.getenv("CANDIDATE_MIN_HOLD_SECONDS", "600")))
GLOBALPING_QUALITY_MODE = os.getenv("GLOBALPING_QUALITY_MODE", "Disabled")
GLOBALPING_QUALITY_MAX_AGE_SECONDS = max(
    300, int(os.getenv("GLOBALPING_QUALITY_MAX_AGE_SECONDS", "900")))
SELECTIONS = {}
DNS_READY = threading.Event()
DNS_READY_MARKER = "/dev/shm/public-edge-dns-ready"
FABRIC_EVIDENCE_MODE = os.getenv("FABRIC_EVIDENCE_MODE", "Disabled")
FABRIC_EVIDENCE_API_GROUP = os.getenv("FABRIC_EVIDENCE_API_GROUP", "networking.re8ch.com")
FABRIC_EVIDENCE_API_VERSION = os.getenv("FABRIC_EVIDENCE_API_VERSION", "v1alpha2")
FABRIC_EVIDENCE_RESOURCE = os.getenv("FABRIC_EVIDENCE_RESOURCE", "networkpathassessments")
FABRIC_EVIDENCE_ALLOWED_STATES = set(json.loads(os.getenv("FABRIC_EVIDENCE_ALLOWED_STATES_JSON", '["Ready","Partial"]')))
FABRIC_REQUIRE_NODE_READY = os.getenv("FABRIC_REQUIRE_NODE_READY", "true").lower() == "true"
FABRIC_ASSESSMENTS = {}
FABRIC_API_AVAILABLE = False
FABRIC_API_OUTAGE = False
FABRIC_NODE_READINESS = {}
FABRIC_NODE_API_AVAILABLE = False
FABRIC_BUNDLE_FILE = os.getenv("FABRIC_BUNDLE_FILE", "")
RECORDS_FILE = os.getenv("RECORDS_FILE", "")
RUNTIME_FILE = os.getenv("RUNTIME_FILE", "")
RECORDS_DIGEST = ""
RUNTIME_MODEL = {}
EXPLICIT_SERVICE_WITHDRAWAL = False
MANAGED_EMPTY = False
BUNDLE_FRESHNESS_FILE = os.getenv("BUNDLE_FRESHNESS_FILE", "")
BUNDLE_MAX_AGE_SECONDS = max(300, int(os.getenv("BUNDLE_MAX_AGE_SECONDS", "86400")))


def bundle_is_fresh():
    if not BUNDLE_FRESHNESS_FILE:
        return True
    try:
        return time.time() - os.stat(BUNDLE_FRESHNESS_FILE).st_mtime <= BUNDLE_MAX_AGE_SECONDS
    except OSError:
        return False


def reload_nameservers():
    """Accept a projected election result without restarting DNS listeners."""
    global NAMESERVERS, NAMESERVERS_DIGEST
    if not NAMESERVERS_FILE:
        return False
    try:
        with open(NAMESERVERS_FILE, "rb") as stream:
            raw = stream.read()
        digest = hashlib.sha256(raw).hexdigest()
        if digest == NAMESERVERS_DIGEST:
            return False
        payload = json.loads(raw)
        nameservers = payload["nameservers"]
        if not isinstance(nameservers, list) or not 1 <= len(nameservers) <= 8:
            raise ValueError("expected one to eight nameservers")
        if len(set(nameservers)) != len(nameservers):
            raise ValueError("duplicate nameserver")
        for name in nameservers:
            if not isinstance(name, str) or not name.endswith("."):
                raise ValueError("nameserver must be an absolute DNS name")
            encode_name(name)
        with LOCK:
            NAMESERVERS = nameservers
            NAMESERVERS_DIGEST = digest
        print(f"nameservers reloaded digest={digest[:12]} count={len(nameservers)}", flush=True)
        return True
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"nameservers reload failed: {exc}", flush=True)
        return False


def reload_records():
    """Atomically accept a projected ConfigMap update; retain last good data on error."""
    global RECORDS_DIGEST, SERVICE_DEFINITIONS, SERVICES, AUTHORITY_ZONES, EXTERNAL_RECORDS, RUNTIME_MODEL, EXPLICIT_SERVICE_WITHDRAWAL, MANAGED_EMPTY
    if not RECORDS_FILE:
        return False
    try:
        with open(RECORDS_FILE, "rb") as stream:
            raw = stream.read()
        payload = json.loads(raw)
        runtime = {"services": {}, "routes": {}, "model": {}}
        runtime_raw = b""
        if RUNTIME_FILE:
            try:
                with open(RUNTIME_FILE, "rb") as stream:
                    runtime_raw = stream.read()
                runtime.update(json.loads(runtime_raw or b"{}"))
            except FileNotFoundError:
                pass
        digest = hashlib.sha256(raw + b"\0" + runtime_raw).hexdigest()
        if digest == RECORDS_DIGEST:
            return False
        if not isinstance(payload["services"], dict) or any(not isinstance(runtime.get(section), dict) for section in ("services", "routes", "model")):
            raise ValueError("record services and runtime sections must be objects")
        definitions = dict(payload["services"])
        for name, definition in runtime.get("services", {}).items():
            fqdn = f"{name.rstrip('.').lower()}."
            if definition is None:
                definitions.pop(fqdn, None)
            else:
                definitions[fqdn] = definition
        for service, paths in runtime.get("routes", {}).items():
            for definition in definitions.values():
                if definition.get("service") == service:
                    definition["paths"] = paths
        zones = payload["zones"]
        external = payload["externalRecords"]
        managed_empty = payload.get("managedEmpty", False)
        if not isinstance(managed_empty, bool) or (managed_empty and payload["services"]):
            raise ValueError("managedEmpty requires an explicitly empty base service inventory")
        explicit_withdrawal = not definitions and bool(payload["services"]) and any(value is None for value in runtime["services"].values())
        if (not definitions and not explicit_withdrawal and not managed_empty) or not isinstance(zones, list) or not isinstance(external, dict):
            raise ValueError("invalid record configuration")
        services = {name: definition["service"] for name, definition in definitions.items()}
        authority_zones = sorted({f"{str(zone).rstrip('.').lower()}." for zone in zones if str(zone).strip()}, key=len, reverse=True)
        external_records = {f"{name.rstrip('.').lower()}.": records for name, records in external.items()}
        for name, records in external_records.items():
            zone = next((zone for zone in authority_zones if name == zone or name.endswith(f".{zone}")), None)
            if not zone or name == zone or name in services or not isinstance(records, list) or not records:
                raise ValueError(f"external record {name} conflicts with a zone or managed service")
            if not all(isinstance(item, dict) for item in records):
                raise ValueError(f"external record {name} must contain record objects")
            if any(item.get("type") not in ("A", "AAAA", "CNAME", "TXT") or not item.get("externalCDN") for item in records):
                raise ValueError(f"external record {name} requires supported type and externalCDN marker")
            if any(item["type"] == "CNAME" for item in records) and len(records) != 1:
                raise ValueError(f"external CNAME {name} must be the only record at its name")
            for item in records:
                if item["type"] == "CNAME":
                    encode_name(item["value"])
                elif item["type"] == "A":
                    ipaddress.IPv4Address(item["value"])
                elif item["type"] == "TXT":
                    if not isinstance(item.get("value"), str) or len(item["value"].encode("utf-8")) > 255:
                        raise ValueError(f"external TXT {name} must fit in one DNS character-string")
                else:
                    ipaddress.IPv6Address(item["value"])
        if not isinstance(runtime.get("model", {}), dict):
            raise ValueError("runtime model must be an object")
        with LOCK:
            unchanged_services = {
                definition["service"] for name, definition in definitions.items()
                if SERVICE_DEFINITIONS.get(name) == definition
            }
            previous_health = {service: HEALTH[service] for service in unchanged_services if service in HEALTH}
            EXPLICIT_SERVICE_WITHDRAWAL = explicit_withdrawal
            MANAGED_EMPTY = managed_empty
            SERVICE_DEFINITIONS = definitions
            SERVICES = services
            AUTHORITY_ZONES = authority_zones
            EXTERNAL_RECORDS = external_records
            RUNTIME_MODEL = runtime.get("model", {})
            HEALTH.clear()
            HEALTH.update({service: previous_health.get(service, {}) for service in services.values()})
            RECORDS_DIGEST = digest
        print(f"records reloaded digest={digest[:12]} services={len(services)}", flush=True)
        return True
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"records reload failed: {exc}", flush=True)
        return False


def kubernetes_get(path):
    if not KUBERNETES_API:
        return None
    try:
        with open(f"{SERVICE_ACCOUNT}/token", encoding="utf-8") as stream:
            token = stream.read().strip()
        context = ssl.create_default_context(cafile=f"{SERVICE_ACCOUNT}/ca.crt")
    except Exception as exc:
        print(f"kubernetes_get path={path} error={exc}", flush=True)
        return None
    urls = [f"https://{KUBERNETES_API}:{os.getenv('KUBERNETES_SERVICE_PORT_HTTPS', '443')}"]
    urls.extend(KUBERNETES_API_FALLBACK_URLS)
    for base_url in urls:
        try:
            request = urllib.request.Request(
                f"{base_url.rstrip('/')}{path}",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(request, context=context, timeout=3) as response:
                return json.load(response)
        except Exception as exc:
            print(f"kubernetes_get path={path} endpoint={base_url} error={exc}", flush=True)
    return None


def kubernetes_patch(path, payload):
    with open(f"{SERVICE_ACCOUNT}/token", encoding="utf-8") as stream:
        token = stream.read().strip()
    context = ssl.create_default_context(cafile=f"{SERVICE_ACCOUNT}/ca.crt")
    urls = [f"https://{KUBERNETES_API}:{os.getenv('KUBERNETES_SERVICE_PORT_HTTPS', '443')}"]
    urls.extend(KUBERNETES_API_FALLBACK_URLS)
    for index, base_url in enumerate(urls):
        request = urllib.request.Request(
            f"{base_url.rstrip('/')}{path}",
            data=json.dumps(payload).encode(), method="PATCH",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/merge-patch+json"},
        )
        try:
            with urllib.request.urlopen(request, context=context, timeout=5) as response:
                return json.load(response)
        except Exception:
            if index + 1 == len(urls):
                raise


def readiness_gate_ready(service):
    """Evaluate an optional, deployment-defined authority gate for a service."""
    gate = READINESS_GATES.get(service)
    if not gate:
        return True
    try:
        config = gate["configMap"]
        endpoint_ref = gate["endpointSlice"]
        config_map = kubernetes_get(
            f"/api/v1/namespaces/{config['namespace']}/configmaps/{config['name']}"
        )
        endpoint_slice = kubernetes_get(
            f"/apis/discovery.k8s.io/v1/namespaces/{endpoint_ref['namespace']}"
            f"/endpointslices/{endpoint_ref['name']}"
        )
        document = json.loads(config_map["data"][config["dataKey"]])
        if any(document.get(key) != value for key, value in gate.get("requiredFields", {}).items()):
            return False
        selected = document
        for key in gate["addressPath"]:
            selected = selected[key]
        ready_addresses = [
            address
            for endpoint in endpoint_slice.get("endpoints", [])
            if endpoint.get("conditions", {}).get("ready", True)
            for address in endpoint.get("addresses", [])
        ]
        if gate.get("requireSingleReadyAddress", True) and len(ready_addresses) != 1:
            return False
        return selected in ready_addresses
    except (KeyError, TypeError, ValueError):
        return False


def candidates_from_public_edges(service_definitions=None):
    payload = kubernetes_get(f"/apis/{API_GROUP}/v1alpha1/publicedges")
    if payload is None:
        return None
    candidates = []
    federation_objects = {}

    def federation_get(path):
        # Site candidates often share an owner advertisement/import. One refresh
        # reads each object once, so all decisions use the same observed revision.
        if path not in federation_objects:
            federation_objects[path] = kubernetes_get(path)
        return federation_objects[path]

    for item in payload.get("items", []):
        spec = item.get("spec", {})
        endpoint = spec.get("endpoint", {})
        if not spec.get("enabled") or spec.get("draining"):
            continue
        service_classes = set(spec.get("serviceClasses", []))
        probes = {}
        for hostname, definition in (SERVICE_DEFINITIONS if service_definitions is None
                                     else service_definitions).items():
            service = definition["service"]
            service_class = definition.get("class", "web")
            if service_class not in service_classes:
                continue
            probe_host = definition.get("probeHost", hostname.rstrip("."))
            if not isinstance(probe_host, str):
                continue
            probe_host = probe_host.rstrip(".")
            if (len(probe_host) > 253 or not re.fullmatch(
                    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
                    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", probe_host)):
                continue
            probes[service] = f"https://{probe_host}{definition.get('probePath', '/')}"
        discovery = spec.get("discovery", {})
        federated = discovery.get("source") == "AmongCluster"
        federation_evidence = None
        if federated and ("advertisementRef" in discovery or "importedServiceRef" in discovery):
            federation_evidence = resolve_federation(discovery, federation_get, time.time())
            if federation_evidence["eligible"]:
                ingress = federation_evidence["publicIngress"]
                endpoint = {**endpoint, "type": "PublicIP", "value": ingress["address"], "probeAddress": ingress["address"]}
                probes = {definition["service"]: f"https://{ingress['hostname']}:{ingress['port']}{ingress['path']}"
                          for hostname, definition in (SERVICE_DEFINITIONS if service_definitions is None else service_definitions).items()
                          if hostname.rstrip(".") == ingress["hostname"]}
        service_evidence = (service_assessment(discovery, federation_evidence, federation_get,
                                              FABRIC_EVIDENCE_API_GROUP, FABRIC_EVIDENCE_API_VERSION, NODE)
                            if federation_evidence is not None and federation_evidence["eligible"] else None)
        gateway_path = item.get("status", {}).get("gatewayPath", {})
        protocol_probes = item.get("status", {}).get("protocolProbes", {})
        transport_observed = bool(gateway_path or protocol_probes)
        candidates.append({
            "id": item["metadata"]["name"],
            "generation": item["metadata"].get("generation", 0),
            "nodeName": spec.get("nodeName", ""),
            "region": (federation_evidence["publicIngress"]["region"] if federation_evidence is not None and federation_evidence["eligible"] else spec["region"]),
            "site": (federation_evidence["publicIngress"]["site"] if federation_evidence is not None and federation_evidence["eligible"] else None),
            "area": spec.get("area", spec["region"]),
            "ip": endpoint["value"],
            "probeIp": endpoint.get("probeAddress", endpoint["value"]),
            "endpointType": endpoint["type"],
            "gatewayVip": spec["gatewayVIP"],
            "priority": spec.get("priority", 0),
            "capacityMbps": spec.get("capacityMbps", 1),
            "priorityByRegion": spec.get("priorityByRegion", {}),
            "forwarding": spec.get("forwarding", {"mode": "DirectGateway"}),
            # Locally discovered edges have an independently observed Gateway
            # and listener contract. A reviewed federated edge instead proves
            # transport through the same fresh per-service public HTTPS probe
            # that gates its DNS answer. Once a remote status publisher starts
            # supplying transport observations, they become authoritative.
            "edgeReady": ((gateway_path.get("reachable") is True and
                           all(protocol_probes.get(protocol) is True
                               for protocol in ("http", "https")))
                          if transport_observed or not federated else None),
            "federated": federated,
            "federationEvidence": federation_evidence,
            "serviceAssessment": service_evidence,
            "endpointRevision": (hashlib.sha256(json.dumps(federation_evidence.get("publicIngress", {}), sort_keys=True).encode()).hexdigest()
                                 if federation_evidence is not None else None),
            "federation": discovery if federated else {},
            "externalQuality": item.get("status", {}).get("externalQuality", {}),
            "probes": probes,
        })
    return candidates


def refresh_candidates():
    if not KUBERNETES_API:
        reload_candidates_file()
        return
    discovered = candidates_from_public_edges()
    # A control-plane read failure cannot erase a previously verified candidate
    # set. The independent service probes continue to gate DNS answers.
    if discovered is None:
        return
    # An explicit empty inventory still withdraws all candidates.
    with LOCK:
        previous = {candidate["id"]: candidate for candidate in CANDIDATES}
        for candidate in discovered or []:
            old = previous.get(candidate["id"])
            if old and (old.get("ip"), old.get("probeIp"), old.get("probes"), old.get("endpointRevision")) != (candidate.get("ip"), candidate.get("probeIp"), candidate.get("probes"), candidate.get("endpointRevision")):
                for observations in HEALTH.values():
                    observations.pop(candidate["id"], None)
        CANDIDATES[:] = discovered or []
        active = {item["id"] for item in CANDIDATES}
        for service in SERVICES.values():
            HEALTH.setdefault(service, {})
            HEALTH[service] = {edge: result for edge, result in HEALTH[service].items()
                               if edge in active}


def reload_candidates_file():
    """Load a complete candidate set published to an external authority."""
    global CANDIDATES_DIGEST
    if not CANDIDATES_FILE:
        return False
    try:
        with open(CANDIDATES_FILE, "rb") as stream:
            raw = stream.read()
        digest = hashlib.sha256(raw).hexdigest()
        if digest == CANDIDATES_DIGEST:
            return False
        candidates = json.loads(raw)
        if (not isinstance(candidates, list) or not candidates or
                any(not isinstance(item, dict) or
                    not all(key in item for key in ("id", "ip", "region", "area", "probes"))
                    for item in candidates)):
            raise ValueError("candidate publication must contain complete candidates")
        if len({item["id"] for item in candidates}) != len(candidates):
            raise ValueError("duplicate candidate id")
        with LOCK:
            CANDIDATES[:] = candidates
            active = {item["id"] for item in candidates}
            for service in SERVICES.values():
                HEALTH.setdefault(service, {})
                HEALTH[service] = {edge: result for edge, result in HEALTH[service].items()
                                   if edge in active}
            CANDIDATES_DIGEST = digest
        print(f"candidates reloaded digest={digest[:12]} count={len(candidates)}", flush=True)
        return True
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"candidates reload failed: {exc}", flush=True)
        return False


def refresh_fabric_assessments():
    """Cache provider-neutral network evidence once per probe cycle."""
    global FABRIC_API_AVAILABLE, FABRIC_NODE_API_AVAILABLE, FABRIC_API_OUTAGE
    if FABRIC_BUNDLE_FILE:
        try:
            with open(FABRIC_BUNDLE_FILE, encoding="utf-8") as stream:
                bundle = json.load(stream)
            assessments = bundle["assessments"]
            node_readiness = bundle["nodeReadiness"]
            if not isinstance(assessments, dict) or not isinstance(node_readiness, dict):
                raise ValueError("invalid fabric publication")
            with LOCK:
                FABRIC_ASSESSMENTS.clear()
                FABRIC_ASSESSMENTS.update(assessments)
                FABRIC_NODE_READINESS.clear()
                FABRIC_NODE_READINESS.update(node_readiness)
                FABRIC_API_AVAILABLE = True
                FABRIC_NODE_API_AVAILABLE = True
                FABRIC_API_OUTAGE = False
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"fabric publication reload failed: {exc}", flush=True)
            with LOCK:
                FABRIC_ASSESSMENTS.clear()
                FABRIC_NODE_READINESS.clear()
                FABRIC_API_AVAILABLE = False
                FABRIC_NODE_API_AVAILABLE = False
                FABRIC_API_OUTAGE = False
        return
    if FABRIC_EVIDENCE_MODE == "Disabled":
        with LOCK:
            FABRIC_ASSESSMENTS.clear()
            FABRIC_API_AVAILABLE = False
            FABRIC_NODE_READINESS.clear()
            FABRIC_NODE_API_AVAILABLE = False
            FABRIC_API_OUTAGE = False
        return
    payload = kubernetes_get(
        f"/apis/{FABRIC_EVIDENCE_API_GROUP}/{FABRIC_EVIDENCE_API_VERSION}/{FABRIC_EVIDENCE_RESOURCE}"
    )
    if payload is None:
        with LOCK:
            FABRIC_API_AVAILABLE = False
            FABRIC_API_OUTAGE = True
        return
    available = payload is not None
    assessments = {}
    for item in (payload or {}).get("items", []):
        subject = item.get("spec", {}).get("subjectRef", {})
        scope = item.get("spec", {}).get("scope", {})
        if subject.get("kind") != "Node" or not subject.get("name"):
            continue
        if scope.get("plane") not in ("host-and-pod", "pod"):
            continue
        assessments[subject["name"]] = item
    node_payload = kubernetes_get("/api/v1/nodes") if FABRIC_REQUIRE_NODE_READY else None
    node_available = node_payload is not None if FABRIC_REQUIRE_NODE_READY else True
    node_readiness = {}
    for item in (node_payload or {}).get("items", []):
        name = item.get("metadata", {}).get("name")
        if not name or item.get("metadata", {}).get("deletionTimestamp"):
            continue
        node_readiness[name] = any(
            condition.get("type") == "Ready" and condition.get("status") == "True"
            for condition in item.get("status", {}).get("conditions", [])
        )
    with LOCK:
        FABRIC_ASSESSMENTS.clear()
        FABRIC_ASSESSMENTS.update(assessments)
        FABRIC_API_AVAILABLE = available
        FABRIC_API_OUTAGE = False
        FABRIC_NODE_READINESS.clear()
        FABRIC_NODE_READINESS.update(node_readiness)
        FABRIC_NODE_API_AVAILABLE = node_available


def parse_timestamp(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def fabric_evidence(candidate, now=None):
    """Evaluate cached evidence without assuming an Advanced Fabric release."""
    federation_evidence = candidate.get("federationEvidence")
    if federation_evidence is not None:
        expiry = federation_evidence.get("expiresAt", 0)
        if not federation_evidence.get("eligible") or (time.time() if now is None else now) >= expiry:
            return {"eligible": False, "mode": "Federated", "state": "Unavailable",
                    "reason": federation_evidence.get("reason") if not federation_evidence.get("eligible") else "FederationExpired",
                    "federation": federation_evidence, "pathEvidence": {}}
    if federation_evidence is not None:
        return assess_service(candidate.get("federation", {}), federation_evidence,
                              candidate.get("serviceAssessment"), time.time() if now is None else now, NODE)
    mode = "Required" if federation_evidence is not None else FABRIC_EVIDENCE_MODE
    if candidate.get("federated") and federation_evidence is None:
        federation = candidate.get("federation", {})
        if (federation.get("source") == "AmongCluster" and
                federation.get("clusterRef") and federation.get("serviceRef")):
            return {"eligible": True, "mode": "Federated",
                    "state": "AmongClusterExport", "reason": "FederatedServiceContract",
                    "clusterRef": federation["clusterRef"],
                    "serviceRef": federation["serviceRef"], "pathEvidence": {}}
        return {"eligible": False, "mode": "Federated", "state": "Invalid",
                "reason": "FederatedServiceContractMissing", "pathEvidence": {}}
    if mode == "Disabled":
        return {"eligible": True, "mode": "Disabled", "state": "Disabled"}
    with LOCK:
        available = FABRIC_API_AVAILABLE
        node_api_available = FABRIC_NODE_API_AVAILABLE
        node_name = candidate.get("nodeName", "")
        node_ready = FABRIC_NODE_READINESS.get(node_name)
        item = FABRIC_ASSESSMENTS.get(node_name)
    if FABRIC_API_OUTAGE and not available and item is not None and federation_evidence is None:
        # A verified candidate keeps serving through a control-plane outage.
        # ranked() still requires a fresh, successful public service probe.
        return {"eligible": True, "mode": mode,
                "state": "ProviderUnavailable", "reason": "ProviderUnavailable",
                "degraded": True, "pathEvidence": {}}
    if FABRIC_REQUIRE_NODE_READY and (not node_api_available or node_ready is not True):
        reason = "NodeNotReady" if node_api_available and node_ready is False else "NodeReadinessUnavailable"
        eligible = mode in ("Shadow", "Optional") and not node_api_available
        return {"eligible": True if mode == "Shadow" else eligible,
                "wouldReject": True, "mode": mode,
                "state": "Unavailable", "reason": reason, "nodeReady": node_ready,
                "pathEvidence": {}}
    if not item:
        eligible = mode in ("Shadow", "Optional")
        reason = "AssessmentNotFound" if available else "ProviderUnavailable"
        return {"eligible": eligible, "mode": mode,
                "state": "Unavailable", "reason": reason, "pathEvidence": {}}
    status = item.get("status", {})
    state = status.get("state", "Unknown")
    valid_until = parse_timestamp(status.get("validUntil"))
    current = time.time() if now is None else now
    condition = next((value for value in status.get("conditions", [])
                      if value.get("type") == "EvidenceReady"), {})
    reason = condition.get("reason", state)
    fresh = valid_until is not None and current <= valid_until
    path_evidence = status.get("pathEvidence", {})
    # The fabric collector may mark an otherwise measured, reachable path
    # Partial solely because the Kubernetes Node is NotReady. Public delivery
    # is qualified by the observed path, not the kubelet's scheduling state.
    condition_ready = condition.get("status") == "True" or (
        not FABRIC_REQUIRE_NODE_READY and
        set(path_evidence.get("missingEvidence", [])) == {"node-ready"}
    )
    evidence_eligible = (fresh and state in FABRIC_EVIDENCE_ALLOWED_STATES and
                         condition_ready and
                         (not FABRIC_REQUIRE_NODE_READY or status.get("nodeReady") is True) and
                         path_evidence.get("currentPathMeasured") is True and
                         path_evidence.get("reachable") is True)
    if not fresh:
        reason = "EvidenceExpired" if valid_until is not None else "ValidityMissing"
    return {
        "eligible": True if mode == "Shadow" else evidence_eligible,
        "wouldReject": not evidence_eligible,
        "mode": mode,
        "nodeReady": node_ready if FABRIC_REQUIRE_NODE_READY else None,
        "assessment": item.get("metadata", {}).get("name", ""),
        "federation": federation_evidence,
        "assessmentRef": {
            **{key: item.get("metadata", {})[key]
               for key in ("name", "uid", "generation", "resourceVersion")
               if key in item.get("metadata", {})},
            "subjectRef": item.get("spec", {}).get("subjectRef", {}),
        },
        "state": state,
        "reason": reason,
        "observedAt": status.get("observedAt", ""),
        "validUntil": status.get("validUntil", ""),
        "pathEvidence": path_evidence,
    }


def bind_address():
    per_node = json.loads(os.getenv("BIND_ADDRESSES_JSON", "{}"))
    if NODE in per_node:
        return per_node[NODE]
    configured = os.getenv("BIND_ADDRESS", "").strip()
    if configured:
        return configured
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("1.1.1.1", 53))
        return sock.getsockname()[0]
    finally:
        sock.close()


def accepted_probe_status(service, status):
    definition = next(
        (item for item in SERVICE_DEFINITIONS.values() if item["service"] == service),
        {},
    )
    accepted_statuses = definition.get("acceptedStatuses")
    if accepted_statuses is not None:
        return status in accepted_statuses
    return 200 <= status < 400 or status in (401, 403)


def probe_fresh(observed, now=None):
    age = (time.time() if now is None else now) - int(observed.get("observedAt", 0))
    return 0 <= age <= max(30, PROBE_CONNECT_TIMEOUT + PROBE_RESPONSE_TIMEOUT +
                           2 * PROBE_INTERVAL_SECONDS)


def probe(candidate, service, url):
    parsed = urllib.parse.urlparse(url)
    started = time.monotonic()
    status = 0
    failure = ""
    connection = None
    try:
        definition = next(
            (item for item in SERVICE_DEFINITIONS.values() if item["service"] == service),
            {},
        )
        trust = definition.get("probeTrust", "system")
        if trust == "kubernetes-ca":
            context = ssl.create_default_context(cafile=f"{SERVICE_ACCOUNT}/ca.crt")
        elif trust == "system":
            context = ssl.create_default_context()
        else:
            raise ValueError("unsupported probe trust source")
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        probe_ip = candidate.get("probeIp", candidate.get("localIp", candidate["ip"]))
        sock = socket.create_connection((probe_ip, parsed.port or 443), timeout=PROBE_CONNECT_TIMEOUT)
        tls = context.wrap_socket(sock, server_hostname=parsed.hostname)
        connection = http.client.HTTPConnection(parsed.hostname, timeout=PROBE_RESPONSE_TIMEOUT)
        connection.sock = tls
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        connection.request("GET", path, headers={"Host": parsed.netloc, "User-Agent": USER_AGENT})
        response = connection.getresponse()
        status = response.status
        response.read(4096)
    except Exception as exc:
        failure = str(exc) or type(exc).__name__
    finally:
        if connection is not None:
            connection.close()
    latency = int((time.monotonic() - started) * 1000)
    with LOCK:
        if candidate.get("endpointRevision") is not None:
            current = next((item for item in CANDIDATES if item["id"] == candidate["id"]), None)
            if current is None or current.get("endpointRevision") != candidate["endpointRevision"]:
                return  # A superseded in-flight probe cannot overwrite current health.
        previous = HEALTH[service].get(candidate["id"], {})
        if not failure and accepted_probe_status(service, status):
            successes = previous.get("successes", 0) + 1
            failures = 0
            # A fresh process has no previous observation to preserve. The
            # first accepted response is already positive backend evidence;
            # requiring another probe leaves authoritative DNS empty at boot.
            ready = previous.get("ready", False) or not previous or successes >= 2
        else:
            successes = 0
            failures = previous.get("failures", 0) + 1
            # An explicit HTTP response proves that the edge reached a broken
            # backend. Withdraw it immediately; the bounded failure grace is
            # only for transport errors where no status was observed.
            ready = previous.get("ready", False) and status == 0 and failures < 2
        HEALTH[service][candidate["id"]] = {
            "ready": ready,
            "statusCode": status,
            "latencyMs": latency,
            "successes": successes,
            "failures": failures,
            "observedAt": int(time.time()),
            "failure": failure,
            "endpointRevision": candidate.get("endpointRevision"),
        }


def probe_all():
    reload_records()
    reload_nameservers()
    refresh_candidates()
    refresh_fabric_assessments()
    jobs = [
        (candidate, service, url)
        for candidate in CANDIDATES
        for service, url in candidate.get("probes", {}).items()
        if service in SERVICES.values()
    ]
    # A release may expose dozens of services. Creating one thread per
    # candidate/service pair can exhaust a small CPU quota and starve the HTTP
    # health endpoint. A per-round bounded pool preserves parallel endpoint
    # sampling while ensuring a new round cannot overlap unfinished probes.
    with ThreadPoolExecutor(max_workers=min(PROBE_MAX_WORKERS, len(jobs) or 1),
                            thread_name_prefix="edge-probe") as executor:
        futures = [executor.submit(probe, candidate, service, url)
                   for candidate, service, url in jobs]
        for future in futures:
            try:
                future.result()
            except Exception as exc:
                print(f"probe_worker error={exc}", flush=True)


def probe_loop():
    while True:
        probe_all()
        publish_edge_statuses()
        publish_default_area()
        time.sleep(PROBE_INTERVAL_SECONDS)


def publish_edge_statuses():
    """Publish backend observations without redefining edge transport readiness."""
    if not KUBERNETES_API:
        return
    observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    with LOCK:
        candidates = list(CANDIDATES)
        health = {service: dict(results) for service, results in HEALTH.items()}
    for candidate in candidates:
        edge_id = candidate["id"]
        service_health = {
            service: {
                "ready": bool(results.get(edge_id, {}).get("ready")) and
                         probe_fresh(results.get(edge_id, {})) and
                         fabric_evidence(candidate)["eligible"],
                "statusCode": int(results.get(edge_id, {}).get("statusCode", 0)),
                "latencyMs": int(results.get(edge_id, {}).get("latencyMs", 0)),
                "observedAt": int(results.get(edge_id, {}).get("observedAt", 0)),
                "reason": results.get(edge_id, {}).get("failure", ""),
            }
            for service, results in health.items()
            if service in candidate.get("probes", {})
        }
        ready_services = sorted(name for name, result in service_health.items() if result["ready"])
        network_evidence = fabric_evidence(candidate)
        # A merge-patch does not remove keys omitted by a newer publisher. Send
        # an explicit null once so v0.4's legacy O/S/I-derived score cannot be
        # mistaken for part of the v1alpha2 eligibility contract.
        network_evidence["score"] = None
        ready = bool(ready_services) and network_evidence["eligible"]
        condition = {
            "type": "ServiceBackendReady",
            "status": "True" if ready else "False",
            "reason": ("ServiceAndNetworkEvidenceReady" if ready else
                       network_evidence.get("reason", "NetworkEvidenceRejected")
                       if ready_services else "NoServiceProbeSucceeded"),
            "message": ("ready services: " + ", ".join(ready_services) if ready else
                        "network evidence rejected candidate" if ready_services else
                        "no configured service probe is ready"),
            "lastTransitionTime": observed_at,
        }
        try:
            kubernetes_patch(
                f"/apis/{API_GROUP}/v1alpha1/publicedges/{edge_id}/status",
                {"status": {"observedAt": observed_at,
                            "observedGeneration": candidate.get("generation", 0),
                            "services": service_health,
                            "networkEvidence": network_evidence, "backendConditions": [condition]}},
            )
        except Exception as exc:
            print(f"publicedge_status edge={edge_id} error={exc}", flush=True)


def publish_default_area():
    """Update provider-scoped publication objects for non-delegated names.

    Regional NS answers stay request-area aware. A global DNS A record cannot,
    so one elected authority publishes its configured area. Each adapter owns
    a distinct set of ExternalDNS-only Ingress objects and provider credentials
    remain outside Public Edge Manager.
    """
    if not PUBLICATION_ENABLED:
        return
    adapters = PUBLICATION_ADAPTERS or {
        "legacy": {"provider": "external-dns", "refs": PUBLICATION_REFS}
    }
    for adapter_name, adapter in adapters.items():
        if not adapter.get("enabled", True):
            continue
        provider = adapter.get("provider", adapter_name)
        for service, ref in adapter.get("refs", {}).items():
            try:
                selected = stable_selected(service, ranked(service), AREA)
                if not selected:
                    continue
                path = f"/apis/networking.k8s.io/v1/namespaces/{ref['namespace']}/ingresses/{ref['name']}"
                current = kubernetes_get(path)
                annotations = (current or {}).get("metadata", {}).get("annotations", {})
                desired = {
                    "external-dns.alpha.kubernetes.io/target": selected["ip"],
                    f"{API_GROUP}/selected-public-edge": selected["id"],
                    f"{API_GROUP}/publication-adapter": adapter_name,
                    f"{API_GROUP}/dns-provider": provider,
                }
                if all(annotations.get(key) == value for key, value in desired.items()):
                    continue
                kubernetes_patch(path, {"metadata": {"annotations": desired}})
            except Exception as exc:
                print(
                    f"publication adapter={adapter_name} provider={provider} "
                    f"service={service} error={exc}", flush=True,
                )


def validate_publication_adapters():
    """Reject ambiguous sinks before any provider-owned object is mutated."""
    if not PUBLICATION_ADAPTERS:
        return
    claimed = {}
    known_services = set(SERVICES.values())
    for adapter_name, adapter in PUBLICATION_ADAPTERS.items():
        if not adapter.get("enabled", True):
            continue
        for service, ref in adapter.get("refs", {}).items():
            if service not in known_services:
                raise RuntimeError(
                    f"publication adapter {adapter_name!r} references unknown service {service!r}"
                )
            identity = (ref["namespace"], ref["name"])
            if identity in claimed:
                raise RuntimeError(
                    f"publication object {identity[0]}/{identity[1]} is shared by adapters "
                    f"{claimed[identity]!r} and {adapter_name!r}"
                )
            claimed[identity] = adapter_name


def client_area(address):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return "GLOBAL"
    matches = []
    for area, cidrs in CLIENT_AREA_CIDRS.items():
        for value in cidrs:
            try:
                network = ipaddress.ip_network(value)
            except ValueError:
                continue
            if ip in network:
                matches.append((network.prefixlen, area))
    return max(matches, default=(0, "GLOBAL"))[1]


def trusted_ecs_source(source_ip):
    try:
        address = ipaddress.ip_address(source_ip)
        return any(address in network for network in TRUSTED_ECS_PREFIXES)
    except ValueError:
        return False


def default_candidate(request_area):
    """Return the policy fallback even when all live candidates are unhealthy."""
    regions = ROUTING_POLICY.get("regions", {})
    # Exhausting healthy candidates is a distinct failure mode: every region
    # converges on the declared global safety entry rather than returning a
    # different unhealthy regional address.
    order = regions.get(ROUTING_POLICY.get("defaultRegion", "default"), [])
    identifiers = [item if isinstance(item, str) else item.get("id") for item in order]
    with LOCK:
        candidates = list(CANDIDATES)
    for identifier in identifiers:
        candidate = next((item for item in candidates if item.get("id") == identifier), None)
        if candidate:
            return dict(candidate)
    # A literal candidate in policy makes the safety answer independent of
    # control-plane discovery. It is deliberately allowed to be unhealthy.
    for item in order:
        if isinstance(item, dict) and item.get("ip"):
            return dict(item)
    return None


def policy_preference(candidate, area):
    """Explicit regional order is stronger than fluctuating measurement scores."""
    order = ROUTING_POLICY.get("regions", {}).get(area, [])
    for index, entry in enumerate(order):
        entry = {"id": entry} if isinstance(entry, str) else entry
        if (entry.get("id") == candidate.get("id") or
                (entry.get("ip") and entry["ip"] == candidate.get("ip"))):
            return index
    return len(order)


def requires_federated_contract(service):
    return any(definition.get("service") == service and
               definition.get("requireFederatedContract") is True
               for definition in SERVICE_DEFINITIONS.values())


def ranked(service, request_area=None):
    gate_ready = readiness_gate_ready(service)
    requires_contract = requires_federated_contract(service)
    with LOCK:
        snapshot = dict(HEALTH.get(service, {}))
    result = []
    with LOCK:
        candidates = list(CANDIDATES)
    for candidate in candidates:
        if service not in candidate.get("probes", {}):
            continue
        observed = snapshot.get(candidate["id"], {})
        network_evidence = fabric_evidence(candidate)
        quality = candidate.get("externalQuality", {})
        quality_fresh = ((parse_timestamp(quality.get("observedAt")) or 0) >=
                         time.time() - GLOBALPING_QUALITY_MAX_AGE_SECONDS)
        quality_ready = quality_fresh and quality.get("ready") is True
        quality_eligible = (GLOBALPING_QUALITY_MODE != "Required" or quality_ready)
        fresh_probe = probe_fresh(observed)
        if candidate.get("federationEvidence") is not None:
            fresh_probe = fresh_probe and observed.get("endpointRevision") == candidate.get("endpointRevision")
        # Edge transport and backend health are separate.  A reachable edge
        # remains in DNS when a service has no ready Pod; Gateway API then
        # terminates that request with an explicit 503 instead of DNS NODATA.
        edge_ready = candidate.get("edgeReady")
        if edge_ready is None:  # Compatibility for externally managed v1alpha1 objects.
            edge_ready = bool(observed.get("ready")) and fresh_probe and gate_ready
        ready = bool(edge_ready) and network_evidence["eligible"] and quality_eligible
        if candidate.get("federationEvidence") is not None:
            ready = ready and bool(observed.get("ready")) and fresh_probe
        if requires_contract and candidate.get("federationEvidence") is None:
            ready = False
        score = 0
        if ready:
            area = request_area or AREA
            regional_priority = candidate.get("priorityByRegion", {}).get(area, candidate.get("priority", 0))
            # Area is the hard locality boundary: a US authority should publish a
            # healthy US relay even when the origin is in CN. Inside one area,
            # capacity is intentionally the dominant signal so clients reach
            # the strongest local edge instead of hairpinning through a remote one.
            capacity_weight = int(RUNTIME_MODEL.get("capacityWeight", CANDIDATE_CAPACITY_WEIGHT))
            local_area_bonus = int(RUNTIME_MODEL.get("localAreaBonus", CANDIDATE_LOCAL_AREA_BONUS))
            priority_weight = int(RUNTIME_MODEL.get("priorityWeight", CANDIDATE_PRIORITY_WEIGHT))
            latency_divisor = max(1, int(RUNTIME_MODEL.get("latencyDivisorMs", CANDIDATE_LATENCY_DIVISOR_MS)))
            latency_cap = max(0, int(RUNTIME_MODEL.get("latencyPenaltyCap", CANDIDATE_LATENCY_PENALTY_CAP)))
            local_node_bonus = int(RUNTIME_MODEL.get("localNodeBonus", CANDIDATE_LOCAL_NODE_BONUS))
            score = score_candidate(
                capacity_mbps=int(candidate.get("capacityMbps", 1)),
                candidate_area=candidate.get("area", candidate["region"]),
                request_area=area,
                priority=int(regional_priority),
                latency_ms=int(observed.get("latencyMs", 0)),
                candidate_id=candidate["id"],
                local_node_id=NODE,
                model=ScoreModel(
                    capacity_weight=capacity_weight,
                    local_area_bonus=local_area_bonus,
                    priority_weight=priority_weight,
                    latency_divisor_ms=latency_divisor,
                    latency_penalty_cap=latency_cap,
                    local_node_bonus=local_node_bonus,
                ),
            ).total
        result.append({
            "id": candidate["id"], "region": candidate["region"],
            "area": candidate.get("area", candidate["region"]), "ip": candidate["ip"],
            "capacityMbps": candidate.get("capacityMbps", 1),
            "endpointType": candidate.get("endpointType", "PublicIP"),
            "gatewayVip": candidate.get("gatewayVip", ""),
            "forwarding": candidate.get("forwarding", {"mode": "DirectGateway"}),
            "paths": candidate.get("paths", {}).get(service, []),
            "federationBound": candidate.get("federationEvidence") is not None,
            "endpointRevision": candidate.get("endpointRevision"),
            "contractRejected": (requires_contract and candidate.get("federationEvidence") is None) or (
                candidate.get("federationEvidence") is not None and (
                not network_evidence["eligible"] or observed.get("endpointRevision") != candidate.get("endpointRevision"))),
            "score": score, "state": "ready" if ready else "unavailable",
            "statusCode": observed.get("statusCode", 0), "latencyMs": observed.get("latencyMs", 0),
            "observedAt": observed.get("observedAt", 0),
            "serviceBackendReady": bool(observed.get("ready")) and fresh_probe and gate_ready,
            "networkEvidence": network_evidence,
            "externalQuality": {**quality, "fresh": quality_fresh,
                                "wouldReject": not quality_ready,
                                "mode": GLOBALPING_QUALITY_MODE},
            "reason": ("ServiceProbeStale" if not fresh_probe else
                       "GlobalPing quality rejected candidate" if not quality_eligible else
                       network_evidence.get("reason", "network evidence rejected candidate")
                       if not network_evidence["eligible"] else
                       observed.get("failure", "") if gate_ready else
                       "configured readiness gate is not satisfied"),
        })
    ordered = stable_rank(result)
    if ROUTING_POLICY.get("regions", {}).get(request_area or AREA):
        ordered.sort(key=lambda item: (item["state"] != "ready",
                                      policy_preference(item, request_area or AREA)))
    return ordered


def stable_selected(service, candidates, request_area=None, timestamp=None):
    """Return a sticky last-known-good candidate with qualified failover.

    Measurement score changes never move a healthy selection. Explicit policy
    preference can restore a recovered primary after the ready and hold windows. A failed selection remains
    the last-known-good answer during the grace and replacement qualification
    windows. This keeps DNS and provider publication on the same stable target.
    """
    timestamp = time.time() if timestamp is None else timestamp
    area = request_area or AREA
    key = (service, area)
    # Transport readiness alone is not sufficient for a new service answer.
    # Brief probe transport failures may retain a previously healthy answer;
    # explicit HTTP failures still withdraw it. Legacy callers without
    # serviceBackendReady retain their previous behaviour.
    ready = [
        item for item in candidates
        if item["state"] == "ready" and item.get("serviceBackendReady", True)
    ]
    by_id = {item["id"]: item for item in candidates}
    with LOCK:
        state = SELECTIONS.get(key)
        if state is None:
            if not ready:
                return None
            selected = dict(ready[0])
            SELECTIONS[key] = {
                "selected": selected["id"], "snapshot": selected,
                "selectedAt": timestamp, "unavailableAt": None,
                "pending": None, "pendingAt": None, "hardFailure": False,
            }
            return selected

        current = by_id.get(state["selected"])
        if ((current and current.get("contractRejected")) or
                (current is None and state.get("snapshot", {}).get("federationBound"))):
            # An explicit source withdrawal, expired contract, or changed endpoint
            # is not a transient probe failure. Never retain its old DNS address.
            if not ready:
                state.update(unavailableAt=timestamp, hardFailure=True, pending=None, pendingAt=None)
                return None
            selected = dict(ready[0])
            state.update(selected=selected["id"], snapshot=selected, selectedAt=timestamp,
                         unavailableAt=None, pending=None, pendingAt=None, hardFailure=False)
            return selected
        if (current and current["state"] == "ready"
                and current.get("serviceBackendReady", True)):
            state.update(snapshot=dict(current), unavailableAt=None, hardFailure=False)
            preferred = min(ready, key=lambda item: policy_preference(item, area))
            if policy_preference(preferred, area) < policy_preference(current, area):
                if state["pending"] != preferred["id"]:
                    state.update(pending=preferred["id"], pendingAt=timestamp)
                if (timestamp - state["pendingAt"] >= CANDIDATE_MIN_READY_SECONDS and
                        timestamp - state["selectedAt"] >= CANDIDATE_MIN_HOLD_SECONDS):
                    state.update(selected=preferred["id"], snapshot=dict(preferred),
                                 selectedAt=timestamp, pending=None, pendingAt=None)
                    return dict(preferred)
            else:
                state.update(pending=None, pendingAt=None)
            return dict(current)

        # Prefer a healthy replacement immediately. If every probe has a
        # transport error, keep the last verified address for a bounded grace
        # period instead of publishing intermittent empty DNS answers. An
        # explicit HTTP failure still withdraws the address immediately.
        if current and current.get("serviceBackendReady") is False:
            if not ready:
                if state["unavailableAt"] is None:
                    state["unavailableAt"] = timestamp
                state.update(pending=None, pendingAt=None)
                if (not current.get("statusCode") and not state.get("hardFailure") and
                        timestamp - state["unavailableAt"] < CANDIDATE_FAILOVER_GRACE_SECONDS):
                    return dict(state["snapshot"])
                if current.get("statusCode"):
                    state["hardFailure"] = True
                return None
            selected = dict(ready[0])
            state.update(selected=selected["id"], snapshot=selected, selectedAt=timestamp,
                         unavailableAt=None, pending=None, pendingAt=None, hardFailure=False)
            return selected

        if state["unavailableAt"] is None:
            state["unavailableAt"] = timestamp
        replacement = ready[0] if ready else None
        if replacement is None:
            state.update(pending=None, pendingAt=None)
            # Missing candidates and expired fabric evidence must have the
            # same bounded retention as a failed service transport probe.
            if timestamp - state["unavailableAt"] >= CANDIDATE_FAILOVER_GRACE_SECONDS:
                return None
            return dict(state["snapshot"])
        if state["pending"] != replacement["id"]:
            state.update(pending=replacement["id"], pendingAt=timestamp)

        grace_elapsed = timestamp - state["unavailableAt"] >= CANDIDATE_FAILOVER_GRACE_SECONDS
        ready_elapsed = timestamp - state["pendingAt"] >= CANDIDATE_MIN_READY_SECONDS
        hold_elapsed = timestamp - state["selectedAt"] >= CANDIDATE_MIN_HOLD_SECONDS
        if grace_elapsed and ready_elapsed and hold_elapsed:
            selected = dict(replacement)
            state.update(selected=selected["id"], snapshot=selected, selectedAt=timestamp,
                         unavailableAt=None, pending=None, pendingAt=None, hardFailure=False)
            return selected
        # Qualification/hold timers may delay the replacement, but must not
        # extend the lifetime of a failed address beyond the grace deadline.
        if grace_elapsed:
            return None
        return dict(state["snapshot"])


def encode_name(name):
    output = bytearray()
    for label in name.rstrip(".").split("."):
        encoded = label.encode("ascii")
        output.append(len(encoded))
        output.extend(encoded)
    output.append(0)
    return bytes(output)


def parse_name(packet, offset):
    labels = []
    while offset < len(packet):
        size = packet[offset]
        offset += 1
        if size == 0:
            return ".".join(labels).lower() + ".", offset
        if size > 63 or offset + size > len(packet):
            raise ValueError("invalid DNS name")
        labels.append(packet[offset:offset + size].decode("ascii"))
        offset += size
    raise ValueError("unterminated DNS name")


def skip_name(packet, offset):
    """Skip a possibly compressed DNS name and return the wire resume offset."""
    while offset < len(packet):
        size = packet[offset]
        offset += 1
        if size == 0:
            return offset
        if size & 0xC0 == 0xC0:
            return offset + 1
        if size > 63 or offset + size > len(packet):
            raise ValueError("invalid DNS name")
        offset += size
    raise ValueError("unterminated DNS name")


def ecs_address(packet, question_end):
    """Return RFC 7871 ECS address when present in an OPT additional RR."""
    try:
        _, _, _, answers, authorities, additional = struct.unpack("!HHHHHH", packet[:12])
        offset = question_end
        for _ in range(answers + authorities + additional):
            offset = skip_name(packet, offset)
            rrtype, _, _, length = struct.unpack("!HHIH", packet[offset:offset + 10])
            offset += 10
            end = offset + length
            if rrtype == 41:
                option = offset
                while option + 4 <= end:
                    code, size = struct.unpack("!HH", packet[option:option + 4])
                    option += 4
                    data = packet[option:option + size]
                    option += size
                    if code != 8 or len(data) < 4:
                        continue
                    family, prefix, _ = struct.unpack("!HBB", data[:4])
                    width = 4 if family == 1 else 16 if family == 2 else 0
                    if not width or prefix > width * 8:
                        continue
                    packed = data[4:] + b"\0" * (width - len(data[4:]))
                    return str(ipaddress.ip_address(packed[:width]))
            offset = end
    except (IndexError, struct.error, ValueError):
        return ""
    return ""


def rr(name, qtype, ttl, data):
    return encode_name(name) + struct.pack("!HHIH", qtype, 1, ttl, len(data)) + data


def matching_authority_zone(name):
    """Return the most-specific configured zone containing a DNS name."""
    return next(
        (zone for zone in AUTHORITY_ZONES if name == zone or name.endswith(f".{zone}")),
        None,
    )


def soa_rr(zone, serial=None):
    if serial is None:
        serial = zone_serial(zone) if zone in AXFR_ZONES else int(time.strftime("%Y%m%d") + "01")
    data = (
        encode_name(NAMESERVERS[0])
        + encode_name(SOA_RNAME)
        + struct.pack("!IIIII", serial, 60, 60, 86400, 30)
    )
    return rr(zone, 6, 300, data)


def zone_nameservers(zone):
    with LOCK:
        primary = list(NAMESERVERS)
    return list(dict.fromkeys([*primary, *SECONDARY_NAMESERVERS_BY_ZONE.get(zone, [])]))


def zone_records(zone):
    """Build the global view transferred to a secondary authority."""
    nameservers = zone_nameservers(zone)
    with LOCK:
        services = dict(SERVICES)
        external = dict(EXTERNAL_RECORDS)
    records = [rr(zone, 2, 300, encode_name(ns)) for ns in nameservers]
    for name, service in sorted(services.items()):
        if matching_authority_zone(name) == zone:
            records.extend(service_address_records(name, service, "GLOBAL"))
    for name in sorted(external):
        if matching_authority_zone(name) == zone:
            records.extend(external_address_records(name, 255))
    return records


def zone_serial(zone, records=None):
    if records is None:
        records = zone_records(zone)
    digest = hashlib.sha256(b"".join(records)).digest()
    with LOCK:
        previous = ZONE_SERIALS.get(zone)
        if previous is None or previous[0] != digest:
            serial = max(int(time.time()) + SOA_SERIAL_UNIX_OFFSET,
                         previous[1] + 1 if previous else 0)
            ZONE_SERIALS[zone] = (digest, serial)
        return ZONE_SERIALS[zone][1]


def soa_serial_from_response(message):
    """Read the first SOA serial from an uncompressed owner/RDATA response."""
    _, _, questions, answers, _, _ = struct.unpack("!HHHHHH", message[:12])
    offset = 12
    for _ in range(questions):
        offset = skip_name(message, offset) + 4
    for _ in range(answers):
        offset = skip_name(message, offset)
        rrtype, _, _, length = struct.unpack("!HHIH", message[offset:offset + 10])
        offset += 10
        end = offset + length
        if rrtype == 6:
            cursor = skip_name(message, offset)
            cursor = skip_name(message, cursor)
            return struct.unpack("!I", message[cursor:cursor + 4])[0]
        offset = end
    raise ValueError("transfer response did not contain SOA")


def xot_query(zone, qtype=251):
    ident = int(time.time_ns()) & 0xFFFF
    query = struct.pack("!HHHHHH", ident, 0, 1, 0, 0, 0) + encode_name(zone) + struct.pack("!HH", qtype, 1)
    host = ROUTE_SNAPSHOT_ENDPOINT.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    port = int(XOT_LISTEN_ADDRESS.rsplit(":", 1)[1])
    context = ssl.create_default_context(cafile=f"{XOT_TLS_DIRECTORY}/ca.crt")
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(f"{XOT_TLS_DIRECTORY}/tls.crt", f"{XOT_TLS_DIRECTORY}/tls.key")
    with socket.create_connection((host, port), timeout=PROBE_RESPONSE_TIMEOUT) as raw:
        with context.wrap_socket(raw, server_hostname=XOT_SERVER_NAME) as connection:
            connection.sendall(struct.pack("!H", len(query)) + query)
            size = connection.recv(2)
            if len(size) != 2:
                raise ValueError("short XoT response")
            expected = struct.unpack("!H", size)[0]
            response = b""
            while len(response) < expected:
                response += connection.recv(expected - len(response))
    return soa_serial_from_response(response)


def xot_sync_loop():
    global XOT_STATUS
    while True:
        try:
            serials = {zone: xot_query(zone) for zone in sorted(AXFR_ZONES)}
            with LOCK:
                XOT_ZONE_SERIALS.update(serials)
                XOT_STATUS = {"lastSuccessfulSync": time.time(), "error": ""}
        except Exception as exc:
            with LOCK:
                XOT_STATUS["error"] = str(exc)
        time.sleep(ROUTE_SNAPSHOT_REFRESH_SECONDS)


def axfr_messages(query, source_ip, authenticated=False):
    """Return RFC 5936 DNS messages for one TCP AXFR, or a DNS error."""
    if len(query) < 12:
        return []
    ident, flags, qdcount = struct.unpack("!HHH", query[:6])
    if qdcount != 1:
        return []
    try:
        name, offset = parse_name(query, 12)
        qtype, qclass = struct.unpack("!HH", query[offset:offset + 4])
    except (ValueError, struct.error):
        return []
    if qtype not in (251, 252):
        return [dns_response(query, source_ip)]
    question = query[12:offset + 4]
    try:
        allowed = authenticated or any(ipaddress.ip_address(source_ip) in cidr for cidr in AXFR_ALLOWED_CIDRS)
    except ValueError:
        allowed = False
    if qclass != 1 or name not in AXFR_ZONES or name not in AUTHORITY_ZONES or not allowed:
        header = struct.pack("!HHHHHH", ident, 0x8000 | (flags & 0x0100) | 5, 1, 0, 0, 0)
        return [header + question]
    records = zone_records(name)
    opening_soa = soa_rr(name, zone_serial(name, records))
    transfer = [opening_soa, *records, opening_soa]
    messages = []
    chunk = []
    size = 12 + len(question)
    for record in transfer:
        if chunk and size + len(record) > 60000:
            header = struct.pack("!HHHHHH", ident, 0x8400 | (flags & 0x0100), 1, len(chunk), 0, 0)
            messages.append(header + question + b"".join(chunk))
            chunk, size = [], 12 + len(question)
        chunk.append(record)
        size += len(record)
    if chunk:
        header = struct.pack("!HHHHHH", ident, 0x8400 | (flags & 0x0100), 1, len(chunk), 0, 0)
        messages.append(header + question + b"".join(chunk))
    return messages


def dns_question_type(query):
    try:
        _, offset = parse_name(query, 12)
        return struct.unpack("!H", query[offset:offset + 2])[0]
    except (ValueError, struct.error):
        return None


def refused_response(query):
    if len(query) < 12:
        return b""
    try:
        _, offset = parse_name(query, 12)
    except ValueError:
        return b""
    if offset + 4 > len(query):
        return b""
    ident, flags = struct.unpack("!HH", query[:4])
    question = query[12:offset + 4]
    return struct.pack("!HHHHHH", ident, 0x8000 | (flags & 0x0100) | 5, 1, 0, 0, 0) + question


def service_address_records(name, service, request_area=None):
    selected = stable_selected(service, ranked(service, request_area), request_area)
    if not selected:
        with LOCK:
            bound = any(candidate.get("federationEvidence") is not None and
                        service in candidate.get("probes", {}) for candidate in CANDIDATES)
            bound = bound or any(key[0] == service and value.get("snapshot", {}).get("federationBound")
                                 for key, value in SELECTIONS.items())
        if bound or requires_federated_contract(service):
            return []  # A literal fallback must not resurrect withdrawn ingress.
        selected = default_candidate(request_area or ROUTING_POLICY.get("defaultRegion", "default"))
    if not selected:
        return []
    records = []
    if selected.get("endpointType") == "HostnameTunnel":
        records.append(rr(name, 5, 30, encode_name(selected["ip"])))
        return records
    address = ipaddress.ip_address(selected["ip"])
    if address.version == 4:
        records.append(rr(name, 1, 30, address.packed))
    return records


def external_address_records(name, qtype):
    """Serve explicitly declared CDN/static records without health-based retargeting."""
    records = []
    for item in EXTERNAL_RECORDS.get(name, []):
        kind = item["type"]
        if kind == "CNAME":
            records.append(rr(name, 5, 30, encode_name(item["value"])))
        elif kind == "A" and qtype in (1, 255):
            records.append(rr(name, 1, 30, ipaddress.IPv4Address(item["value"]).packed))
        elif kind == "AAAA" and qtype in (28, 255):
            records.append(rr(name, 28, 30, ipaddress.IPv6Address(item["value"]).packed))
        elif kind == "TXT" and qtype in (16, 255):
            value = item["value"].encode("utf-8")
            records.append(rr(name, 16, 30, bytes([len(value)]) + value))
    return records


def dns_response(query, source_ip=""):
    if len(query) < 12:
        return b""
    ident, flags, qdcount = struct.unpack("!HHH", query[:6])
    if qdcount != 1:
        return b""
    try:
        name, offset = parse_name(query, 12)
    except ValueError:
        return b""
    if offset + 4 > len(query):
        return b""
    qtype, _ = struct.unpack("!HH", query[offset:offset + 4])
    question = query[12:offset + 4]
    ecs = ecs_address(query, offset + 4) if trusted_ecs_source(source_ip) else ""
    request_area = client_area(ecs or source_ip)
    answers = []
    authorities = []
    rcode = 0
    service = SERVICES.get(name)
    zone = matching_authority_zone(name) if AUTHORITY_ZONES else None
    authoritative = not AUTHORITY_ZONES or zone is not None

    if not authoritative:
        rcode = 5
    elif not AUTHORITY_ZONES:
        # Preserve the original service-name authority model for existing
        # installations until they explicitly configure zones.
        if not service:
            rcode = 3
        elif qtype in (1, 255):
            answers.extend(service_address_records(name, service, request_area))
            if not answers:
                rcode = 2
        elif qtype == 2:
            answers.extend(rr(name, 2, 300, encode_name(ns)) for ns in NAMESERVERS)
        elif qtype == 6:
            answers.append(soa_rr(name))
    else:
        name_exists = service is not None or name == zone or name in EXTERNAL_RECORDS
        if not name_exists:
            rcode = 3
        elif name == zone and qtype == 2:
            answers.extend(rr(zone, 2, 300, encode_name(ns)) for ns in zone_nameservers(zone))
        elif name == zone and qtype == 6:
            answers.append(soa_rr(zone))
        elif name in EXTERNAL_RECORDS:
            answers.extend(external_address_records(name, qtype))
        elif service and qtype in (1, 255):
            answers.extend(service_address_records(name, service, request_area))
        if service and qtype in (1, 255) and not answers:
            # A managed name exists, but its target is temporarily unknown.
            # NODATA plus SOA would make recursive resolvers cache the outage
            # as a negative answer instead of trying another authority.
            rcode = 2
        elif not answers:
            authorities.append(soa_rr(zone))

    response_flags = 0x8000 | (0x0400 if authoritative else 0) | (flags & 0x0100) | rcode
    header = struct.pack("!HHHHHH", ident, response_flags, 1, len(answers), len(authorities), 0)
    return header + question + b"".join(answers) + b"".join(authorities)


class UDPHandler(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        if dns_question_type(data) == 252:
            response = refused_response(data)
            if response:
                sock.sendto(response, self.client_address)
            return
        response = dns_response(data, self.client_address[0])
        if response:
            sock.sendto(response, self.client_address)


class ReusableUDPServer(socketserver.ThreadingUDPServer):
    allow_reuse_address = True


class ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


class XoTServer(ReusableTCPServer):
    def __init__(self, address, handler):
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(f"{XOT_TLS_DIRECTORY}/tls.crt", f"{XOT_TLS_DIRECTORY}/tls.key")
        context.load_verify_locations(f"{XOT_TLS_DIRECTORY}/ca.crt")
        context.verify_mode = ssl.CERT_REQUIRED
        self.tls_context = context
        super().__init__(address, handler)

    def get_request(self):
        connection, address = super().get_request()
        try:
            return self.tls_context.wrap_socket(connection, server_side=True), address
        except Exception:
            connection.close()
            raise


class MTLSHTTPServer(ThreadingHTTPServer):
    def __init__(self, address, handler):
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain("/etc/public-edge-snapshot-tls/tls.crt", "/etc/public-edge-snapshot-tls/tls.key")
        context.load_verify_locations("/etc/public-edge-snapshot-tls/ca.crt")
        context.verify_mode = ssl.CERT_REQUIRED
        super().__init__(address, handler)
        self.socket = context.wrap_socket(self.socket, server_side=True)


class TCPHandler(socketserver.BaseRequestHandler):
    def handle(self):
        length_data = self.request.recv(2)
        if len(length_data) != 2:
            return
        length = struct.unpack("!H", length_data)[0]
        data = b""
        while len(data) < length:
            part = self.request.recv(length - len(data))
            if not part:
                return
            data += part
        for response in axfr_messages(data, self.client_address[0]):
            if response:
                self.request.sendall(struct.pack("!H", len(response)) + response)


class XoTHandler(TCPHandler):
    def handle(self):
        certificate = self.request.getpeercert()
        identities = {
            value for entry in certificate.get("subject", ()) for key, value in entry if key == "commonName"
        }
        identities.update(value for kind, value in certificate.get("subjectAltName", ()) if kind == "DNS")
        allowed = {
            item.get("id", "") for item in XOT_SECONDARIES
        } | {item.get("dnsName", "") for item in XOT_SECONDARIES}
        if not identities.intersection(allowed):
            return
        length_data = self.request.recv(2)
        if len(length_data) != 2:
            return
        length = struct.unpack("!H", length_data)[0]
        data = b""
        while len(data) < length:
            part = self.request.recv(length - len(data))
            if not part:
                return
            data += part
        for response in axfr_messages(data, self.client_address[0], authenticated=True):
            self.request.sendall(struct.pack("!H", len(response)) + response)


def snapshot_payload():
    now = datetime.now(timezone.utc)
    zones = {zone: {"serial": zone_serial(zone)} for zone in sorted(AXFR_ZONES)}
    regional = {}
    for area, declared_order in ROUTING_POLICY.get("regions", {}).items():
        ranked_candidates = ranked(next(iter(SERVICES.values())), area) if SERVICES else []
        by_id = {item["id"]: item for item in ranked_candidates}
        by_ip = {item["ip"]: item for item in ranked_candidates}
        ordered = []
        seen = set()
        for declared in declared_order:
            policy = {"id": declared} if isinstance(declared, str) else declared
            item = by_id.get(policy.get("id")) or by_ip.get(policy.get("ip"))
            if item:
                seen.add(item["id"])
                ordered.append({
                    "id": item["id"], "ip": item["ip"],
                    "region": policy.get("region", item.get("area", item.get("region"))),
                    "healthy": item["state"] == "ready",
                })
            elif policy.get("id") and policy.get("ip"):
                ordered.append({
                    "id": policy["id"], "ip": policy["ip"],
                    "region": policy.get("region", area), "healthy": False,
                })
        ordered.extend({
            "id": item["id"], "ip": item["ip"], "region": item.get("area", item.get("region")),
            "healthy": item["state"] == "ready",
        } for item in ranked_candidates if item["id"] not in seen)
        regional[area] = ordered
    return {
        "schemaVersion": "v1",
        "gitRevision": os.getenv("GIT_REVISION", "unknown"),
        "policyVersion": int(os.getenv("ROUTING_POLICY_VERSION", "1")),
        "generatedAt": now.isoformat().replace("+00:00", "Z"),
        "expiresAt": datetime.fromtimestamp(now.timestamp() + ROUTE_SNAPSHOT_MAX_STALE_SECONDS, timezone.utc).isoformat().replace("+00:00", "Z"),
        "zones": zones,
        "regions": regional,
    }


def snapshot_sync_loop():
    global ROUTE_SNAPSHOT, ROUTE_SNAPSHOT_STATUS
    context = ssl.create_default_context(cafile="/etc/public-edge-snapshot-tls/ca.crt")
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain("/etc/public-edge-snapshot-tls/tls.crt", "/etc/public-edge-snapshot-tls/tls.key")
    public_key = load_public_key("/etc/public-edge-snapshot-public/public-key.pem")
    try:
        with open(ROUTE_SNAPSHOT_STATE_PATH, encoding="utf-8") as stream:
            ROUTE_SNAPSHOT = verify_snapshot(json.load(stream), public_key, max_stale_seconds=ROUTE_SNAPSHOT_MAX_STALE_SECONDS)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    while True:
        try:
            request = urllib.request.Request(ROUTE_SNAPSHOT_ENDPOINT, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, context=context, timeout=PROBE_RESPONSE_TIMEOUT) as response:
                candidate = json.load(response)
            candidate = verify_snapshot(candidate, public_key, current=ROUTE_SNAPSHOT, max_stale_seconds=ROUTE_SNAPSHOT_MAX_STALE_SECONDS)
            atomic_write_json(ROUTE_SNAPSHOT_STATE_PATH, candidate)
            with LOCK:
                ROUTE_SNAPSHOT = candidate
                ROUTE_SNAPSHOT_STATUS = {"revision": candidate["gitRevision"], "lastSuccessfulSync": time.time(), "error": ""}
        except Exception as exc:
            with LOCK:
                ROUTE_SNAPSHOT_STATUS["error"] = str(exc)
        time.sleep(ROUTE_SNAPSHOT_REFRESH_SECONDS)


class HTTPHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/healthz", "/livez"):
            ready = parsed.path == "/livez" or (DNS_READY.is_set() and bundle_is_fresh())
            self.send_response(200 if ready else 503)
            self.end_headers()
            try:
                self.wfile.write(b"ok\n" if ready else b"dns starting\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if (parsed.path == "/v1/route-snapshot" and DNS_TRANSFER_ROLE == "primary"
                and isinstance(self.server, MTLSHTTPServer)):
            try:
                payload = json.dumps(sign_snapshot(snapshot_payload(), load_private_key("/etc/public-edge-snapshot-signing/private-key.pem")), separators=(",", ":")).encode()
            except Exception as exc:
                self.send_error(503, str(exc))
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if parsed.path == "/v1/status":
            with LOCK:
                sync = dict(ROUTE_SNAPSHOT_STATUS)
                snapshot = dict(ROUTE_SNAPSHOT)
                xot_sync = dict(XOT_STATUS)
                transferred = dict(XOT_ZONE_SERIALS)
            last = sync.get("lastSuccessfulSync")
            payload = json.dumps({
                "role": DNS_TRANSFER_ROLE,
                "mode": "managed-idle" if MANAGED_EMPTY and not SERVICES else "active",
                "activeServices": len(SERVICES),
                "serials": {zone: zone_serial(zone) for zone in sorted(AXFR_ZONES)},
                "snapshotRevision": snapshot.get("gitRevision", sync.get("revision", "")),
                "lastSuccessfulSync": last,
                "stalenessSeconds": None if last is None else max(0, int(time.time() - last)),
                "regions": snapshot.get("regions", {}),
                "syncError": sync.get("error", ""),
                "xot": {"serials": transferred, **xot_sync},
            }, separators=(",", ":")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if parsed.path != "/v1/discovery":
            self.send_error(404)
            return
        query = urllib.parse.parse_qs(parsed.query)
        service = query.get("service", [""])[0]
        if service == "db":
            service = "db-" + query.get("mode", [""])[0]
        if service not in set(SERVICES.values()):
            self.send_error(400, "unknown service")
            return
        client = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
        area = client_area(client)
        candidates = ranked(service, area)
        selected_item = stable_selected(service, candidates, area)
        selected = selected_item["id"] if selected_item else ""
        payload = json.dumps({
            "version": 1, "generation": int(time.time() // 10 * 10), "service": service,
            "paths": next((item.get("paths", []) for item in SERVICE_DEFINITIONS.values() if item["service"] == service), []),
            "selected": selected, "ttlSeconds": 30, "servedBy": NODE,
            "client": client, "clientArea": area,
            "candidates": candidates,
            "runtimeModel": RUNTIME_MODEL,
        }, separators=(",", ":")).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "public, max-age=20, stale-while-revalidate=60")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        print("http", self.address_string(), fmt % args, flush=True)


def main():
    DNS_READY.clear()
    try:
        os.unlink(DNS_READY_MARKER)
    except FileNotFoundError:
        pass
    if RECORDS_FILE and not reload_records():
        raise RuntimeError("unable to load record configuration")
    if NAMESERVERS_FILE and not reload_nameservers():
        raise RuntimeError("unable to load nameserver election")
    if CANDIDATES_FILE and not reload_candidates_file():
        raise RuntimeError("unable to load candidate publication")
    for name, records in EXTERNAL_RECORDS.items():
        zone = matching_authority_zone(name)
        if not zone or name == zone or name in SERVICES or not records:
            raise RuntimeError(f"external record {name} conflicts with a zone or managed service")
        if any(item.get("type") not in ("A", "AAAA", "CNAME", "TXT") or
               not item.get("externalCDN") for item in records):
            raise RuntimeError(f"external record {name} requires supported type and externalCDN marker")
        if any(item["type"] == "CNAME" for item in records) and len(records) != 1:
            raise RuntimeError(f"external CNAME {name} must be the only record at its name")
        for item in records:
            if item["type"] == "CNAME":
                encode_name(item["value"])
            elif item["type"] == "A":
                ipaddress.IPv4Address(item["value"])
            elif item["type"] == "TXT":
                if not isinstance(item.get("value"), str) or len(item["value"].encode("utf-8")) > 255:
                    raise RuntimeError(f"external TXT {name} must fit in one DNS character-string")
            else:
                ipaddress.IPv6Address(item["value"])
    if not SERVICE_DEFINITIONS and not EXPLICIT_SERVICE_WITHDRAWAL and not MANAGED_EMPTY:
        raise RuntimeError("SERVICES_JSON must configure at least one public service")
    if not NAMESERVERS:
        raise RuntimeError("NAMESERVERS must configure at least one authoritative nameserver")
    if not CANDIDATES and not KUBERNETES_API:
        raise RuntimeError("no PublicEdge API or CANDIDATES_JSON configured")
    validate_publication_adapters()
    http = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), HTTPHandler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    probe_all()
    publish_edge_statuses()
    publish_default_area()
    threading.Thread(target=probe_loop, daemon=True).start()
    dns_bind = bind_address()
    udp = ReusableUDPServer((dns_bind, DNS_PORT), UDPHandler)
    tcp = ReusableTCPServer((dns_bind, DNS_PORT), TCPHandler)
    threading.Thread(target=udp.serve_forever, daemon=True).start()
    threading.Thread(target=tcp.serve_forever, daemon=True).start()
    if DNS_TRANSFER_ROLE == "primary":
        host, port = XOT_LISTEN_ADDRESS.rsplit(":", 1)
        xot = XoTServer((host, int(port)), XoTHandler)
        threading.Thread(target=xot.serve_forever, daemon=True).start()
        snapshot_host, snapshot_port = ROUTE_SNAPSHOT_LISTEN_ADDRESS.rsplit(":", 1)
        snapshot_server = MTLSHTTPServer((snapshot_host, int(snapshot_port)), HTTPHandler)
        threading.Thread(target=snapshot_server.serve_forever, daemon=True).start()
    elif DNS_TRANSFER_ROLE == "secondary" and ROUTE_SNAPSHOT_ENDPOINT:
        threading.Thread(target=snapshot_sync_loop, daemon=True).start()
        threading.Thread(target=xot_sync_loop, daemon=True).start()
    with open(DNS_READY_MARKER, "w", encoding="utf-8") as marker:
        marker.write("ready\n")
    DNS_READY.set()
    print(f"node={NODE} area={AREA} region={REGION} dns={dns_bind}:{DNS_PORT} http=:{HTTP_PORT}", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
