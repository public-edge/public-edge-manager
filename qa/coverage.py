#!/usr/bin/env python3
"""Keep route, status, domain-action and observed-field coverage distinct."""
import argparse,json,pathlib,re,yaml
p=argparse.ArgumentParser();p.add_argument('--schema',default='api/openapi.yaml');p.add_argument('--lifecycle',required=True);p.add_argument('--generated');p.add_argument('--output',required=True);a=p.parse_args()
spec=yaml.safe_load(pathlib.Path(a.schema).read_text());root=pathlib.Path(a.lifecycle);calls=json.loads((root/'calls.json').read_text());actions=json.loads((root/'action-coverage.json').read_text());out=[]
def ref(v):
 while '$ref' in v:
  parts=v['$ref'].removeprefix('#/').split('/');v=spec
  for part in parts:v=v[part]
 return v
def fields(schema,prefix='',seen=frozenset()):
 if not isinstance(schema,dict):return set()
 if schema.get('$ref') is not None and schema['$ref'] in seen:return set()
 seen=seen|({schema['$ref']} if '$ref' in schema else set());schema=ref(schema);result=set()
 for name,v in schema.get('properties',{}).items():
  path=prefix+'/'+name;result.add(path);result|=fields(v,path,seen)
 for v in schema.get('oneOf',[])+schema.get('anyOf',[])+schema.get('allOf',[]):result|=fields(v,prefix,seen)
 if isinstance(schema.get('items'),dict):result|=fields(schema['items'],prefix+'/*',seen)
 return result
def observed(value,prefix=''):
 result=set()
 if isinstance(value,dict):
  for key,v in value.items():path=prefix+'/'+key;result.add(path);result|=observed(v,path)
 elif isinstance(value,list):
  for v in value:result|=observed(v,prefix+'/*')
 return result
for path,item in spec['paths'].items():
 for method,operation in item.items():
  if method not in ('get','post','put','patch','delete','head','options'):continue
  matching=[c for c in calls if c['method'].lower()==method and re.fullmatch(re.sub(r'\{[^}]+\}',r'[^/]+',path),c['path'])]
  status=[]
  for code,response in operation.get('responses',{}).items():
   samples=[c['response'] for c in matching if str(c['status'])==code];declared=fields(response.get('content',{}).get('application/json',{}).get('schema',{}));actual=set().union(*(observed(v) for v in samples)) if samples else set()
   status.append({'code':code,'observedByExplicitSuite':bool(samples),'declaredNamedFields':sorted(declared),'observedNamedFields':sorted(declared&actual),'unobservedNamedFields':sorted(declared-actual)})
  out.append({'method':method.upper(),'path':path,'operationID':operation['operationId'],'positiveResponseObserved':any(200<=c['status']<300 for c in matching),'statuses':status})
result={'methodPathCoverage':{'declared':len(out),'positiveObserved':sum(v['positiveResponseObserved'] for v in out),'operations':out},'domainActionCoverage':actions,'fieldCoverageMeaning':'Named schema property presence in explicit-suite response bodies, not every value, branch, boundary or dynamic map entry; schema conformance is separately checked by Schemathesis. Declared unobserved statuses are unverified.','dataPlaneCoverage':'Excluded from these denominators; DNS/QUIC/health fault tests remain separately recorded.'}
if a.generated:
 r=pathlib.Path(a.generated);reports=sorted(r.glob('json-*.json'))
 if reports:
  v=json.loads(reports[-1].read_text());result['generatedContracts']={k:v.get(k) for k in ('schemathesis_version','operations','phases','test_cases','valid_rates','failures','errors','exit_code')}
 if (r/'run.log').exists():
  links=re.findall(r'API Links:\s+(\d+) covered / (\d+) selected / (\d+) total',(r/'run.log').read_text());result['generatedLinkCoverage']=[dict(zip(('covered','selected','total'),map(int,values))) for values in links]
pathlib.Path(a.output).write_text(json.dumps(result,indent=2))
