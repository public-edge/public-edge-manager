#!/usr/bin/env python3
"""Scoped native TLS API -> real disposable Kubernetes CM -> HTTP-only CLI."""
import argparse, base64, hashlib, json, os, pathlib, secrets, socket, ssl, subprocess, time, urllib.request, urllib.error
import yaml
p=argparse.ArgumentParser();p.add_argument('--image',required=True);p.add_argument('--kubeconfig',required=True);p.add_argument('--output',required=True);a=p.parse_args()
out=pathlib.Path(a.output);out.mkdir(parents=True,exist_ok=False);out.chmod(0o700);private=out/'private';private.mkdir(mode=0o700)
root=pathlib.Path(__file__).resolve().parents[2];ns='delivery-pe-idle-'+str(os.getpid());name='pillars-native-api-'+str(os.getpid());events=[];created=False;started=False
kc=['kubectl','--kubeconfig',a.kubeconfig,'--context','kind-pillars-infra-acceptance']
def run(args,**kw):return subprocess.run(args,check=True,capture_output=True,**kw)
def kube(*args,**kw):return run(kc+list(args),**kw)
def put(name,data):
 f=private/name;t=private/(name+'.new');t.write_bytes(data if isinstance(data,bytes) else data.encode());t.chmod(0o600);t.replace(f)
def issue(serial):
 run(['openssl','req','-new','-newkey','rsa:2048','-nodes','-keyout',str(private/'tls.key.new'),'-out',str(private/'tls.csr'),'-subj','/CN=localhost'])
 (private/'extensions').write_text('subjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n')
 run(['openssl','x509','-req','-in',str(private/'tls.csr'),'-CA',str(private/'ca.crt'),'-CAkey',str(private/'ca.key'),'-set_serial',str(serial),'-out',str(private/'tls.crt.new'),'-days','1','-extfile',str(private/'extensions')])
 for k in ['tls.key','tls.crt']:
  f=private/(k+'.new');f.chmod(0o600);f.replace(private/k)
operator=secrets.token_urlsafe(36);reader=secrets.token_urlsafe(36)
def auth_config(token):return json.dumps({'tokens':[{'sha256':hashlib.sha256(token.encode()).hexdigest(),'role':'operator','subject':'fixture-owner'},{'sha256':hashlib.sha256(reader.encode()).hexdigest(),'role':'reader','subject':'fixture-reader'}]})
put('operator.token',operator);put('reader.token',reader);put('auth.json',auth_config(operator))
run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(private/'ca.key'),'-out',str(private/'ca.crt'),'-days','1','-subj','/CN=Pillars synthetic acceptance CA','-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign,cRLSign','-addext','subjectKeyIdentifier=hash'])
issue(2)
context=ssl.create_default_context(cafile=str(private/'ca.crt'));context.minimum_version=ssl.TLSVersion.TLSv1_3
base='https://127.0.0.1:18543'
def call(path='/v1/status',token=operator,expected=200):
 req=urllib.request.Request(base+path,headers={'Authorization':'Bearer '+token})
 try:
  with urllib.request.urlopen(req,context=context,timeout=5) as r:code=r.status;value=json.load(r)
 except urllib.error.HTTPError as r:code=r.code;value=json.load(r)
 assert code==expected,(path,code,value);return value
def wait(fn,limit=40):
 end=time.monotonic()+limit;last=None
 while time.monotonic()<end:
  try:return fn()
  except Exception as e:last=e;time.sleep(.5)
 raise AssertionError(str(last))
def serial():
 with socket.create_connection(('127.0.0.1',18543),timeout=3) as s:
  with context.wrap_socket(s,server_hostname='localhost') as t:return int(t.getpeercert()['serialNumber'],16)
