#!/usr/bin/env python3
"""Run destructive contract QA only against explicitly isolated loopback fixtures."""
import argparse, json, os, pathlib, subprocess, sys, urllib.parse, urllib.request, uuid
p=argparse.ArgumentParser();p.add_argument('--url',required=True);p.add_argument('--schema',default='api/openapi.yaml');p.add_argument('--token-file',required=True);p.add_argument('--expected-target-uid',required=True);p.add_argument('--report-dir',default='qa-report');p.add_argument('--seed',type=int,default=0);p.add_argument('--seconds',type=int,default=30);a=p.parse_args()
u=urllib.parse.urlparse(a.url)
if u.scheme not in ('http','https') or u.hostname not in ('127.0.0.1','localhost','::1') or os.environ.get('NETWORK_QA_ISOLATED')!='1':
 p.error('requires loopback URL and NETWORK_QA_ISOLATED=1; never target an existing customer installation')
if not 1<=a.seconds<=300:p.error('seconds must be 1..300')
token=pathlib.Path(a.token_file).read_text().strip()
if not token or '\n' in token or '\r' in token:p.error('invalid synthetic QA token')
request=urllib.request.Request(a.url.rstrip('/')+'/v1/status',headers={'Authorization':'Bearer '+token})
with urllib.request.urlopen(request,timeout=10) as response: status=json.load(response)
if status.get('target',{}).get('uid')!=a.expected_target_uid or a.expected_target_uid=='1d337887-140a-4ac6-a960-529277dfbd3c':
 p.error('isolated target UID guard failed; existing PublicEdge runtime is never a QA target')
r=pathlib.Path(a.report_dir);r.mkdir(parents=True,exist_ok=True);r.chmod(0o700)
(r/'isolated-target.json').write_text(json.dumps({'expectedTargetUID':a.expected_target_uid,'observedTargetUID':status['target']['uid'],'guard':'passed'},indent=2))
# Use an env placeholder in config, so the token is absent from argv and tracked files.
config=r/'schemathesis.toml';config.write_text('[auth.openapi.bearerAuth]\nbearer = "${NETWORK_QA_TOKEN}"\n\n[checks.missing_required_header]\nexpected-statuses = [400, 401, 403, 406, 415, 422, 428]\n\n[[operations]]\ninclude-name = "POST /v1/operations"\n[operations.checks.positive_data_acceptance]\nexpected-statuses = ["2xx", "3xx", 401, 403, 404, 409, 412, 429, "5xx"]\n');config.chmod(0o600)
env=os.environ.copy();env['NETWORK_QA_TOKEN']=token
cmd=[str(pathlib.Path(sys.executable).with_name('st')),'--config-file',str(config),'run',a.schema,'--url',a.url,'--phases','examples,coverage,fuzzing,stateful','--max-time',str(a.seconds),'--workers','1','--seed',str(a.seed),'--report','junit,json','--report-dir',str(r)]
def api(method,path,body=None,headers=None):
 h={'Authorization':'Bearer '+token,'Content-Type':'application/json'}|(headers or {})
 req=urllib.request.Request(a.url.rstrip('/')+path,data=None if body is None else json.dumps(body).encode(),method=method,headers=h)
 with urllib.request.urlopen(req,timeout=25) as q:return json.load(q)
backup=api('GET','/v1/runtime/export')
(r/'baseline-runtime.json').write_text(json.dumps(backup,indent=2))
try:
 with (r/'run.log').open('w') as log:
  process=subprocess.Popen(cmd,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
  for line in process.stdout:sys.stdout.write(line);log.write(line);log.flush()
  result=subprocess.CompletedProcess(cmd,process.wait())
finally:
 current=api('GET','/v1/status')
 if current['target']['uid']!=a.expected_target_uid:raise RuntimeError('fixture identity changed; refusing cleanup restore')
 plan=api('POST','/v1/plans',{'action':'runtime.restore','target':current['target'],'parameters':{'backup':backup}})
 operation=api('POST','/v1/operations',{key:plan[key] for key in ('planID','planDigest')},{'If-Match':plan['etag'],'Idempotency-Key':'qa-cleanup-'+str(uuid.uuid4())})
 after=api('GET','/v1/status');restored=after['runtime']==backup['runtime']
 (r/'cleanup.json').write_text(json.dumps({'runtimeRestoredExactly':restored,'operation':operation,'finalTarget':after['target']},indent=2))
 if not restored:raise RuntimeError('fixture cleanup readback mismatch')
raise SystemExit(result.returncode)
