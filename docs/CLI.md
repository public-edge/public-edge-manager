# `edgectl` operator guide

`edgectl` is the supported cluster-local CLI. The Helm release creates a
least-privilege CLI Deployment named `<release>-cli`; it can edit only the
runtime ConfigMap and read the status resources needed for inspection.

The examples below assume:

```sh
NAMESPACE=public-edge-system
RELEASE=public-edge-manager
EDGECLI="kubectl -n ${NAMESPACE} exec deploy/${RELEASE}-cli -- edgectl"
```

If your shell does not expand a command stored in a variable as expected, use
the complete `kubectl exec ... -- edgectl` form shown in the README.

## Inspect state

```sh
$EDGECLI status
```

The JSON response contains:

- `runtime.services`: service registrations used by the authority;
- `runtime.model`: runtime scoring overrides;
- `runtime.routes`: service routing metadata;
- `edges`: derived `PublicEdge` specifications and status;
- `gateways`: labelled public-edge Gateways and their current conditions.

If Gateway API is not installed, status still returns runtime and PublicEdge data
with the unavailable Gateway resource listed in `unavailableResources`. Permission
errors are reported as errors, rather than as an empty healthy result.

Run this before and after every mutation. A successful ConfigMap write does not
by itself prove that a service is externally reachable.

## Register and remove a service

```sh
$EDGECLI service-register app.example.com \
  --service app \
  --class web \
  --probe-path /healthz \
  --accepted-statuses 200,401
```

For a delegated DNS name whose TLS endpoint uses a different stable hostname,
set `--probe-host` to that TLS name. The probe still connects to each candidate
edge IP and validates the named endpoint there; DNS continues to publish only
the registered domain. For example, `kube-api.service.example.com` can be
published while probing `kube-api.example.com` with the certificate and SNI
used by clients. Do not register the service until its 443 route is verified.

The domain is normalized to lower case with a trailing dot. `--class` defaults
to `web`, `--probe-path` defaults to `/`, and an omitted
`--accepted-statuses` uses the controller's default success policy.

Invalid DNS names, probe paths, probe hostnames and HTTP status codes are rejected
before state is changed. A resourceVersion conflict fails without overwriting
another operator; inspect status and retry the intended change.

Remove the runtime registration:

```sh
$EDGECLI service-delete app.example.com
```

Runtime service changes are operational overrides. Put durable registrations
in reviewed Helm/GitOps values.

## Override scoring parameters

```sh
$EDGECLI model-set capacityWeight 12
$EDGECLI model-set latencyPenaltyCap 40
$EDGECLI model-unset latencyPenaltyCap
```

Only the model keys below are accepted. Values must be nonnegative JSON integers;
`latencyDivisorMs` must be positive. Booleans, objects, strings and unknown keys
are rejected before any Kubernetes request. The current authority reads these keys:

| Key | Default | Effect |
| --- | ---: | --- |
| `capacityWeight` | 10 | Score added per declared Mbps |
| `localAreaBonus` | 100000 | Hard preference for a candidate in the request Area |
| `priorityWeight` | 1 | Penalty multiplier; a lower candidate priority is better |
| `latencyDivisorMs` | 20 | Milliseconds represented by one latency penalty point |
| `latencyPenaltyCap` | 50 | Maximum latency penalty |
| `localNodeBonus` | 5 | Small bonus when the candidate is the authority's Node |

Other candidate-selection settings, including `failoverGraceSeconds`,
`minReadySeconds`, `minHoldSeconds`, quality mode, and resolver CIDRs, are Helm
configuration and are not runtime `model-set` overrides.

Use GitOps for lasting model changes. Treat `model-set` as a bounded experiment,
record the old value, inspect status, and use `model-unset` to return to the
reviewed default.

## Set routing metadata

Each path argument is parsed as JSON when valid:

```sh
$EDGECLI route-set app \
  '{"via":"canonical-gateway"}' \
  '{"via":"regional-relay","area":"US"}'

$EDGECLI route-delete app
```

Routing metadata describes service paths; it does not configure a router,
Gateway, NAT, or BGP session.

## Developer-local CLI check

The CLI help path does not require cluster credentials:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
edgectl --help
edgectl service-register --help
```

Commands that read or mutate state must run inside the CLI pod because they use
its Kubernetes ServiceAccount token and CA bundle.

## Safe operator walkthrough

1. Run `status` and save the current `runtime` object.
2. Make one service, model, or route change.
3. Run `status` again and confirm the intended runtime delta.
4. Check `PublicEdge` readiness and query authoritative DNS over UDP and TCP.
5. Undo an unsuccessful experiment with the matching `delete` or `unset`
   command.
6. Reconcile successful long-lived changes into GitOps values.

Existing images that do not include the console-script entry point can run the
same CLI as `python3 -m public_edge_manager.edgectl` inside the CLI pod. New images
include the `edgectl` command directly. This does not add local kubeconfig support;
cluster operations still run using the dedicated least-privilege ServiceAccount.

## Runtime recovery and diagnostics

`service-delete DOMAIN` records a tombstone that suppresses a chart-defined
service. `service-reset DOMAIN` removes the runtime override or tombstone and
restores that domain's chart definition, if one exists. Explicitly withdrawing
all chart services keeps the authority running with no service answers, including
after restart. Zone authority records remain available.

`doctor --max-age-seconds 90` reports observation age independently of transport
and service health. A fresh observation may report failed transport or a failed
backend; a stale observation must not be interpreted as current availability.

Export runtime intent to a private file (no Kubernetes Secret or service account
credential is fetched by this command):

```sh
umask 077
$EDGECLI runtime-export > runtime-backup.json
```

Restore uses a preview followed by an explicit apply against the current UID and
resourceVersion. With `kubectl exec`, use `-i` and stdin for a backup on the caller's
machine; a file path is resolved inside the CLI container. The backup target UID,
namespace and ConfigMap name must match the live object. Supply the preview's
resourceVersion to `runtime-restore - --apply --expected-resource-version RV`.
A changed resourceVersion rejects the write; preview again instead of blindly
retrying. Invalid backup JSON never changes the ConfigMap. Restore can repair a
malformed current runtime document after validating the backup and object identity.

`runtime-reset --section services|model|routes|all` also defaults to preview.
Applying requires both `--expected-configmap-uid UID` and
`--expected-resource-version RV` from the preview. Reset removes overrides;
resetting services can therefore restore chart defaults rather than withdraw them.

An API write acknowledgment proves persisted intent only. The authority reads a
projected ConfigMap file, so consumer convergence can follow roughly one to two
minutes later on the tested K3s cluster. Verify UDP/TCP DNS and discovery results.
Routes are discovery metadata; these commands do not program Linux routes or BGP.
Before an upgrade export intent and record its identity; after upgrade read it
back and verify consumers. The chart keeps the runtime ConfigMap on uninstall,
but deleting its namespace or the ConfigMap destroys that state. Full product
uninstall/reinstall still requires separate qualification.
