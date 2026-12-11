"""Offline restart, version and project isolation probe; no provider calls."""
from evidence_revision import source_revision
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

WRITER = '''
import sys
from factory_memory import FactoryMemory
db, evidence = sys.argv[1:]
m = FactoryMemory(db, "demo-alpha")
m.add("shipping-threshold", text="Recheck free shipping below and at the threshold.",
      version="v1", candidate_sha="a"*40, evidence_sha256=evidence,
      operator="demo-owner", confirm=True)
'''
READER = '''
import json,sys
from factory_memory import FactoryMemory
db=sys.argv[1]
owner = FactoryMemory(db, "demo-alpha")
other = FactoryMemory(db, "demo-beta")
initial=owner.query(version="v1")
has_initial=len(initial)==1
isolated=not other.query(version="v1")
not_stale=not owner.query(version="v2")
owner.forget("shipping-threshold", confirm=True)
deleted=not owner.query(version="v1")
print(json.dumps({"restart_recall":has_initial,"cross_project_isolation":isolated,
                  "version_isolation":not_stale,"forgotten":deleted}))
'''
PERSIST = '''
import json,sys
from factory_memory import FactoryMemory
print(json.dumps(not FactoryMemory(sys.argv[1], "demo-alpha").query(version="v1")))
'''

def run_probe():
    root=Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="factory-memory-probe-") as tmp:
        db=str(Path(tmp)/"memory.sqlite3")
        evidence=hashlib.sha256(b"offline fixture: shipping threshold was checked").hexdigest()
        def invoke(script,*args):
            result=subprocess.run([sys.executable,"-B","-c",script,db,*args],cwd=root,text=True,
                                  capture_output=True,check=True,timeout=15)
            return result.stdout.strip()
        invoke(WRITER,evidence)
        checks=json.loads(invoke(READER))
        checks["forget_persists_after_restart"]=json.loads(invoke(PERSIST)) is True
        return {"schema_version":1,"evidence_kind":"offline_memory_probe","ok":all(checks.values()),
                "source_revision":source_revision(),"processes":3,"checks":checks,"provider_calls":0}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.parse_args()
    result=run_probe()
    print(json.dumps(result,indent=2))
    return 0 if result["ok"] else 1

if __name__=="__main__":
    sys.exit(main())
