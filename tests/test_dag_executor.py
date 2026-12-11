from dataclasses import replace
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dag_executor import (DAGError, Hooks, RevisionObservation, ReviewEvidence, TestEvidence,
                          execute_dag, plan_digest)
from workflow_plan import load_catalog, plan_workflow


class DagTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        path = root / 'catalog.json'
        path.write_bytes(b'{"schema_version":1,"artifacts":[]}')
        self.catalog = load_catalog(path, hashlib.sha256(path.read_bytes()).hexdigest())
        self.ledger = root / 'ledger.sqlite3'
        self.base = 'a' * 40
        self.first, self.second, self.combined = 'b' * 40, 'c' * 40, 'd' * 40
        self.request = {'schema_version': 1, 'project': 'demo', 'kind': 'bugfix', 'base_sha': self.base,
                        'spec_sha256': 'e' * 64, 'max_agent_calls': 4, 'max_agent_seconds': 80,
                        'agent_timeout_s': 20,
                        'items': [{'id': 'cart', 'paths': ['src/cart.py']},
                                  {'id': 'listing', 'paths': ['src/listing.py'], 'depends_on': ['cart']}]}
        self.calls = []
        self.hooks = Hooks('fixture', 'builder', 'reviewer', lambda: self.base, self.build, self.inspect,
                           self.verify, self.review, self.select, self.verify_integration)

    def build(self, d):
        self.calls.append(('build', d.node_id, d.dependency_shas))
        return self.first if d.node_id.startswith('cart:') else self.second

    def inspect(self, d):
        observations = {
            self.first: ((), ('src/cart.py',)),
            self.second: ((self.first,), ('src/listing.py',)),
            self.combined: ((self.first, self.second), ('src/cart.py', 'src/listing.py')),
        }
        deps, paths = observations[d.candidate_sha]
        return RevisionObservation(d.candidate_sha, self.base, deps, paths)

    def verify(self, d):
        self.calls.append(('verify', d.candidate_sha))
        return TestEvidence(d.candidate_sha, True, 2, '9' * 64)

    def review(self, d):
        self.calls.append(('review', d.candidate_sha))
        return ReviewEvidence(d.candidate_sha, 'reviewer', 'pass', '8' * 64)

    def select(self, d):
        self.calls.append(('select', d.dependency_shas))
        return self.combined

    def verify_integration(self, d):
        self.calls.append(('integrated', d.candidate_sha))
        return TestEvidence(d.candidate_sha, True, 4, '7' * 64)

    def run_plan(self, **overrides):
        opts = dict(expected_plan_sha256=plan_digest(plan_workflow(self.request, self.catalog)),
                    ledger_path=self.ledger, run_id='test', hooks=self.hooks, confirmed=True)
        return execute_dag(self.request, self.catalog, **(opts | overrides))

    def test_dispatch_exact_candidates_dependency_and_owner_gate(self):
        result = self.run_plan()
        self.assertEqual(result['status'], 'awaiting_operator')
        self.assertEqual(result['mode'], 'fixture')
        self.assertEqual(result['agent_dispatches'], 4)
        self.assertEqual(self.calls, [('build', 'cart:build', ()), ('verify', self.first), ('review', self.first),
                                      ('build', 'listing:build', (self.first,)), ('verify', self.second),
                                      ('review', self.second), ('select', (self.first, self.second)),
                                      ('integrated', self.combined)])
        self.assertEqual(result['steps']['integration:verify']['revision'], self.combined)
        for key in ('merged', 'published', 'operator_approved', 'live_provider_verified'):
            self.assertIs(result[key], False)
        self.assertNotIn('owner:gate', result['steps'])

    def test_bad_plan_confirmation_or_callback_roles_fail_before_touching_ledger(self):
        for opts in ({'confirmed': False}, {'expected_plan_sha256': '9' * 64},
                     {'hooks': replace(self.hooks, reviewer_id='builder')},
                     {'hooks': replace(self.hooks, mode='live')}):
            with self.subTest(opts=opts), self.assertRaises(DAGError):
                self.run_plan(**opts)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.calls, [])

    def test_bad_base_and_post_dispatch_base_change(self):
        got = self.run_plan(hooks=replace(self.hooks, read_base=lambda: '1' * 40))
        self.assertEqual(got['agent_dispatches'], 0)
        self.assertEqual(got['status'], 'blocked')
        self.assertEqual(self.calls, [])
        second_ledger = self.ledger.with_name('second.sqlite3')
        values = iter((self.base, '1' * 40))
        got = self.run_plan(ledger_path=second_ledger, hooks=replace(self.hooks, read_base=lambda: next(values)))
        self.assertEqual(got['status'], 'blocked')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(got['steps'], {})

    def test_stale_or_empty_evidence_never_reaches_independent_reviewer(self):
        negative = (TestEvidence(self.base, True, 2, '9' * 64), TestEvidence(self.first, True, 2, '9' * 64, 2),
                    TestEvidence(self.first, True, 0, '9' * 64))
        for i, evidence in enumerate(negative):
            with self.subTest(evidence=evidence):
                self.calls.clear()
                got = self.run_plan(ledger_path=self.ledger.with_name(f'test-{i}.sqlite3'),
                                    hooks=replace(self.hooks, verify=lambda _: evidence))
                self.assertEqual(got['status'], 'blocked')
                self.assertEqual(self.calls, [('build', 'cart:build', ())])

    def test_out_of_scope_and_missing_prerequisite_fail_closed(self):
        for i, node in enumerate(('cart:build', 'listing:build', 'integration:verify')):
            def inspect(d):
                observed = self.inspect(d)
                if d.node_id == node:
                    return replace(observed, changed_paths=('unapproved.py',)) if i == 0 else replace(observed, dependency_shas=())
                return observed
            got = self.run_plan(ledger_path=self.ledger.with_name(f'scope-{i}.sqlite3'),
                                hooks=replace(self.hooks, inspect=inspect))
            self.assertEqual(got['status'], 'blocked')
            self.assertNotIn(node, got['steps'])
            self.assertNotIn(('integrated', self.combined), self.calls)

    def test_stale_review_and_stale_integration_evidence(self):
        bad_review = replace(self.hooks, review=lambda _: ReviewEvidence(self.base, 'reviewer', 'pass', '8' * 64))
        got = self.run_plan(hooks=bad_review)
        self.assertEqual(got['status'], 'blocked')
        self.assertNotIn('listing:build', got['steps'])
        bad_test = replace(self.hooks, verify_integrated=lambda _: TestEvidence(self.second, True, 4, '7' * 64))
        got = self.run_plan(ledger_path=self.ledger.with_name('badtest.sqlite3'), hooks=bad_test)
        self.assertEqual(got['status'], 'blocked')
        self.assertNotIn('integration:verify', got['steps'])

    def test_exception_persists_unknown_without_leaking_or_replaying(self):
        def broken(_):
            raise OSError('private operating details')
        got = self.run_plan(hooks=replace(self.hooks, propose=broken))
        self.assertEqual(got['status'], 'needs_operator_inspection')
        self.assertEqual(got['charged_agent_elapsed_ms'], 20_000)
        self.assertNotIn('private', got['reason'])
        with sqlite3.connect(self.ledger) as db:
            self.assertEqual(db.execute('SELECT status FROM dispatch_steps').fetchone(), ('unknown',))
        with self.assertRaisesRegex(DAGError, 'already reserved'):
            self.run_plan(run_id='different-id')
        self.assertEqual(self.calls, [])

    def test_interrupt_keeps_durable_reservation_and_restart_refuses(self):
        def interrupt(_):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_plan(hooks=replace(self.hooks, propose=interrupt))
        with sqlite3.connect(self.ledger) as db:
            self.assertEqual(db.execute('SELECT status FROM dispatch_steps').fetchone(), ('running',))
        with self.assertRaisesRegex(DAGError, 'already reserved'):
            self.run_plan()
        self.assertEqual(self.calls, [])

    def test_cooperative_overrun_stops_before_next_callback(self):
        with patch('dag_executor.time.monotonic', side_effect=(1, 22, 22)):
            got = self.run_plan()
        self.assertEqual(got['status'], 'blocked')
        self.assertIn('elapsed allowance', got['reason'])
        self.assertEqual(got['agent_dispatches'], 1)
        self.assertEqual(self.calls, [('build', 'cart:build', ())])

    def test_one_item_uses_its_verified_tree_without_integration_merge(self):
        self.request['items'] = self.request['items'][:1]
        got = self.run_plan()
        self.assertEqual(got['status'], 'awaiting_operator')
        self.assertEqual(self.calls[-1], ('integrated', self.first))
        self.assertFalse(any(call[0] == 'select' for call in self.calls))


if __name__ == '__main__':
    unittest.main()
