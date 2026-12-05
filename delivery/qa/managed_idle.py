#!/usr/bin/env python3
"""Actual local DNS/HTTPS acceptance; synthetic .invalid fixture, no cluster writes."""
import argparse, hashlib, json, os, pathlib, socket, ssl, struct, subprocess, tempfile, time, urllib.request
p=argparse.ArgumentParser();p.add_argument('--image',required=True);p.add_argument('--output',required=True);a=p.parse_args()
out=pathlib.Path(a.output);out.mkdir(parents=True,exist_ok=False);out.chmod(0o700)
private=out/'private';private.mkdir(mode=0o700)
root=pathlib.Path(__file__).resolve().parents[2];name='pillars-managed-idle-'+str(os.getpid());events=[]
def run(*args,**kw):return subprocess.run(args,check=True,capture_output=True,**kw)
def write(name,value):
 f=private/name;t=private/(name+'.new');t.write_text(json.dumps(value));t.chmod(0o600);t.replace(f)
write('records.json',{'managedEmpty':True,'services':{},'zones':['product.invalid.'],'externalRecords':{}})
write('runtime.json',{'services':{},'routes':{},'model':{}})
run('openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(private/'key.pem'),'-out',str(private/'ca.crt'),'-days','1','-subj','/CN=origin.product.invalid','-addext','subjectAltName=DNS:origin.product.invalid')
(private/'origin.py').write_text('''import ssl
from http.server import BaseHTTPRequestHandler,HTTPServer
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  data=b"fixture HTTPS origin\\n";self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
c=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);c.load_cert_chain('/fixture/ca.crt','/fixture/key.pem')
s=HTTPServer(('127.0.0.1',19443),H);s.socket=c.wrap_socket(s.socket,server_side=True);s.serve_forever()
''')
for f in private.iterdir():f.chmod(0o600)
def wait(fn,limit=25):
 deadline=time.monotonic()+limit;last=None
 while time.monotonic()<deadline:
  try:return fn()
  except Exception as e:last=e;time.sleep(.5)
 raise AssertionError(str(last))
def status():
 with urllib.request.urlopen('http://127.0.0.1:18690/v1/status',timeout=3) as r:return json.load(r)
def check_status(mode,count):
 s=status();assert s['mode']==mode and s['activeServices']==count,s;return s
def query(tcp):
 domain='app.product.invalid.';qname=b''.join(bytes([len(x)])+x.encode() for x in domain.rstrip('.').split('.'))+b'\0';q=struct.pack('!HHHHHH',4301,0x100,1,0,0,0)+qname+struct.pack('!HH',1,1)
 with socket.socket(socket.AF_INET,socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as s:
  s.settimeout(3);s.connect(('127.0.0.1',16553))
  if tcp:
   s.sendall(struct.pack('!H',len(q))+q)
   def exact(n):
    b=b''
    while len(b)<n:
     chunk=s.recv(n-len(b));assert chunk;b+=chunk
    return b
   response=exact(struct.unpack('!H',exact(2))[0])
  else:s.send(q);response=s.recv(4096)
 def skip_name(i):
  while response[i]:
   if response[i]&0xc0==0xc0:return i+2
   i+=1+response[i]
  return i+1
 n=struct.unpack('!H',response[6:8])[0];i=skip_name(12)+4;addresses=[]
 for _ in range(n):
  i=skip_name(i);typ,cl,ttl,length=struct.unpack('!HHIH',response[i:i+10]);i+=10
  if typ==1:addresses.append(socket.inet_ntoa(response[i:i+length]))
  i+=length
 return addresses
try:
 candidate=[{'id':'fixture','ip':'198.51.100.10','probeIp':'127.0.0.1','area':'GLOBAL','region':'test','capacityMbps':100,'probes':{'app':'https://origin.product.invalid:19443/health'}}]
 env={'HTTP_PORT':'8080','DNS_PORT':'5353','BIND_ADDRESS':'0.0.0.0','RECORDS_FILE':'/fixture/records.json','RUNTIME_FILE':'/fixture/runtime.json','NAMESERVERS':'ns.product.invalid.','CANDIDATES_JSON':json.dumps(candidate),'PROBE_INTERVAL_SECONDS':'1','SSL_CERT_FILE':'/fixture/ca.crt','KUBERNETES_SERVICE_HOST':''}
 cmd=['docker','run','-d','--pull=never','--name',name,'--user',f'{os.getuid()}:{os.getgid()}','--cpus','0.5','--memory','128m','-p','127.0.0.1:18690:8080','-p','127.0.0.1:16553:5353','-p','127.0.0.1:16553:5353/udp','-v',f'{private}:/fixture:ro','-v',f'{root}/src:/app/src:ro']
 for k,v in env.items():cmd+=['-e',k+'='+v]
 cmd+=['--entrypoint','/bin/sh',a.image,'-c','python3 /fixture/origin.py & exec python3 -m public_edge_manager.authority']
 run(*cmd);wait(lambda:check_status('managed-idle',0));assert query(False)==[] and query(True)==[];events.append({'phase':'initial-idle','udp':[],'tcp':[]})
 write('runtime.json',{'services':{'app.product.invalid.':{'service':'app','class':'web','probePath':'/health'}},'routes':{},'model':{}})
 def active():
  s=check_status('active',1)
  with urllib.request.urlopen('http://127.0.0.1:18690/v1/discovery?service=app',timeout=3) as r:d=json.load(r)
  assert d['selected']=='fixture',d
  c=d['candidates'][0];assert c['serviceBackendReady'] is True,c
  assert query(False)==['198.51.100.10'] and query(True)==['198.51.100.10'];return d
 d=wait(active);events.append({'phase':'registered','udp':query(False),'tcp':query(True),'discovery':d})
 write('runtime.json',{'services':{'app.product.invalid.':None},'routes':{},'model':{}})
 wait(lambda:check_status('managed-idle',0));assert query(False)==[] and query(True)==[];events.append({'phase':'withdrawn','udp':[],'tcp':[]})
 run('docker','restart','--time','2',name);wait(lambda:check_status('managed-idle',0));assert query(False)==[] and query(True)==[];events.append({'phase':'restart-stays-idle','udp':[],'tcp':[]})
 (out/'summary.json').write_text(json.dumps({'passed':True,'image':a.image,'sourceAuthoritySha256':hashlib.sha256((root/'src/public_edge_manager/authority.py').read_bytes()).hexdigest(),'events':events,'limitations':['Docker local synthetic origin, not physical multi-cluster proof','Runtime file writes here are fixtures, not Kubernetes API/ConfigMap delivery proof','No production identity or target used']},indent=2));print('PASS real HTTPS backend probe, UDP/TCP DNS registration, withdrawal, restart idle')
finally:
 logs=subprocess.run(['docker','logs',name],capture_output=True,text=True);(out/'container.log').write_text(logs.stdout+logs.stderr)
 subprocess.run(['docker','rm','-f',name],capture_output=True)
