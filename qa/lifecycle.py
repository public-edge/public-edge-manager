#!/usr/bin/env python3
"""Positive domain-action coverage, separate from schema fuzz/route counts."""
import argparse, copy, json, os, pathlib, urllib.request, urllib.error, urllib.parse, uuid
p=argparse.ArgumentParser();p.add_argument('--url',required=True);p.add_argument('--token-file',required=True);p.add_argument('--reader-token-file');p.add_argument('--expected-target-uid',required=True);p.add_argument('--output',required=True);a=p.parse_args()
if urllib.parse.urlparse(a.url).hostname not in ('127.0.0.1','localhost','::1') or os.getenv('NETWORK_QA_ISOLATED')!='1':p.error('isolated loopback fixture required')
r=pathlib.Path(a.output);r.mkdir(parents=True,exist_ok=True);r.chmod(0o700)
token=pathlib.Path(a.token_file).read_text().strip();calls=[];coverage={};backup=None

def call(method,path,body=None,headers=None,auth=token,expected=(200,)):
 h={'Content-Type':'application/json'}|({'Authorization':'Bearer '+auth} if auth else {})|(headers or {})
 req=urllib.request.Request(a.url.rstrip('/')+path,data=None if body is None else json.dumps(body).encode(),method=method,headers=h)
 try:
  with urllib.request.urlopen(req,timeout=25) as q:status=q.status;value=json.load(q)
 except urllib.error.HTTPError as q:status=q.code;value=json.load(q)
 row={'method':method,'path':path,'request':body,'headers':headers or {},'status':status,'response':value};calls.append(row);(r/'calls.json').write_text(json.dumps(calls,indent=2));assert status in expected,row
 return value

def state():
 d=call('GET','/v1/status');assert d['target']['uid']==a.expected_target_uid and a.expected_target_uid!='1d337887-140a-4ac6-a960-529277dfbd3c';return d

def execute(action,params,negative=False):
 before=state();plan=call('POST','/v1/plans',{'action':action,'target':before['target'],'parameters':params});preview=state();assert preview['runtime']==before['runtime'] and preview['target']==before['target'],'preview changed live state'
 body={k:plan[k] for k in ('planID','planDigest')};key='synthetic-'+str(uuid.uuid4());h={'If-Match':plan['etag'],'Idempotency-Key':key}
 if negative:
  call('POST','/v1/operations',body,{'If-Match':plan['etag']},expected=(400,));assert state()['runtime']==before['runtime']
  call('POST','/v1/operations',body,{'Idempotency-Key':key+'-missing'},expected=(428,));assert state()['runtime']==before['runtime']
  call('POST','/v1/operations',body,{'If-Match':'"wrong-etag"','Idempotency-Key':key+'-bad'},expected=(412,));assert state()['runtime']==before['runtime']
 op=call('POST','/v1/operations',body,h,expected=(202,));after=state();assert after['runtime']==plan['desired'];replay=call('POST','/v1/operations',body,h);assert replay['operationID']==op['operationID'];assert state()['runtime']==after['runtime']
 call('GET','/v1/operations/'+op['operationID'])
 if negative:
  call('POST','/v1/operations',dict(body,planDigest='different-synthetic-digest'),h,expected=(409,));assert state()['runtime']==after['runtime']
 coverage[action]={'validPreview':True,'applyAccepted':True,'runtimeReadbackMatched':True,'idempotentReplay':True,'operationReadback':True,'runtimeChanged':before['runtime']!=after['runtime']}
 return after
try:
 initial=state();backup=call('GET','/v1/runtime/export');call('GET','/v1/status',auth='',expected=(401,));call('GET','/v1/doctor')
 if a.reader_token_file:
  reader=pathlib.Path(a.reader_token_file).read_text().strip();call('GET','/v1/status',auth=reader);call('POST','/v1/plans',{'action':'model.set','target':initial['target'],'parameters':{'key':'capacityWeight','value':17}},auth=reader,expected=(403,))
 execute('model.set',{'key':'capacityWeight','value':17},negative=True)
 execute('model.unset',{'key':'capacityWeight'})
 execute('service.register',{'domain':'synthetic.qa.invalid','definition':{'service':'synthetic','class':'web','probePath':'/health'}})
 execute('service.delete',{'domain':'synthetic.qa.invalid'})
 execute('service.reset',{'domain':'synthetic.qa.invalid'})
 execute('route.set',{'service':'synthetic','paths':[{'via':'synthetic-only'}]})
 execute('route.delete',{'service':'synthetic'})
 execute('model.set',{'key':'capacityWeight','value':19})
 execute('runtime.reset',{'section':'model'})
finally:
 if backup:
  execute('runtime.restore',{'backup':backup});assert state()['runtime']==backup['runtime']
 (r/'action-coverage.json').write_text(json.dumps({'actions':coverage,'implementedActionCount':9,'positiveActionsCovered':len(coverage),'restoredRuntimeExactly':backup is not None and state()['runtime']==backup['runtime'],'routeStatusCoverage':sorted(set((c['method'],c['path'].split('/v1/operations/')[0]+'/v1/operations/{id}' if c['path'].startswith('/v1/operations/') else c['path'],c['status']) for c in calls))},indent=2))
assert len(coverage)==9
print('PASS all9 domain actions: positive preview/apply/readback/idempotency and exact restore')
