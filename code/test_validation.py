import tempfile
import unittest
from pathlib import Path
from agent import MarketingAgent
from constraints import supported, terms
from main import write_csv, FIELDS
from recommend import recommend
from evaluation.main import evaluate


class Validation(unittest.TestCase):
    def setUp(self):
        agent = MarketingAgent()
        self.r = next(r for r in agent.db.get_requests() if supported(r) and terms(r)['values'])
        p = agent.prepare_case(self.r)
        self.e = p['evidence']
        self.row = {**p['optimization'],**recommend(p)}
        self.row = {k:self.row[k] for k in FIELDS}
        self.assertNotEqual(evaluate(self.row,self.e)['verdict'],'FAIL')

    def test_bad_evidence(self):
        self.row['evidence_refs_json'][0]['source_id']='unknown'
        self.assertEqual(evaluate(self.row,self.e)['verdict'],'FAIL')

    def test_future(self):
        self.e['outcome_reports'][0]['reported_on']='9999-12-31'
        self.assertEqual(evaluate(self.row,self.e)['verdict'],'FAIL')

    def test_wrong_budget(self):
        self.row['unallocated_budget_usd']+=10
        self.assertEqual(evaluate(self.row,self.e)['verdict'],'FAIL')

    def test_wrong_economics(self):
        for metric in self.row['decision_metrics_json']:
            if metric['primary']['value'] is not None:
                metric['primary']['value']+=1
        self.assertEqual(evaluate(self.row,self.e)['verdict'],'FAIL')

    def test_csv(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)/'test.csv'
            ids = [self.r['case_id']]
            write_csv([self.row],ids,path)
            self.assertNotIn(b'\r',path.read_bytes())
            with self.assertRaises(ValueError):
                write_csv([self.row,self.row],ids,path)
            with self.assertRaises(ValueError):
                write_csv([],ids,path)

    def test_shared_future(self):
        q = 'The shared cap covers ad_01 and ad_02 together. The shared cap published and effective on 2022-01-01 was $12. The shared cap published and effective on 2099-01-01 is $120.'
        self.assertEqual(terms(dict(self.r,question=q))['shared'],12)


    def test_usage(self):
        from llm import estimate
        self.assertAlmostEqual(estimate(dict(input_tokens=100,cached_input_tokens=20,output_tokens=10),
                                        [2,1,3]),210/1_000_000)

    def test_booking_audit(self):
        from constraints import audit_bounds
        r = dict(question='fixed 100-checkout cohort: 98 have been adjudicated. Audit records 1 misroutes. worst-case')
        secondary = dict(status='pending',limit=2)
        audit_bounds(r,secondary,[dict(denominator=100)])
        self.assertFalse(secondary['meets_limit'])
        self.assertFalse(terms(dict(self.r,question='at most one misroute'))['exclusive'])

    def test_inventory(self):
        from interpret import inventory
        r = dict(as_of='2026-03-01',question='Report by March 9')
        text = ('Start March 6 and allow two more days. Standard costs $28 total, needs 24 assigned users '
                'per arm, has 30 available per arm in total, and delivers 12 per arm per day. '
                'Accelerated costs $22 total, needs 16 per arm, can deliver 16 per arm per day, '
                'and has 17 approved unique users per arm.')
        self.assertEqual(inventory(text,r,30)['slot'],'Accelerated')
        self.assertFalse(inventory(text,r,19)['approved'])
