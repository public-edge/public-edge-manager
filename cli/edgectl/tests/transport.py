#!/usr/bin/env python3
"""Behavioral acceptance against a stateful fake kubectl, never a cluster."""
import json, os, pathlib, subprocess, sys, tempfile, time
binary=str(pathlib.Path(sys.argv[1]).resolve())
with tempfile.TemporaryDirectory() as tmp:
    root=pathlib.Path(tmp); state=root/'state.json'; calls=root/'calls'; mode=root/'mode'
    original={'metadata':{'uid':'cm-uid','resourceVersion':'10'},'data':{'runtime.json':json.dumps({'services':{'test.example.':{'service':'test','class':'web','probePath':'/'}},'model':{},'routes':{}}),'unrelated':'preserved'}}
    state.write_text(json.dumps(original));mode.write_text('normal')
    fake=root/'kubectl';fake.write_text('''#!/usr/bin/env python3
import json,os,pathlib,sys,time,subprocess
r=pathlib.Path(os.environ['FIXTURE']); a=sys.argv[1:]; mode=(r/'mode').read_text();
with (r/'calls').open('a') as f:f.write(json.dumps(a)+'\\n')
if mode=='hang':time.sleep(40)
if mode=='orphan':subprocess.Popen([sys.executable,'-c','import time;time.sleep(40)']);sys.exit(0)
obj=json.loads((r/'state.json').read_text())
if 'service' in a: print(json.dumps({'metadata':{'uid':'cluster-uid'}}))
elif '--raw' in a:
 if mode=='forbidden': print('Error from server (Forbidden): sensitive-token-canary',file=sys.stderr);sys.exit(1)
 if mode=='missing': print('Error from server (NotFound)',file=sys.stderr);sys.exit(1)
 print(json.dumps({'items':[]}))
elif 'patch' in a:
 p=json.load(sys.stdin)
 if mode=='conflict' or p['metadata']!={k:obj['metadata'][k] for k in ['uid','resourceVersion']}:
  print('Error from server (Conflict)',file=sys.stderr);sys.exit(1)
 obj['data'].update(p['data'])
 if '--dry-run=server' not in a:
  obj['metadata']['resourceVersion']=str(int(obj['metadata']['resourceVersion'])+1);(r/'state.json').write_text(json.dumps(obj))
 print(json.dumps(obj))
else: print(json.dumps(obj))
''');fake.chmod(0o700)
    env={**os.environ,'PATH':str(root)+os.pathsep+os.environ['PATH'],'FIXTURE':tmp}
    base=[binary,'--kubeconfig','-customer-path','--context','customer','--namespace','public-edge-system']
    def run(*args,ok=True):
        p=subprocess.run(base+list(args),env=env,capture_output=True,text=True,timeout=36)
        assert (p.returncode==0)==ok,(args,p.returncode,p.stdout,p.stderr)
        assert 'sensitive-token-canary' not in p.stderr
        return json.loads(p.stdout) if ok else p.stderr
    def current():return json.loads(state.read_text())
    def guard():
        o=current();return ['--apply','--expected-cluster-uid','cluster-uid','--expected-configmap-uid','cm-uid','--expected-resource-version',o['metadata']['resourceVersion']]
    # Invalid intent, missing identity and invalid/private-file backup fail before transport.
    for args in [('model-set','latencyDivisorMs','0'),('model-set','capacityWeight','2','--apply'),('service-delete','bad/name')]:
        before=calls.read_text() if calls.exists() else '';run(*args,ok=False);assert (calls.read_text() if calls.exists() else '')==before
    out=run('status');assert out['target']['clusterUID']=='cluster-uid'
    assert all(any(x=='--kubeconfig=-customer-path' for x in json.loads(line)) for line in calls.read_text().splitlines())
    preview=run('model-set','capacityWeight','11');assert preview['delivery']=='server-dry-run' and current()==original
    run('model-set','capacityWeight','11',*guard());assert json.loads(current()['data']['runtime.json'])['model']['capacityWeight']==11
    # Every write operates the same CAS-protected ConfigMap-only API path.
    run('service-delete','test.example',*guard());assert json.loads(current()['data']['runtime.json'])['services']['test.example.'] is None
    run('service-reset','test.example',*guard());assert 'test.example.' not in json.loads(current()['data']['runtime.json'])['services']
    run('service-register','test.example','--service','test','--probe-host','Test.Example','--accepted-statuses','200,204',*guard())
    run('route-set','test','private-path','{"edge":"test"}',*guard());assert json.loads(current()['data']['runtime.json'])['routes']['test'][0]=='private-path'
    run('route-delete','test',*guard());run('model-unset','capacityWeight',*guard())
    backup=run('runtime-export');file=root/'backup.json';file.write_text(json.dumps(backup));file.chmod(0o600)
    run('runtime-reset','--section','all',*guard());assert json.loads(current()['data']['runtime.json'])=={'services':{},'model':{},'routes':{}}
    run('runtime-restore',str(file),*guard());assert json.loads(current()['data']['runtime.json'])==backup['runtime']
    assert current()['data']['unrelated']=='preserved'
    before=current();mode.write_text('conflict');assert 'Conflict' in run('model-set','capacityWeight','1',*guard(),ok=False);assert current()==before
    mode.write_text('forbidden');assert 'Forbidden' in run('status',ok=False)
    mode.write_text('missing');assert run('status')['unavailableResources']==['publicedges','gateways']
    mode.write_text('normal');file.chmod(0o644);before=calls.read_text();run('runtime-restore',str(file),ok=False);assert calls.read_text()==before
    # Credential plugins and inherited stdout pipes cannot hold the CLI indefinitely.
    for stuck in ['hang','orphan']:
        mode.write_text(stuck);start=time.monotonic();err=run('status',ok=False);assert 'timeout' in err and 29<time.monotonic()-start<35
    print('transport acceptance passed: validation/CAS/dry-run/tombstone/reset/restore/Forbidden/404/timeout')
