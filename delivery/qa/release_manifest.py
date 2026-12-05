#!/usr/bin/env python3
import hashlib,json,os,pathlib,subprocess
out=pathlib.Path('dist')
images={'api':'ghcr.io/'+os.environ['GITHUB_REPOSITORY']+'-api@'+os.environ['API_DIGEST']}
if os.environ.get('RUNTIME_DIGEST'):images['runtime']='ghcr.io/'+os.environ['GITHUB_REPOSITORY']+'@'+os.environ['RUNTIME_DIGEST']
result={'schemaVersion':1,'sourceCommit':os.environ['GITHUB_SHA'],'release':os.environ['GITHUB_REF_NAME'],'images':images,'files':{p.name:'sha256:'+hashlib.sha256(p.read_bytes()).hexdigest() for p in out.iterdir() if p.is_file()},'boundaries':['Candidate only; full-product clean installation, upgrade and uninstall are separate acceptance','Customer secrets and runtime intent are not release assets']}
(out/'delivery-manifest.json').write_text(json.dumps(result,indent=2)+'\n')
