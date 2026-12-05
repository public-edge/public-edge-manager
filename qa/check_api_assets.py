#!/usr/bin/env python3
"""Reject schema drift and changed vendored documentation bytes before build."""
import hashlib,json,pathlib,yaml
r=pathlib.Path(__file__).resolve().parent.parent
assert yaml.safe_load((r/'api/openapi.yaml').read_text())==json.loads((r/'api/openapi.json').read_text()),'derived OpenAPI JSON differs from authoritative YAML'
docs=r/'api/docs';manifest=json.loads((docs/'vendor-manifest.json').read_text())
assert manifest['package']=='@scalar/api-reference' and manifest['version']=='1.87.0'
for name,digest in manifest['files'].items():
 assert pathlib.Path(name).name==name,'unexpected vendor path'
 assert hashlib.sha256((docs/name).read_bytes()).hexdigest()==digest,f'documentation asset digest changed: {name}'
print('OpenAPI YAML/JSON match; offline documentation assets match versioned manifest')
