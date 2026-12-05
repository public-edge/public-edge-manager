# Optional Keploy OSS HTTP capture/replay profile

```sh
python3 qa/keploy/run.py --allow-privileged-docker --output /tmp/new-keploy-run
```

This explicit opt-in runs one-off privileged containers in a disposable local
Docker Linux VM; it mounts tracefs and bpffs inside those containers. It installs
no host daemon and changes no A/B network or Kubernetes configuration. Do not run
it against customer traffic. No kubeconfig, Kubernetes token, real product token
or customer configuration is mounted. The output directory must be new.

Pinned tools: Keploy OSS3.8.2 Linux ARM64 archive SHA256
`bbf45f13e5479ec5ee682c5f6890936af959dfc260da45b1520d613821ef5544`;
Rust1.91 Alpine image digest fixed in run.py. This profile was tested on native
ARM64 Docker Linux6.12 with BTF and tracefs. Other architecture/kernel combinations
require qualification. Containers have `--network none`; the binary is downloaded
before execution, while capture and replay cannot upload to Cloud.

The synthetic Rust app returns HTTP200 after an HTTP dependency request, plus a
404 route. Record starts a synthetic dependency. Replay starts no dependency:
the saved HTTP_CLIENT mock must supply its response. The test records two HTTP
test cases and one dependency mock. Reports and raw failures remain inspectable.

Capture, protocol parsing and replay are distinct gates: successful eBPF attach
alone does not prove a protocol was decoded or replayed. The validated matrix here
is plaintext HTTP/1.1 inbound/outbound, on Rust std TCP. Keploy OSS help advertises
HTTP+MySQL; MySQL was not tested. TLS, Rust rustls/OpenSSL/certificate pinning,
HTTP/2, gRPC, QUIC/mTLS, authoritative DNS and UDP network behavior were not tested.
Keploy's commercial/latest installation documentation must not be used to imply
these capabilities exist in this pinned OSS build. Real DNS/QUIC/health/failover
experiments remain separate acceptance tests.

The initial environment lacked tracefs and was rejected before capture. The
first hand-written fixture also needed per-connection threads for idle readiness
connections and Content-Length response framing rather than waiting for EOF.
Those failed attempts are archived alongside successful runs, not hidden by a
passing rerun. A minimal Alpine image also lacked CA-store tools; the repeatable
profile uses the Rust image, which includes them. No TLS success is inferred.
