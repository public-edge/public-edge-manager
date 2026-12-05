# Native edgectl

`cli/edgectl` is a Rust binary using kubectl for customer-owned Kubernetes credentials and transport. It does not invoke Python, execute in pods, fetch Secrets, or copy kubeconfig contents. Python's existing in-cluster CLI remains available for compatibility. Build with `cargo build --release --locked` in that directory. The initial acceptance binary targets Linux amd64 on the tested Ubuntu host; macOS, arm64 and older glibc distributions require separate builds and acceptance.

Every call requires explicit `--kubeconfig PATH --context NAME --namespace NAME`. `--configmap` defaults to `public-edge-runtime`. Cluster identity is the UID of `default/service/kubernetes`, shared with the other product CLIs. Kubernetes RBAC must permit reading that Service and the selected runtime ConfigMap. Status additionally reads PublicEdge and Gateway resources; only NotFound is treated as unavailable. Forbidden and other API errors fail the operation without printing raw credential-provider errors. No errors or conflicts are retried.

Supported commands:

- `status` and `doctor [--max-age-seconds 90]`
- `service-register DOMAIN --service NAME [--class web] [--probe-path /] [--probe-host HOST] [--accepted-statuses 200,204]`
- `service-delete DOMAIN` writes a null tombstone, withdrawing a chart-default service too. `service-reset DOMAIN` removes that override, restoring the chart default if any.
- `model-set KEY INTEGER`, `model-unset KEY`. Supported keys: capacityWeight, localAreaBonus, priorityWeight, latencyDivisorMs, latencyPenaltyCap, localNodeBonus. Values are nonnegative integers; latencyDivisorMs must be positive.
- `route-set SERVICE PATH...`, `route-delete SERVICE`. Paths accept JSON values or plain strings, retaining the Python CLI's opaque path semantics.
- `runtime-export`, `runtime-restore FILE`, `runtime-reset --section services|model|routes|all`.

Writes default to Kubernetes server dry-run, followed by readback confirming the live ConfigMap is unchanged. To commit, repeat the same intent with `--apply --expected-cluster-uid UID --expected-configmap-uid UID --expected-resource-version RV`, using the target identity from a current preview. The merge patch contains both ConfigMap UID and exact RV and changes only `data.runtime.json`. A 409 fails; refresh and review instead of silently retrying. Raw read permits a valid backup to repair corrupted runtime JSON. Restore requires the backup's cluster/ConfigMap identity to match the current target. Existing Python backups without clusterUID are deliberately rejected by this native client; export a new native backup first.

Export contains only runtime intent and target identity. Use `umask 077` before redirecting stdout to a backup file. Restore accepts private regular files (no group/other permissions, no symlinks) of at most1MiB, never stdin. Validation runs before any API request. Runtime service/model/routes schema rejects unknown model/definition fields; routes retain opaque path arrays. Keep backups private because customer routing intent may disclose topology.

Example (all placeholders are customer-owned):

```sh
umask 077
edgectl --kubeconfig /path/customer.yaml --context customer --namespace public-edge-system runtime-export > runtime-backup.json
edgectl --kubeconfig /path/customer.yaml --context customer --namespace public-edge-system model-set capacityWeight 11
# Review the server-dry-run JSON before supplying its three exact identities with --apply.
```

`doctor` reports observation age separately from transport/service health. Successful write/readback proves ConfigMap delivery only. Actual DNS UDP/TCP, HTTP/TLS and withdrawal/restoration must be checked independently against the data plane.
