#!/usr/bin/env python3
"""Remove even synthetic fixture credentials before publishing QA reports."""
import argparse,pathlib
p=argparse.ArgumentParser();p.add_argument('--private-dir',required=True);p.add_argument('--reports',required=True);a=p.parse_args();private=pathlib.Path(a.private_dir);report=pathlib.Path(a.reports)
secrets=[f.read_bytes().strip() for f in private.glob('*.token') if f.is_file()]
for f in report.rglob('*'):
 if not f.is_file():continue
 data=f.read_bytes()
 for token in secrets:
  if token:data=data.replace(token,b'[REDACTED_FIXTURE_TOKEN]')
 f.write_bytes(data)
