#!/usr/bin/env python3
"""Optional offline OSS eBPF PoC. No Kubernetes credentials or host DaemonSet."""
import argparse, hashlib, json, os, pathlib, shutil, subprocess, tarfile, time, urllib.request
p=argparse.ArgumentParser();p.add_argument('--output',required=True);p.add_argument('--allow-privileged-docker',action='store_true');a=p.parse_args()
if not a.allow_privileged_docker:p.error('requires an explicit opt-in to temporary privileged containers in a disposable local Docker Linux VM')
r=pathlib.Path(a.output).resolve()
if r.exists():p.error('output must be new, to preserve previous recordings and failures')
r.mkdir(mode=0o700,parents=True);(r/'bin').mkdir();(r/'poc').mkdir()
url='https://github.com/keploy/keploy/releases/download/v3.8.2/keploy_linux_arm64.tar.gz'
archive=r/'keploy-v3.8.2-linux-arm64.tar.gz';urllib.request.urlretrieve(url,archive)
assert hashlib.sha256(archive.read_bytes()).hexdigest()=='bbf45f13e5479ec5ee682c5f6890936af959dfc260da45b1520d613821ef5544'
with tarfile.open(archive) as t:
 data=t.extractfile('keploy').read();(r/'bin/keploy').write_bytes(data);(r/'bin/keploy').chmod(0o700)
shutil.copyfile(pathlib.Path(__file__).with_name('sample.rs'),r/'sample.rs')
image='rust:1.91-alpine@sha256:45c1c35cd364b8055e9e86f8ecd3e8c874b2dcb658d8a4f94b5d111aa0d651a2'
base=['docker','run','--platform','linux/arm64','--network','none','-v',f'{r}:/qa','-w','/qa']
subprocess.run(base+['--rm',image,'sh','-c','test "$(uname -m)" = aarch64 && rustc -O sample.rs -o sample'],check=True)
common=['--privileged','-e','KEPLOY_DISABLETELE=true','-e','CI=true']
mount='mkdir -p /sys/kernel/tracing /sys/fs/bpf; mount -t tracefs nodev /sys/kernel/tracing; mount -t bpf bpf /sys/fs/bpf; cd /qa/poc; '
name='network-keploy-'+str(os.getpid())
record=base+common+['--name',name,image,'sh','-c',mount+'/qa/sample dependency >/qa/dependency.log 2>&1 & cd /qa/poc; /qa/bin/keploy record -c "/qa/sample app" --record-timer 20s --disable-ansi --in-ci > /qa/record.log 2>&1']
try:
 proc=subprocess.Popen(record)
 deadline=time.monotonic()+45
 while time.monotonic()<deadline:
  if proc.poll() is not None:raise RuntimeError('record exited before readiness; inspect record.log')
  if (r/'record.log').exists() and 'agent is ready to record' in (r/'record.log').read_text():break
  time.sleep(.25)
 else:raise RuntimeError('record readiness timeout')
 subprocess.run(['docker','exec',name,'sh','-c','wget -qO- http://127.0.0.1:18443/v1/sample; wget -qO- http://127.0.0.1:18443/v1/missing || true'],stdout=(r/'client.log').open('w'),stderr=subprocess.STDOUT,check=True)
 if proc.wait(timeout=40):raise RuntimeError('record failed; inspect record.log')
finally:
 subprocess.run(['docker','rm','-f',name],capture_output=True)
# No dependency process is started on replay. Network-none also rules out Cloud
# upload and a hidden live upstream satisfying the mock.
replay=base+common+['--rm',image,'sh','-c',mount+'/qa/bin/keploy test -c "/qa/sample app" --delay 2 --health-path /v1/missing --health-poll-timeout 10s --api-timeout 10 --disable-ansi --skip-coverage > /qa/replay.log 2>&1']
result=subprocess.run(replay,timeout=60)
(r/'result.json').write_text(json.dumps({'version':'OSS3.8.2','architecture':'LinuxARM64','recording':'incomingHTTP200and404 plus outgoingHTTPdependency','replayExitCode':result.returncode,'externalNetwork':'none','liveDependencyDuringReplay':False,'TLS':'not tested','QUICmTLS_DNS_UDP':'not tested; not implied by eBPF capture'},indent=2))
raise SystemExit(result.returncode)
