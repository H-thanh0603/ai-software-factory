import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from factory_memory import FactoryMemory, MemoryError


class FactoryMemoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "operator" / "memory.sqlite3"
        self.now = 1_800_000_000
        self.first = FactoryMemory(self.db, "app-one", clock=lambda: self.now)
        self.other = FactoryMemory(self.db, "app-two", clock=lambda: self.now)
        self.lesson = {
            'version': 'shipping-contract-v2', 'text': 'Giữ ngưỡng 699.000đ trong bộ kiểm thử.',
            'candidate_sha': '1' * 40,
            'evidence_sha256': hashlib.sha256(b'{"ran":2,"passed":true}').hexdigest(),
            'operator': 'thanh', 'confirm': True,
        }

    def test_read_does_not_create_database_or_guess_scope(self):
        self.assertEqual(self.first.query(version=self.lesson['version']), [])
        self.assertFalse(self.db.exists())
        with self.assertRaises(MemoryError):
            FactoryMemory(self.db, '')
        with self.assertRaises(TypeError):
            self.first.query()

    def test_restart_preserves_exact_provenance(self):
        saved = self.first.add('threshold', **self.lesson)
        reopened = FactoryMemory(self.db, 'app-one', clock=lambda: self.now)
        loaded, = reopened.query(version=self.lesson['version'])
        self.assertEqual(loaded, saved)
        for field in ('candidate_sha', 'evidence_sha256', 'operator'):
            self.assertEqual(loaded[field], self.lesson[field])
        with self.assertRaises(MemoryError):
            reopened.add('threshold', **self.lesson)

    def test_exact_scope_and_version_not_cross_project(self):
        self.first.add('shared-id', **self.lesson)
        self.assertEqual(self.other.query(version=self.lesson['version']), [])
        self.other.add('shared-id', **(self.lesson | {'text': 'Other project'}))
        self.assertEqual(self.first.query(version='shipping-contract-v1'), [])
        self.assertEqual(self.first.query(version='SHIPPING-CONTRACT-V2'), [])
        self.assertEqual(self.first.query(version=self.lesson['version'])[0]['text'], self.lesson['text'])
        self.assertEqual(self.other.query(version=self.lesson['version'])[0]['text'], 'Other project')

    def test_exact_ttl_and_scoped_purge(self):
        self.first.add('short', **self.lesson, ttl_days=1)
        self.other.add('short', **self.lesson, ttl_days=1)
        self.first.add('survives', **self.lesson, ttl_days=2)
        self.now += 86_400
        self.assertEqual([x['lesson_id'] for x in self.first.query(version=self.lesson['version'])], ['survives'])
        with self.assertRaises(MemoryError):
            self.first.purge_expired()
        self.assertEqual(self.first.purge_expired(confirm=True), 1)
        self.assertEqual(self.first.purge_expired(confirm=True), 0)
        self.assertTrue(self.other.forget('short', confirm=True))

    def test_forget_is_project_scoped_and_explicit(self):
        self.first.add('same', **self.lesson)
        self.other.add('same', **self.lesson)
        with self.assertRaises(MemoryError):
            self.first.forget('same', confirm=1)
        self.assertTrue(self.first.forget('same', confirm=True))
        self.assertFalse(self.first.forget('same', confirm=True))
        self.assertEqual(self.first.query(version=self.lesson['version']), [])
        self.assertEqual(len(self.other.query(version=self.lesson['version'])), 1)

    def test_missing_evidence_and_operator_confirmation_reject_write(self):
        for change in ({'confirm': False}, {'confirm': 1}, {'evidence_sha256': ''}, {'evidence_sha256': 'a' * 40},
                       {'evidence_sha256': '0' * 64}, {'candidate_sha': 'main'}, {'operator': ''}):
            with self.subTest(change=change), self.assertRaises(MemoryError):
                self.first.add('unproven', **(self.lesson | change))
        self.assertFalse(self.db.exists())

    def test_bound_limits_and_literal_query(self):
        for n in range(25):
            self.now += 60
            self.first.add(f'lesson-{n}', **(self.lesson | {'text': f'entry {n} {self.lesson["text"]}'}))
        self.assertEqual([x['lesson_id'] for x in self.first.query(version=self.lesson['version'])],
                         ['lesson-24', 'lesson-23', 'lesson-22', 'lesson-21', 'lesson-20'])
        self.assertEqual(len(self.first.query(version=self.lesson['version'], limit=20)), 20)
        self.assertEqual(self.first.query(version=self.lesson['version'], text="' OR 1=1 --"), [])
        self.assertEqual(len(self.first.query(version=self.lesson['version'], text='ngưỡng')), 5)
        with self.assertRaises(MemoryError):
            self.first.query(version=self.lesson['version'], limit=21)

    @unittest.skipUnless(os.name == 'posix', 'POSIX permissions')
    def test_file_is_private_and_symlink_rejected(self):
        self.first.add('one', **self.lesson)
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)
        link = self.db.with_name('link.sqlite3')
        link.symlink_to(self.db)
        with self.assertRaises(MemoryError):
            FactoryMemory(link, 'app-one').query(version=self.lesson['version'])
        self.db.chmod(0o644)
        with self.assertRaises(MemoryError):
            self.first.query(version=self.lesson['version'])

    def test_cli_add_query_and_forget_in_separate_processes(self):
        tool = Path(__file__).resolve().parents[1] / 'factory_memory.py'
        prefix = [sys.executable, '-B', str(tool), '--db', str(self.db), '--project', 'cli-example']

        def cli(*args):
            return subprocess.run(prefix + list(args), check=False, capture_output=True, text=True, timeout=10)

        add = ('add', 'c1', '--text', self.lesson['text'], '--version', self.lesson['version'], '--operator', 'me',
               '--candidate-sha', self.lesson['candidate_sha'], '--evidence-sha256', self.lesson['evidence_sha256'])
        self.assertEqual(cli(*add).returncode, 1)
        result = cli(*add, '--confirm')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(cli('query', '--version', self.lesson['version']).stdout), [json.loads(result.stdout)])
        self.assertEqual(json.loads(cli('forget', 'c1', '--confirm').stdout), {'forgotten': True})
        self.assertEqual(json.loads(cli('query', '--version', self.lesson['version']).stdout), [])


if __name__ == '__main__':
    unittest.main()
