#!/usr/bin/env python3
"""Create a synthetic least-privilege fixture only in the dedicated CI kind."""
import argparse,base64,hashlib,json,os,pathlib,secrets,subprocess
p=argparse.ArgumentParser();p.add_argument('--private-dir',required=True);a=p.parse_args()
context='kind-network-api-qa';ns='publicedge-api-validation';name='public-edge-runtime'
if os.getenv('CI')!='true':p.error('dedicated CI fixture only')
k=['kubectl','--context',context]
def run(args,data=None):return subprocess.check_output(k+args,input=data,text=True)
assert run(['config','current-context']).strip()==context
r=pathlib.Path(a.private_dir).resolve();r.mkdir(parents=True,exist_ok=True);r.chmod(0o700)
objects=[{'apiVersion':'v1','kind':'Namespace','metadata':{'name':ns}}, {'apiVersion':'v1','kind':'ConfigMap','metadata':{'namespace':ns,'name':name},'data':{'runtime.json':json.dumps({'model':{},'routes':{},'services':{}})}},{'apiVersion':'v1','kind':'ServiceAccount','metadata':{'namespace':ns,'name':'api-fixture'}},{'apiVersion':'rbac.authorization.k8s.io/v1','kind':'Role','metadata':{'namespace':ns,'name':'api-fixture'},'rules':[{'apiGroups':[''],'resources':['configmaps'],'resourceNames':[name],'verbs':['get','patch']}]},{'apiVersion':'rbac.authorization.k8s.io/v1','kind':'RoleBinding','metadata':{'namespace':ns,'name':'api-fixture'},'roleRef':{'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':'api-fixture'},'subjects':[{'kind':'ServiceAccount','namespace':ns,'name':'api-fixture'}]}]
run(['apply','-f','-'],json.dumps({'apiVersion':'v1','kind':'List','items':objects}))
cm=json.loads(run(['-n',ns,'get','cm',name,'-o','json']));config=json.loads(run(['config','view','--minify','--raw','-o','json']))['clusters'][0]['cluster']
(r/'ca.pem').write_bytes(base64.b64decode(config['certificate-authority-data']))
(r/'serviceaccount.token').write_text(run(['-n',ns,'create','token','api-fixture','--duration=10m']).strip())
tokens={role:secrets.token_urlsafe(32) for role in ('operator','reader')}
for role,token in tokens.items():(r/(role+'.token')).write_text(token)
(r/'auth.json').write_text(json.dumps({'tokens':[{'subject':'synthetic-'+role,'role':role,'sha256':hashlib.sha256(token.encode()).hexdigest()} for role,token in tokens.items()]}))
(r/'fixture.json').write_text(json.dumps({'namespace':ns,'configMap':name,'targetUID':cm['metadata']['uid'],'kubernetesURL':config['server']},indent=2))
for f in r.iterdir():f.chmod(0o600)
print(json.dumps({'namespace':ns,'configMap':name,'targetUID':cm['metadata']['uid']}))
