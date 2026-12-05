#!/usr/bin/env python3
"""Actual API Helm Pod delivery and externally owned data/credential retention."""
import argparse,base64,hashlib,json,os,pathlib,secrets,ssl,subprocess,time,urllib.request,urllib.error,uuid
p=argparse.ArgumentParser();p.add_argument('--image',required=True);p.add_argument('--kubeconfig',required=True);p.add_argument('--output',required=True);p.add_argument('--external-identity',action='store_true');a=p.parse_args()
out=pathlib.Path(a.output);out.mkdir(parents=True,exist_ok=False);out.chmod(0o700);private=out/'private';private.mkdir(mode=0o700)
root=pathlib.Path(__file__).resolve().parents[2];ns='delivery-helm-api-'+uuid.uuid4().hex[:8];release='api';deployment='api-publicedge-api';events=[];created=False;installed=False;forward=None
kc=['kubectl','--kubeconfig',a.kubeconfig,'--context','kind-pillars-infra-acceptance'];hc=['helm','--kubeconfig',a.kubeconfig,'--kube-context','kind-pillars-infra-acceptance']
def run(args,**kw):return subprocess.run(args,check=True,capture_output=True,**kw)
def kube(*args,**kw):return run(kc+list(args),**kw)
def helm(*args,**kw):return run(hc+list(args),**kw)
def put(name,value):
 f=private/name;f.write_bytes(value if isinstance(value,bytes) else value.encode());f.chmod(0o600);return f
operator=secrets.token_urlsafe(36);reader=secrets.token_urlsafe(36)
def auth(token):return json.dumps({'tokens':[{'sha256':hashlib.sha256(token.encode()).hexdigest(),'subject':'fixture-owner','role':'operator'},{'sha256':hashlib.sha256(reader.encode()).hexdigest(),'subject':'fixture-reader','role':'reader'}]})
def apply(d):return kube('apply','-f','-',input=json.dumps(d).encode())
def secret(name,data):return {'apiVersion':'v1','kind':'Secret','metadata':{'name':name,'namespace':ns},'data':{k:base64.b64encode(v if isinstance(v,bytes) else v.encode()).decode() for k,v in data.items()}}
def owner():
 values={}
 for kind,name in [('cm','runtime'),('secret','customer-auth'),('secret','customer-tls')]+([('sa','customer-api'),('secret','customer-registry')] if a.external_identity else []):
  d=json.loads(kube('-n',ns,'get',kind,name,'-o','json').stdout);values[kind+'/'+name]={'uid':d['metadata']['uid'],'dataSha256':hashlib.sha256(json.dumps(d.get('data',{}) if kind!='sa' else {'automount':d.get('automountServiceAccountToken'),'pullSecrets':d.get('imagePullSecrets')},sort_keys=True).encode()).hexdigest()}
 return values
def wait(fn,limit=40):
 end=time.monotonic()+limit;last=None
 while time.monotonic()<end:
  try:return fn()
  except Exception as e:last=e;time.sleep(.5)
 raise AssertionError(str(last))
