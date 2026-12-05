#!/usr/bin/env python3
import argparse,json,pathlib,subprocess,time,urllib.request
p=argparse.ArgumentParser();p.add_argument('--private-dir',required=True);a=p.parse_args();r=pathlib.Path(a.private_dir);f=json.loads((r/'fixture.json').read_text())
cmd=['api/publicedge-management/target/debug/publicedge-api','--listen','127.0.0.1:18480','--auth-file',str(r/'auth.json'),'--kubernetes-url',f['kubernetesURL'],'--kubernetes-ca',str(r/'ca.pem'),'--serviceaccount-token-file',str(r/'serviceaccount.token'),'--namespace',f['namespace'],'--runtime-configmap',f['configMap']]
p=subprocess.Popen(cmd,stdout=(r/'api.log').open('w'),stderr=subprocess.STDOUT,start_new_session=True)
for _ in range(80):
 if p.poll() is not None:raise RuntimeError('native API exited; inspect private api.log')
 try:
  with urllib.request.urlopen('http://127.0.0.1:18480/healthz',timeout=1) as q:
   if q.status==200:break
 except OSError:pass
 time.sleep(.25)
else:raise RuntimeError('native API did not become ready')
