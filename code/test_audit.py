import json
import unittest
from unittest.mock import patch
from agent import MarketingAgent
from evaluation.main import evaluate
from evaluation.audit import limits_for
from constraints import supported
from main import solve
from pilot import lookup, CACHE


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.agent = MarketingAgent()
        self.requests = self.agent.db.get_requests()

    def case(self, phrase):
        r = next(x for x in self.requests if supported(x) and phrase in x['question'])
        return solve(self.agent,r,'control')['row'], self.agent.retrieve_evidence(r)

    def test_signed_beats_dashboard(self):
        row,e = self.case('signed seven-day reconciliation')
        for x in row['decision_metrics_json']:
            for link in x['support']:
                if link['outcome_id']:
                    src = next(z for z in e['outcome_reports'] if z['report_id']==link['outcome_id'])
                    self.assertIn('Signed seven-day',src['measurement_definition'])

    def test_false_lift(self):
        row,e = self.case('The account team credits')
        c = row['comparisons_json'][0]
        self.assertIn('delta',c)
        c['delta']['primary']+=1
        self.assertIn('Incorrect arm delta',evaluate(row,e)['reasons'])

    def test_wrong_setup(self):
        row,e = self.case('signed New York placement quote')
        c = row['comparisons_json'][-1]
        c['estimated_cost_usd']-=1
        self.assertIn('Both arms and fees',evaluate(row,e)['reasons'])

    def test_late_result(self):
        row,e = self.case('signed New York placement quote')
        c = row['comparisons_json'][-1]
        c['fits_deadline']=not c['fits_deadline']
        self.assertIn('Settlement deadline',evaluate(row,e)['reasons'])

    def test_abstention(self):
        r = next(r for r in self.requests if not supported(r))
        with patch.object(self.agent,'prepare_case',side_effect=AssertionError):
            t = solve(self.agent,r)
        self.assertEqual(t['evaluation']['verdict'],'ABSTAIN')
        self.assertEqual(t['row']['unallocated_budget_usd'],float(r['budget_usd']))
        self.assertTrue(all(v==[] for k,v in t['row'].items() if k.endswith('_json')))

    def test_independent_caps(self):
        row,e = self.case('shared cap covers')
        with patch('constraints.terms',side_effect=AssertionError), patch('constraints.current_limits',side_effect=AssertionError):
            self.assertNotEqual(evaluate(row,e)['verdict'],'FAIL')

    def test_window_cache(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root, patch('pilot.CACHE',Path(root)), patch('pilot.asset',return_value='abc'):
            Path(root,'abc-100.json').write_text(json.dumps(dict(sha256='abc',time_ms=100)))
            media = dict(sampled_ms=[100],reported_windows_ms=[[100,200]])
            self.assertIsNotNone(lookup(media))
            media['reported_windows_ms']=[[0,100]]
            self.assertIsNone(lookup(media))


    def test_cta_confound(self):
        seen = 0
        for r in self.requests:
            if not supported(r) or 'account team credits' not in r['question']:
                continue
            e = self.agent.retrieve_evidence(r)
            if not any('The CTA changed' in x['changed_element'] for x in e['ab_tests']):
                continue
            row = solve(self.agent,r,'control')['row']
            c = row['comparisons_json'][0]
            self.assertIn('bundle',c)
            self.assertNotIn('isolated_edit',c)
            self.assertIn('original CTA',row['comparisons_json'][-1]['held_fixed'])
            seen += 1
        self.assertGreater(seen,0)
