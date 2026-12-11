import copy
import hashlib
import json
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import unittest

from workflow_plan import PlanError, load_catalog, plan_workflow


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = EXAMPLES.parent
        self.request_path = EXAMPLES / "workflow-request.json"
        self.request = json.loads(self.request_path.read_bytes())
        self.catalog_path = EXAMPLES / "reuse-catalog.json"
        self.catalog_digest = hashlib.sha256(self.catalog_path.read_bytes()).hexdigest()
        self.catalog = load_catalog(self.catalog_path, self.catalog_digest)

    def plan(self, *, root=None):
        return plan_workflow(self.request, self.catalog, resource_root=root)

    def test_scoped_reuse_and_no_execution(self):
        plan = self.plan(root=self.root)
        by_id = {node['id']: node for node in plan['nodes']}
        self.assertEqual(by_id['cart:build']['reuse']['id'], 'adapter-handoff-guide')
        self.assertEqual(by_id['cart:verify']['reuse']['id'], 'quality-evidence-guide')
        self.assertIsNone(by_id['catalog:build']['reuse'])
        self.assertIsNone(by_id['catalog:verify']['reuse'])
        self.assertEqual(by_id['catalog:review']['reuse']['id'], 'exact-review-workflow')
        self.assertEqual(by_id['cart:build']['writable_paths'], ['src/cart.py'])
        self.assertEqual(by_id['integration:verify']['depends_on'], ['cart:review', 'catalog:review'])
        self.assertEqual(plan['waves'][-1], ['owner:gate'])
        self.assertEqual(plan['caps']['planned_agent_calls'], 4)
        self.assertEqual(plan['caps']['planned_agent_timeout_seconds'], 180)
        self.assertEqual(plan['external_actions_executed'], 0)
        self.assertFalse(plan['evidence_verified'])
        self.assertEqual(plan['status'], 'plan_only')

    def test_no_reuse_without_explicit_scope_and_local_bytes(self):
        plan = self.plan()
        self.assertTrue(all(node.get('reuse') is None for node in plan['nodes']))
        self.assertIn('no_owner_resource_root', [item['reason'] for item in plan['reuse_decisions']['cart']])
        self.request.pop('allow_resources')
        plan = self.plan(root=self.root)
        self.assertTrue(all(item['reason'] == 'not_owner_allowlisted'
                            for item in plan['reuse_decisions']['cart']))

    def test_deterministic_dependency_and_permutation(self):
        self.request['items'][1]['depends_on'] = ['cart']
        original = self.plan(root=self.root)
        self.request['items'].reverse()
        self.request['allow_resources'].reverse()
        self.assertEqual(original, self.plan(root=self.root))
        pos = {step: i for i, wave in enumerate(original['waves']) for step in wave}
        self.assertLess(pos['cart:review'], pos['catalog:build'])
        self.assertLess(pos['catalog:review'], pos['integration:verify'])

    def test_parallel_capacity_and_graph_order(self):
        self.request['max_parallel'] = 1
        plan = self.plan()
        self.assertTrue(all(len(wave) == 1 for wave in plan['waves']))
        placed = set()
        for node in plan['nodes']:
            self.assertTrue(set(node['depends_on']) <= placed)
            placed.add(node['id'])
        self.assertEqual(len(placed), 8)

    def test_rejects_unknown_or_circular_dependencies(self):
        self.request['items'][0]['depends_on'] = ['ghost']
        with self.assertRaisesRegex(PlanError, 'cycle or an unknown'):
            self.plan()
        self.request['items'][0]['depends_on'] = ['catalog']
        self.request['items'][1]['depends_on'] = ['cart']
        with self.assertRaisesRegex(PlanError, 'cycle or an unknown'):
            self.plan()

    def test_rejects_overlap_write_controls_and_invalid_budgets(self):
        original = copy.deepcopy(self.request)
        for value in ('SRC/CART.PY', 'src/cart.py/item', '.github/workflows/factory.yml', '../outside.py', 'CODEOWNERS'):
            self.request = copy.deepcopy(original)
            self.request['items'][1]['paths'] = [value]
            with self.subTest(value=value), self.assertRaises(PlanError):
                self.plan()
        for value in ({'max_agent_seconds': 179}, {'max_agent_calls': 3}, {'max_parallel': True},
                      {'kind': 'other'}, {'command': 'run-something'}):
            self.request = original | value
            with self.subTest(value=value), self.assertRaises(PlanError):
                self.plan()

    def test_owner_catalog_pin_and_asset_pin_enforced(self):
        with self.assertRaisesRegex(PlanError, 'owner-pinned'):
            load_catalog(self.catalog_path, '1' * 64)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            docs = root / 'docs'; docs.mkdir()
            (docs / 'ADAPTERS.md').write_bytes(b'not the owner-pinned content')
            (docs / 'WORKFLOW.md').symlink_to(self.root / 'docs' / 'WORKFLOW.md')
            plan = self.plan(root=root)
            outcomes = {item['id']: item['reason'] for item in plan['reuse_decisions']['cart']}
            self.assertEqual(outcomes['adapter-handoff-guide'], 'artifact_digest_mismatch')
            self.assertEqual(outcomes['exact-review-workflow'], 'path_not_local')
            self.assertTrue(all(node.get('reuse') is None for node in plan['nodes']))

    def test_sample_cli_and_spec_digest(self):
        self.assertEqual(self.request['spec_sha256'], hashlib.sha256((EXAMPLES / 'WORKFLOW_MAINTENANCE.md').read_bytes()).hexdigest())
        p = run([sys.executable, '-B', str(self.root / 'workflow_plan.py'), '--request', str(self.request_path),
                 '--catalog', str(self.catalog_path), '--catalog-sha256', self.catalog_digest,
                 '--resource-root', str(self.root)], capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), self.plan(root=self.root))


if __name__ == '__main__':
    unittest.main()