base='https://127.0.0.1:18643';context=None
def call(method='GET',path='/v1/status',body=None,headers=None,token=None,expected=200):
 token=operator if token is None else token
 req=urllib.request.Request(base+path,data=None if body is None else json.dumps(body).encode(),method=method,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'}|(headers or {}))
 try:
  with urllib.request.urlopen(req,context=context,timeout=5) as r:code=r.status;value=json.load(r)
 except urllib.error.HTTPError as r:code=r.code;value=json.load(r)
 assert code==expected,(path,code,value);return value

def connect():
 global forward
 if forward is not None:forward.terminate();forward.wait(timeout=5)
 forward=subprocess.Popen(kc+['-n',ns,'port-forward','deployment/'+deployment,'18643:8443','--address','127.0.0.1'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 return wait(call)
try:
 nodes=json.loads(kube('get','nodes','-o','json').stdout)['items'];assert len(nodes)==1 and nodes[0]['metadata']['name']=='pillars-infra-acceptance-control-plane'
 assert any(c['type']=='Ready' and c['status']=='True' for c in nodes[0]['status']['conditions']),'foundation not ready'
 ip=next(x['address'] for x in nodes[0]['status']['addresses'] if x['type']=='InternalIP')
 # Import exactly the specified immutable image into the owned kind node.
 inspect=json.loads(run(['docker','image','inspect',a.image]).stdout)[0];digest=inspect['RepoDigests'][0].split('@')[1]
 export=subprocess.Popen(['docker','image','save',a.image],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
 imported=run(['docker','exec','-i','pillars-infra-acceptance-control-plane','ctr','--namespace','k8s.io','images','import','--digests','-'],stdin=export.stdout,timeout=120);export.stdout.close();assert export.wait(timeout=20)==0
 (out/'image-import.log').write_bytes(imported.stdout+imported.stderr)
 source_tag=inspect['RepoTags'][0]
 if '.' not in source_tag.split('/')[0] and ':' not in source_tag.split('/')[0]:source_tag='docker.io/'+source_tag
 digest_ref='docker.io/pillars-local/publicedge-api@'+digest
 run(['docker','exec','pillars-infra-acceptance-control-plane','ctr','--namespace','k8s.io','images','tag',source_tag,digest_ref])
 run(['docker','exec','pillars-infra-acceptance-control-plane','crictl','inspecti',digest_ref])
 kube('create','namespace',ns);created=True
 run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(private/'ca.key'),'-out',str(private/'ca.crt'),'-days','1','-subj','/CN=Pillars Helm synthetic CA','-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign,cRLSign','-addext','subjectKeyIdentifier=hash'])
 run(['openssl','req','-new','-newkey','rsa:2048','-nodes','-keyout',str(private/'tls.key'),'-out',str(private/'tls.csr'),'-subj','/CN=localhost'])
 put('extensions',f'subjectAltName=DNS:localhost,IP:127.0.0.1,IP:{ip}\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n')
 run(['openssl','x509','-req','-in',str(private/'tls.csr'),'-CA',str(private/'ca.crt'),'-CAkey',str(private/'ca.key'),'-set_serial','2','-out',str(private/'tls.crt'),'-days','1','-extfile',str(private/'extensions')])
 for f in private.iterdir():f.chmod(0o600)
 apply(secret('customer-auth',{'auth.json':auth(operator)}));apply(secret('customer-tls',{'tls.crt':(private/'tls.crt').read_bytes(),'tls.key':(private/'tls.key').read_bytes()}))
 apply({'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'runtime','namespace':ns},'data':{'runtime.json':'{"services":{},"model":{},"routes":{}}'}})
 values={'image':{'repository':'docker.io/pillars-local/publicedge-api','digest':digest,'pullPolicy':'Never'},'auth':{'existingSecret':'customer-auth'},'tls':{'existingSecret':'customer-tls'},'target':{'runtimeConfigMap':'runtime'},'service':{'type':'NodePort','port':8443,'nodePort':31643}}
 if a.external_identity:
  apply({'apiVersion':'v1','kind':'ServiceAccount','metadata':{'name':'customer-api','namespace':ns},'automountServiceAccountToken':False})
  registry=secret('customer-registry',{'.dockerconfigjson':'{"auths":{}}'});registry['type']='kubernetes.io/dockerconfigjson';apply(registry)
  values['serviceAccount']={'create':False,'name':'customer-api'};values['imagePullSecrets']=[{'name':'customer-registry'}]
 vf=put('values.json',json.dumps(values));chart=str(root/'charts/publicedge-api')
 helm('install',release,chart,'-n',ns,'-f',str(vf),'--wait','--timeout','120s');installed=True
 context=ssl.create_default_context(cafile=str(private/'ca.crt'));context.minimum_version=ssl.TLSVersion.TLSv1_3
 state=connect();assert call(path='/openapi.json')['servers'][0]['url']=='/';uid=state['target']['uid'];events.append({'phase':'real-helm-pod','targetUID':uid,'imageDigest':digest})
 pod=json.loads(kube('-n',ns,'get','pods','-l','app.kubernetes.io/name='+deployment,'-o','json').stdout)['items'][0]
 if a.external_identity:assert pod['spec']['serviceAccountName']=='customer-api' and pod['spec']['imagePullSecrets']==[{'name':'customer-registry'}]
 assert pod['spec']['securityContext']['runAsUser']==65532 and pod['spec']['containers'][0]['securityContext']['readOnlyRootFilesystem']
 put('operator.token',operator);put('reader.token',reader)
 q=run([os.sys.executable,str(root/'qa/lifecycle.py'),'--url',base,'--token-file',str(private/'operator.token'),'--reader-token-file',str(private/'reader.token'),'--expected-target-uid',uid,'--output',str(out/'actions')],env=dict(os.environ,NETWORK_QA_ISOLATED='1',SSL_CERT_FILE=str(private/'ca.crt')));(out/'actions.log').write_bytes(q.stdout+q.stderr)
 cli=run(['docker','run','--rm','--pull=never','--network','kind','--user',f'{os.getuid()}:{os.getgid()}','-v',f'{private}:/fixture:ro','--entrypoint','/usr/local/bin/edgectl-http',a.image,'--endpoint',f'https://{ip}:31643','--token-file','/fixture/operator.token','--ca-file','/fixture/ca.crt','status']);assert json.loads(cli.stdout)['target']['uid']==uid;events.append({'phase':'native-http-cli-over-nodeport','targetUID':uid})
 calls=json.loads((out/'actions/calls.json').read_text());last=next(x for x in reversed(calls) if x['method']=='POST' and x['path']=='/v1/operations' and x['status']==202)
 def replay():
  value=call('POST','/v1/operations',last['request'],last['headers']);assert value['operationID']==last['response']['operationID'];return value
 # Replacing a projected authentication Secret revokes the previous key, without
 # restarting or modifying the API Pod. Bound the kubelet projection interval.
 revoked=operator;operator=secrets.token_urlsafe(36);apply(secret('customer-auth',{'auth.json':auth(operator)}));put('operator.token',operator)
 wait(lambda:call(token=revoked,expected=401),limit=120);wait(call,limit=10)
 assert json.loads(kube('-n',ns,'get','pods','-l','app.kubernetes.io/name='+deployment,'-o','json').stdout)['items'][0]['metadata']['uid']==pod['metadata']['uid']
 events.append({'phase':'real-projected-secret-revocation','oldToken':401,'newToken':200,'podUnchanged':True})
 retained=owner()
 helm('upgrade',release,chart,'-n',ns,'--reuse-values','--set','resources.requests.cpu=30m','--wait','--timeout','120s');connect();replay();assert owner()==retained;events.append({'phase':'helm-upgrade','ownerDataAndSecretsRetained':True,'oldReceiptReplayed':True})
 kube('-n',ns,'rollout','restart','deployment/'+deployment);kube('-n',ns,'rollout','status','deployment/'+deployment,'--timeout=120s');connect();replay();assert owner()==retained;events.append({'phase':'api-restart','oldReceiptReplayed':True})
 forward.terminate();forward.wait(timeout=5);forward=None
 helm('uninstall',release,'-n',ns,'--wait','--timeout','120s');installed=False;assert owner()==retained;events.append({'phase':'helm-uninstall','externalRuntimeAndSecretsRetained':True})
 helm('install',release,chart,'-n',ns,'-f',str(vf),'--wait','--timeout','120s');installed=True;connect();replay();assert owner()==retained;events.append({'phase':'helm-reinstall','sameOwnerIdentities':True,'oldReceiptReplayed':True})
 (out/'summary.json').write_text(json.dumps({'passed':True,'events':events,'ownerUIDsAndDataHashes':retained,'limitations':['Component Helm/API/credential lifecycle, not full-product install/uninstall','Registry-secret reference is delivered, but this test uses a preloaded image and does not claim authenticated private-registry pull','API native Rust HTTP path and real Kubernetes projected identity verified; runtime DNS/QUIC consumer acceptance is separate','API upgrades intentionally Recreate and have an availability interruption']},indent=2));print('PASS real API Helm Pod/NodePort/nativeCLI/9actions/Secret rotation/upgrade/restart/uninstall-retain/reinstall receipt')
finally:
 if forward is not None:forward.terminate();forward.wait(timeout=5)
 if created:
  logs=subprocess.run(kc+['-n',ns,'logs','deployment/'+deployment],capture_output=True);(out/'pod.log').write_bytes(logs.stdout+logs.stderr)
 if created:subprocess.run(hc+['uninstall',release,'-n',ns,'--wait','--timeout','120s'],capture_output=True)
 if created:kube('delete','namespace',ns,'--wait=false')
 for f in ['operator.token','reader.token']:(private/f).unlink(missing_ok=True)
 (out/'phases.json').write_text(json.dumps(events,indent=2))
