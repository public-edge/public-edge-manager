# Isolated API quality checks

This is Python QA tooling, not a product runtime dependency. Create an isolated
API with a synthetic backend and synthetic credentials; never aim fuzzing at a
customer installation or expose a real Kubernetes token to recordings.

```sh
python3.12 -m venv .venv-qa
.venv-qa/bin/pip install -r qa/requirements.txt
NETWORK_QA_ISOLATED=1 .venv-qa/bin/python qa/run_contract.py \
  --url http://127.0.0.1:18480 --expected-target-uid ISOLATED_CM_UID \
  --token-file /private/synthetic-token
```

Schemathesis is pinned to 4.35.0, including resolved dependencies. The runner
requires loopback and explicit isolated mode, runs examples, coverage, fuzzing
and stateful phases, and writes JSON operation/status coverage and JUnit output.
OpenAPI response links must connect plan creation to operation execution and
operation readback; a stateful phase without covered links is not acceptance.
Reports are private because they may contain synthetic request/response bodies.
A schema-fuzz pass verifies HTTP contracts, not network data plane correctness.

Run explicit lifecycle tests alongside generated contracts: read-only preview,
bad/stale ETag refusal without mutation, idempotent replay, conflicting key
reuse, plan expiry, role denial, state restore and exact final readback. Keep
real DNS/QUIC/health withdrawal and failure recovery tests as separate gates.


Positive business actions are checked independently:

```sh
NETWORK_QA_ISOLATED=1 .venv-qa/bin/python qa/lifecycle.py \
  --url http://127.0.0.1:18480 --expected-target-uid ISOLATED_CM_UID \
  --token-file /private/operator.token --reader-token-file /private/reader.token \
  --output qa-report/lifecycle
```

The lifecycle report counts all nine implemented plan actions separately from
HTTP method/path/status coverage. Each has a valid preview, unchanged state
before apply, an accepted operation, exact runtime readback, replay and operation
readback. Bad ETag, missing precondition, conflicting idempotency key and role
refusal are negative cases. A final runtime.restore verifies exact baseline
recovery. Generated 409 responses are not positive domain-action coverage.

The optional `qa/keploy` profile is separate and requires explicit privileged
Docker opt-in. It captures only a synthetic Rust HTTP sample, never this live
product API, because recording Kubernetes Authorization or customer state would
be inappropriate. Its protocol scope does not replace data-plane acceptance.

`isolated-api-contract` uses its own disposable CI kind cluster and dedicated
get/patch-only synthetic ConfigMap identity. It has no B connection and does not
reuse an existing developer cluster. The workflow runs Python QA alongside the
native Rust API; it adds no Python process to a customer's product runtime.

The missing-required-header check remains enabled. Its expected rejection codes
add HTTP428 because the API explicitly returns Precondition Required for absent
If-Match; Schemathesis's generic defaults otherwise flag a correct428 as accepted.
The explicit lifecycle suite independently requires missing Idempotency-Key400
and missing If-Match428, so this adjustment cannot substitute for those semantics.

Only POST /v1/operations also adds412 to positive-data acceptance's expected
responses: a schema-valid repeated operation using a new idempotency key and old
ETag must be refused. This is expected precondition rejection, not positive domain
action coverage. No checks are disabled and400 remains a positive-data failure,
which caught the original text/control-character schema mismatch.
