import csv
import json
import unittest
from agent import MarketingAgent, DATASET
from constraints import supported, terms, current_limits, economics


class Regression(unittest.TestCase):
    def setUp(self):
        self.agent = MarketingAgent()

    def test_examples(self):
        with (DATASET / 'sample_output.csv').open(encoding='utf-8-sig', newline='') as f:
            expected = {x['case_id']: json.loads(x['allocations_json']) for x in csv.DictReader(f)}
        for r in self.agent.db.get_requests(True):
            if supported(r):
                with self.subTest(case=r['case_id']):
                    plan = self.agent.prepare_case(r)['optimization']
                    self.assertCountEqual(expected[r['case_id']], plan['allocations_json'])

    def test_constraints(self):
        for r in self.agent.db.get_requests():
            t = terms(r)
            if not supported(r) or not (t['exclusive'] or t['group'] or t['minimum']):
                continue
            with self.subTest(case=r['case_id']):
                p = self.agent.prepare_case(r)
                plan = p['optimization']
                rows = plan['allocations_json']
                limits = current_limits(p['evidence'])
                self.assertAlmostEqual(sum(x['allocation_usd'] for x in rows)
                                       + plan['unallocated_budget_usd'], float(r['budget_usd']))
                self.assertLessEqual(sum(x['allocation_usd'] for x in rows
                                         if x['ad_variant_id'] in t['group']), t['shared'])
                if t['exclusive']:
                    self.assertLessEqual(len(rows), 1)
                    for x in rows:
                        limit = limits.get((x['ad_variant_id'], x['scope']['scope_id']))
                        price = limit['max_spend_usd'] if limit else float(r['budget_usd'])
                        self.assertEqual(x['allocation_usd'], price)
                    self.assertTrue(any(x.get('forecast') for x in plan['decision_metrics_json']))

    def test_incentive(self):
        r = dict(objective='net_value', incentive_cost_usd='0.50', budget_usd='50')
        limit = dict(reason='Contribution is $8.50 per order', max_spend_usd=50)
        v = economics(r, 'a', limit, 19, 100, dict(exclusive=True, values={}))
        self.assertEqual(v['projected_outcomes'], 9)
        self.assertEqual(v['net_usd'], 22)

