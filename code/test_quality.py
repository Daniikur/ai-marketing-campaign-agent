import unittest
from main import solve
from agent import MarketingAgent
from constraints import supported
from quality import risk_checks


class Quality(unittest.TestCase):
    def test_fixed_alternatives(self):
        agent = MarketingAgent()
        requests = [r for r in agent.db.get_requests() if supported(r) and 'three fixed booking options' in r['question']]
        self.assertTrue(requests)
        for r in requests:
            row = solve(agent,r,'offline')['row']
            legs = [m['booking_projection'] for m in row['decision_metrics_json'] if 'booking_projection' in m]
            market_cap = 'every funded market' in r['question']
            self.assertEqual(sum(m['count'] for m in legs),17 if market_cap else 20)
            self.assertEqual(sum(x['allocation_usd'] for x in row['allocations_json']),100 if market_cap else 120)

    def test_secondary_audit_required(self):
        e = dict(request=dict(question='zero live-mode misroutes',as_of='2026-03-03'),
                 deliveries=[dict(delivery_id='d',ad_id='a',scope_id='s')],secondary_reports=[])
        risk_checks(e)
        self.assertEqual(e['blocked'],[('a','s')])

    def test_no_pilot_replay(self):
        from unittest.mock import patch
        a = MarketingAgent()
        r = next(r for r in a.db.get_requests() if supported(r))
        with patch('main.infer',side_effect=AssertionError), patch('main.merge',side_effect=AssertionError):
            self.assertEqual(solve(a,r,'observed')['backend'],'observed')