try:
 nodes=json.loads(kube('get','nodes','-o','json').stdout)['items'];assert len(nodes)==1 and nodes[0]['metadata']['name']=='pillars-infra-acceptance-control-plane','wrong lab identity'
 ip=next(x['address'] for x in nodes[0]['status']['addresses'] if x['type']=='InternalIP')
 kube('create','namespace',ns);created=True
 target={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'runtime','namespace':ns},'data':{'runtime.json':'{"services":{},"routes":{},"model":{}}'}}
 sa={'apiVersion':'v1','kind':'ServiceAccount','metadata':{'name':'api','namespace':ns}}
 role={'apiVersion':'rbac.authorization.k8s.io/v1','kind':'Role','metadata':{'name':'api','namespace':ns},'rules':[{'apiGroups':[''],'resources':['configmaps'],'resourceNames':['runtime'],'verbs':['get','patch']}]}
 binding={'apiVersion':'rbac.authorization.k8s.io/v1','kind':'RoleBinding','metadata':{'name':'api','namespace':ns},'roleRef':{'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':'api'},'subjects':[{'kind':'ServiceAccount','name':'api','namespace':ns}]}
 kube('apply','-f','-',input=json.dumps({'apiVersion':'v1','kind':'List','items':[target,sa,role,binding]}).encode())
 uid=json.loads(kube('-n',ns,'get','cm','runtime','-o','json').stdout)['metadata']['uid']
 put('sa.token',kube('-n',ns,'create','token','api','--duration=1h').stdout.strip())
 config=yaml.safe_load(kube('config','view','--raw','--flatten','--minify','-o','yaml').stdout)
 put('kube.ca',base64.b64decode(config['clusters'][0]['cluster']['certificate-authority-data']))
 run(['docker','run','-d','--pull=never','--name',name,'--user',f'{os.getuid()}:{os.getgid()}','--network','kind','--cpus','0.5','--memory','128m','-p','127.0.0.1:18543:8443','-v',f'{private}:/fixture:ro',a.image,'--listen','0.0.0.0:8443','--tls-cert','/fixture/tls.crt','--tls-key','/fixture/tls.key','--auth-file','/fixture/auth.json','--kubernetes-url',f'https://{ip}:6443','--kubernetes-ca','/fixture/kube.ca','--serviceaccount-token-file','/fixture/sa.token','--namespace',ns,'--runtime-configmap','runtime']);started=True
 state=wait(call);assert state['target']['uid']==uid;events.append({'phase':'native-tls-real-kubernetes','targetUID':uid,'serial':serial()})
 for resource in ['secrets','configmaps/foreign']:
  result=subprocess.run(kc+['auth','can-i','get',resource,'-n',ns,'--as',f'system:serviceaccount:{ns}:api'],capture_output=True,text=True);assert result.stdout.strip()=='no',(resource,result.stdout);events.append({'denied':resource})
 env=dict(os.environ,NETWORK_QA_ISOLATED='1',SSL_CERT_FILE=str(private/'ca.crt'))
 q=run([os.sys.executable,str(root/'qa/lifecycle.py'),'--url',base,'--token-file',str(private/'operator.token'),'--reader-token-file',str(private/'reader.token'),'--expected-target-uid',uid,'--output',str(out/'actions')],env=env)
 (out/'lifecycle.log').write_bytes(q.stdout+q.stderr)
 cli=run(['docker','exec',name,'/usr/local/bin/edgectl-http','--endpoint','https://127.0.0.1:8443','--token-file','/fixture/operator.token','--ca-file','/fixture/ca.crt','status']);assert json.loads(cli.stdout)['target']['uid']==uid;events.append({'phase':'native-http-cli','targetUID':uid})
 # TLS1.2 is rejected even if reqwest pulls TLS1.2 support into the dependency graph.
 old=ssl.create_default_context(cafile=str(private/'ca.crt'));old.minimum_version=ssl.TLSVersion.TLSv1_2;old.maximum_version=ssl.TLSVersion.TLSv1_2
 try:
  with urllib.request.urlopen(base+'/healthz',context=old,timeout=3):pass
 except (ssl.SSLError,urllib.error.URLError):events.append({'phase':'tls12-rejected'})
 else:raise AssertionError('TLS1.2 accepted')
 revoked=operator;operator=secrets.token_urlsafe(36);put('auth.json',auth_config(operator));put('operator.token',operator)
 wait(lambda:call(token=revoked,expected=401),limit=8);wait(lambda:call(token=operator),limit=8);events.append({'phase':'auth-rotated-without-restart','oldToken':401,'newToken':200})
 put('auth.json','{"tokens":[]}');call(token=operator,expected=503);put('auth.json',auth_config(operator));wait(lambda:call(token=operator),limit=8);events.append({'phase':'malformed-auth-fails-closed-and-recovers'})
 issue(3)
 def rotated():
  n=serial();assert n==3,n;return n
 wait(rotated,limit=40);events.append({'phase':'certificate-rotated-without-restart','serial':3})
 assert call(token=operator)['target']['uid']==uid
 kube_ca=(private/'kube.ca').read_bytes()
 put('kube.ca',(private/'ca.crt').read_bytes());wait(lambda:call(token=operator,expected=503),limit=8)
 put('kube.ca',kube_ca+b"\n"+(private/'ca.crt').read_bytes());wait(lambda:call(token=operator),limit=8)
 events.append({'phase':'kubernetes-ca-bundle-rotates-without-restart','untrustedReplacement':503,'restoredBundle':200})
 sa_token=(private/'sa.token').read_bytes()
 put('sa.token','fixture-invalid-token');wait(lambda:call(token=operator,expected=503),limit=8)
 put('sa.token',sa_token);wait(lambda:call(token=operator),limit=8)
 events.append({'phase':'kubernetes-token-rotates-without-restart','invalidToken':503,'restoredToken':200})
 (out/'summary.json').write_text(json.dumps({'passed':True,'image':a.image,'events':events,'nineActions':'actions/action-coverage.json','limitations':['API runs in a standalone Docker container with real scoped Kubernetes identity; Helm Pod installation is a separate acceptance','Synthetic local TLS/auth fixtures only; no A/B or production identity changed']},indent=2));print('PASS native TLS1.3 / real scoped K8s / 9 actions / HTTP-only CLI / auth and cert rotation')
finally:
 if started:
  logs=subprocess.run(['docker','logs',name],capture_output=True,text=True);(out/'container.log').write_text(logs.stdout+logs.stderr);subprocess.run(['docker','rm','-f',name],capture_output=True)
 if created:kube('delete','namespace',ns,'--wait=false')
 # Bearer credentials were strictly fixture-local; retain only non-secret evidence.
 for f in ['operator.token','reader.token','sa.token']:(private/f).unlink(missing_ok=True)
