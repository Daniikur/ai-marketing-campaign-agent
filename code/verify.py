"""Verify the generated artifact without modifying it. Run with python code/verify.py."""
from collections import Counter
import csv
from decimal import Decimal
import json
from pathlib import Path
import re
from agent import MarketingAgent
from database import ROOT, DATASET
from constraints import supported
from evaluation.main import evaluate
from evaluation.audit import limits_for
from pilot import lookup

FIELDS = 'case_id allocations_json unallocated_budget_usd decision_metrics_json creative_recommendations_json comparisons_json evidence_refs_json rationale'.split()


def require(value, message):
    if not value:
        raise ValueError(message)


def verify():
    agent = MarketingAgent()
    data = agent.db.get_requests()
    expected = {r['case_id']:r for r in data}
    path = ROOT/'output.csv'
    folder = Path(__file__).parent/'evaluation'
    require(len(data)==len(expected)==500,'Input coverage')
    require(b'\r' not in path.read_bytes(),'Unexpected CR in CSV')
    with path.open(encoding='utf8',newline='') as f:
        reader = csv.DictReader(f)
        require(reader.fieldnames==FIELDS==next(csv.reader((DATASET/'output.csv').read_text(encoding='utf-8-sig').splitlines())),'Header')
        rows = list(reader)
    require(len(rows)==500 and {x['case_id'] for x in rows}==set(expected),'Coverage or duplicate')
    totals = Counter()
    seen = set()
    for row in rows:
        key = row['case_id']
        r = expected[key]
        require(set(row)==set(FIELDS) and bool(row['rationale'].strip()),key)
        for k in FIELDS:
            if k.endswith('_json'):
                require('\n' not in row[k],key+' multiline JSON')
                items = json.loads(row[k])
                require(isinstance(items,list) and all(isinstance(x,dict) for x in items),key+' array')
                require(json.dumps(items,ensure_ascii=False,separators=(',',':'),allow_nan=False)==row[k],key+' serialization')
                row[k] = items
        budget = Decimal(r['budget_usd'])
        balance = Decimal(row['unallocated_budget_usd'])
        row['unallocated_budget_usd'] = float(balance)
        amounts = [Decimal(str(x['allocation_usd'])) for x in row['allocations_json']]
        require(all(v>0 and v==v.quantize(Decimal('.01')) for v in amounts)
                and balance>=0 and sum(amounts)+balance==budget,key+' budget')
        trace = json.loads((folder/'traces'/(key+'.json')).read_text(encoding='utf8'))
        require(trace['row']==row,key+' trace mismatch')
        verdict = trace['evaluation']['verdict']
        totals[verdict]+=1
        if not supported(r):
            require(verdict=='ABSTAIN' and not amounts and balance==budget and
                    all(not row[k] for k in FIELDS if k.endswith('_json')),key+' abstention')
            continue
        e = agent.retrieve_evidence(r)
        check = evaluate(row,e,trace['backend'] in ('pilot','second','codex'))
        require(check['verdict']==verdict and verdict!='FAIL',(key,check))
        refs = {x['source_id'] for x in row['evidence_refs_json']}
        for c in row['comparisons_json']:
            if c['status']=='analyzed':
                actual = [x for x in e['ab_tests'] if x['comparison_id']==c['comparison_id']]
                require(all(set(c['deliveries'][arm])=={x['delivery_id'] for x in actual if x['arm_id']==arm}
                            for arm in c['arms']),key+' assignment')
                for m in c.get('arm_results',[]):
                    require(all(z['delivery_id'] in c['deliveries'][m['arm_id']] for z in m['sources']),key+' cross-arm citation')
            else:
                require(c['status']=='proposed' and len(c['arms'])>=2 and c['varied'] and c['held_fixed'],key+' proposed test')
        for m in trace['media']:
            obs = m.get('observation')
            if not obs:
                continue
            require(obs==lookup(m) and m['ad_id'] in refs,key+' media hash or window')
            seen.add((obs['sha256'],obs['time_ms']))
            if obs['time_ms'] is not None:
                totals['timed observations']+=1
                require(obs['time_ms'] in m['sampled_ms'],key+' unsampled time')
        for x in row['allocations_json']:
            ad,scope = x['ad_variant_id'],x['scope']['scope_id']
            if 'zero live-mode misroutes' in r['question']:
                for d in e['deliveries']:
                    if (d['ad_id'],d['scope_id'])==(ad,scope):
                        z = max((z for z in e['secondary_reports'] if z['delivery_id']==d['delivery_id']
                                 and z['metric']=='live_mode_misrouting_rate'),key=lambda y:y['reported_on'])
                        require(z['numerator']==0 and z['denominator']>0 and (z['settles_on'] or '')<=r['as_of']
                                and z['report_id'] in refs,key+' zero audit')
            if 'three fixed booking options' in r['question']:
                b = next(y['booking_projection'] for y in row['decision_metrics_json'] if
                         y['ad_variant_id']==ad and y['scope']['scope_id']==scope)
                require(x['allocation_usd']==b['cost'] and b['account_rate_pct']<=float(r['secondary_limit_pct']),key+' fixed booking')
                if b['market_limit_pct'] is not None:
                    require(b['lost']*100<=b['market_limit_pct']*b['installs'],key+' market rate')
        if 'three fixed booking options' in r['question']:
            legs = [m['booking_projection'] for m in row['decision_metrics_json'] if 'booking_projection' in m]
            rate = 100*sum(x['lost'] for x in legs)/sum(x['installs'] for x in legs)
            require(all(x['account_rate_pct']==rate for x in legs),key+' projected rate')
    verdicts = re.findall(r'^- (case_\d+) (PASS|REVIEW|FAIL|ABSTAIN) ',(folder/'evaluation.md').read_text(encoding='utf8'),re.M)
    require(len(verdicts)==500 and set(dict(verdicts))==set(expected),'Evaluation coverage')
    print('Verified 500 rows, 2500 JSON cells and budgets.',dict(totals),'Distinct observations',len(seen))


if __name__=='__main__':
    verify()
