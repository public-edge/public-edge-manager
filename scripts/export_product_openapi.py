#!/usr/bin/env python3
"""Export the authoritative YAML contract to deterministic JSON for the Rust UI."""
import argparse,json,pathlib,yaml
root=pathlib.Path(__file__).resolve().parent.parent
p=argparse.ArgumentParser();p.add_argument('--check',action='store_true');a=p.parse_args()
value=yaml.safe_load((root/'api/openapi.yaml').read_text())
text=json.dumps(value,indent=2)+'\n';target=root/'api/openapi.json'
if a.check:
    if not target.exists() or target.read_text()!=text:raise SystemExit('api/openapi.json differs from authoritative YAML')
else:target.write_text(text)
