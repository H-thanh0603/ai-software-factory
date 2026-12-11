"""Trusted demo checker. Runs nine deterministic RAM generation cases."""
import importlib.util
import json
import sys
from pathlib import Path

def load(path):
    spec = importlib.util.spec_from_file_location("candidate", path)
    if not spec or not spec.loader:
        raise RuntimeError("Missing candidate")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def main():
    candidate = load(Path.cwd() / "ram.py")
    cases = [
        ("b760m-a-d4",None,"DDR4",("same_generation","generation_only")),
        ("b760m-a-d4",None,"DDR5",("different_generation",None)),
        ("b760m-a",None,"DDR5",("same_generation","generation_only")),
        ("b760m-a",None,"DDR4",("different_generation",None)),
        (None,"PRIME B760M-A","DDR5",("needs_confirmation",None)),
        (None,"  asus  prime b760m-a d4  ","DDR4",("same_generation","generation_only")),
        (None,"PRIME B760M-A WIFI","DDR5",("needs_confirmation",None)),
        ("b760m-a-d4",None,None,("needs_confirmation",None)),
        ("b760m-a","PRIME B760M-A D4","DDR5",("needs_confirmation",None)),
    ]
    results = [candidate.check(sku, typed, proposed) == expected for sku,typed,proposed,expected in cases]
    print(json.dumps({"ran":len(results),"passed":all(results),"correct":sum(results)}))
    return 0  # Structured verdict can reject the candidate even with exit code zero.

if __name__ == "__main__":
    sys.exit(main())
