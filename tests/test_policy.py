"""Policy checks against real temporary Git objects; no network/providers."""
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from policy import DEFAULT_PROTECTED, PolicyError, load_policy, protected_changes, verify_trusted_files


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.directory = Path(self.t.name)
        self.path = self.directory / "rules.json"
        self.check = {"id":"contract", "argv":["python3", "eval.py"], "evidence":"json"}
        self.good = {"checks":[self.check]}

    def load(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        return load_policy(self.path)

    def test_normalizes_and_hashes_exact_bytes(self):
        p = self.load(self.good)
        self.assertEqual(p["checks"][0]["timeout_s"], 30)
        self.assertEqual(p["sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertTrue(set(DEFAULT_PROTECTED) <= set(p["protected_paths"]))
        self.assertEqual(p["env_allowlist"], [])
        self.assertEqual(p["trusted_files"], {})
        self.path.write_bytes(self.path.read_bytes() + b"\n")
        self.assertNotEqual(p["sha256"], load_policy(self.path)["sha256"])

    def test_optional_checked_inputs(self):
        p = self.load({"schema_version":1, "checks":[self.check, {"id":"lint","argv":["lint"],"evidence":"exit"}],
                       "protected_paths":["qa/", "docs/**/*.md"], "env_allowlist":["LANG"]})
        self.assertEqual(len(p["checks"]),2)
        self.assertIn("qa/", p["protected_paths"])
        self.assertEqual(p["env_allowlist"], ["LANG"])

    def test_pins_enforced_when_invoked(self):
        script = self.directory / "eval.py"
        script.write_bytes(b"v1")
        p = self.load({**self.good, "trusted_files":{str(script):hashlib.sha256(b"v1").hexdigest()}})
        verify_trusted_files(p)
        script.write_bytes(b"v2")
        with self.assertRaises(PolicyError):
            verify_trusted_files(p)
        script.unlink()
        with self.assertRaises(PolicyError):
            verify_trusted_files(p)

    def test_refuses_malformed_input(self):
        cases = [[], {}, {**self.good, "mystery":True}, {**self.good,"schema_version":True},
                 {**self.good,"protected_paths":["../secret"]}, {**self.good,"protected_paths":["/root"]},
                 {**self.good,"protected_paths":["docs/**x/file"]}, {**self.good,"protected_paths":["C:/data"]},
                 {**self.good,"env_allowlist":["invalid key"]}, {**self.good,"env_allowlist":["X","X"]},
                 {**self.good,"trusted_files":{"relative":"a"*64}}, {**self.good,"trusted_files":{str(self.path):"zzz"}},
                 {"checks":[]}, {"checks":[dict(self.check,evidence="exit")]},
                 {"checks":[dict(self.check,id="-bad")]}, {"checks":[self.check,dict(self.check,id="CONTRACT")]},
                 {"checks":[dict(self.check,argv="pytest")]}, {"checks":[dict(self.check,timeout_s=True)]},
                 {"checks":[dict(self.check,timeout_s=301)]}, {"checks":[dict(self.check,name="wrong")]},
                 {"checks":[dict(self.check,evidence="guess")]}]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(PolicyError):
                self.load(case)

    def test_duplicate_keys_large_file_and_bad_json(self):
        for raw in (b'{"checks":[], "checks":[]}', b'{"checks":[{"id":"x","id":"y","argv":["test"]}]}',
                    b" "*65537, b"not json", b"\xff"):
            self.path.write_bytes(raw)
            with self.assertRaises(PolicyError):
                load_policy(self.path)

    @unittest.skipUnless(os.name == "posix", "POSIX symlink facility")
    def test_no_final_symlink(self):
        p = self.directory / "real"
        p.write_text(json.dumps(self.good),encoding="utf-8")
        self.path.symlink_to(p)
        with self.assertRaises(PolicyError):
            load_policy(self.path)
        with self.assertRaises(PolicyError):
            verify_trusted_files({"trusted_files":{str(self.path):hashlib.sha256(p.read_bytes()).hexdigest()}})


class DiffTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.repo = Path(self.d.name)
        self.git("init","-q")
        self.git("config","user.name","Test")
        self.git("config","user.email","test@example.invalid")
        self.git("config","commit.gpgSign","false")
        self.put(".github/workflows/check.yml", "workflow v1")
        self.put("docs/t.md","doc")
        self.put("document.txt","hello")
        self.base = self.commit()

    def git(self,*args):
        return subprocess.check_output(["git","-C",str(self.repo),*args],stderr=subprocess.DEVNULL,text=True).strip()

    def put(self, name, data):
        p=self.repo/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(data,encoding="utf-8")

    def commit(self):
        self.git("add","-A")
        self.git("commit","-qm","snapshot")
        return self.git("rev-parse","HEAD")

    def test_candidate_and_baseline_only_not_working_tree(self):
        self.put("src/a.py","hello")
        head=self.commit()
        self.put(".github/workflows/check.yml","uncommitted")
        self.assertEqual(protected_changes(self.repo,self.base,head,[]),[])

    def test_protected_rename_and_deleted_source_detected(self):
        (self.repo/".github/workflows/check.yml").rename(self.repo/"moved.yml")
        (self.repo/"docs/t.md").unlink()
        self.put("ci/inner/rules.py","test")
        head=self.commit()
        self.assertEqual(protected_changes(self.repo,self.base,head,["docs/","ci/**/*.py"]),
                         [".github/workflows/check.yml","ci/inner/rules.py","docs/t.md"])

    def test_component_wildcards_and_literal_directory_boundary(self):
        for name in ("ci/one.py","ci/deep/one.py","cix/one.py","ci/x.txt","docs/inner/one.py","docs-old/one.md","top.py"):
            self.put(name,"file")
        head=self.commit()
        self.assertEqual(protected_changes(self.repo,self.base,head,["ci/*.py","docs/","top.?y"]),
                         ["ci/one.py","docs/inner/one.py","top.py"])
        self.assertEqual(protected_changes(self.repo,self.base,head,["ci/**/*.py"]),["ci/deep/one.py","ci/one.py"])

    def test_filename_with_newline_is_single_path(self):
        name="other/file\nline.py"
        self.put(name,"safe fixture")
        head=self.commit()
        self.assertEqual(protected_changes(self.repo,self.base,head,["other/"]),[name])

    def test_unknown_short_refs_and_non_descendant_fail_closed(self):
        self.put("a","side a")
        first=self.commit()
        self.git("checkout","--detach","-q",self.base)
        self.put("b","side b")
        second=self.commit()
        for rev in ("HEAD",self.base[:10],"0"*40,self.git("rev-parse","HEAD:document.txt"),first):
            with self.subTest(rev=rev), self.assertRaises(PolicyError):
                protected_changes(self.repo,rev,second,[])

    def test_directory_to_file_and_root_pattern(self):
        (self.repo/"docs/t.md").unlink()
        (self.repo/"docs").rmdir()
        self.put("docs","now a flat file")
        head=self.commit()
        self.assertEqual(protected_changes(self.repo,self.base,head,["docs/"]),["docs","docs/t.md"])


if __name__ == "__main__":
    unittest.main()
