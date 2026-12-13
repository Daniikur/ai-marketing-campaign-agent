"""Independent checks against source rows, without calling the optimizer."""
from collections import defaultdict
from decimal import Decimal
import re
from evaluation.audit import limits_for, rules, proof


def evaluate(row, e, model=False):
    r = e['request']
    errors, review = [], []
    def check(condition, message):
        if not condition:
            errors.append(message)
    check(row['case_id']==r['case_id'], 'Request mismatch')
    check(e['campaign_brief'] and r['campaign_id'] in e['campaign_brief']['content'], 'Brief missing')
    ids = {r['case_id'], (e['campaign_brief'] or {}).get('source_id')}
    for name in ['scopes','deliveries','ads','outcome_reports','secondary_reports','ab_tests',
                 'ad_limits','video_segment_metrics']:
        for x in e[name]:
            for k in ('delivery_date','reported_on','effective_on'):
                check((x.get(k) or '')<=r['as_of'], f'{name} cutoff')
            ids.update(x[k] for k in ('delivery_id','ad_id','scope_id','report_id','limit_id',
                                      'segment_report_id','comparison_id','arm_id') if k in x)
    cited = {x['source_id'] for x in row['evidence_refs_json']}
    check(cited<=ids, 'Unknown citation')
    check(bool(row['rationale'].strip()), 'Empty rationale')
    for key,v in row.items():
        if key.endswith('_json'):
            check(isinstance(v,list) and all(isinstance(x,dict) for x in v), 'JSON shape '+key)
    scopes = {s['scope_id']:s for s in e['scopes'] if s['case_id']==r['case_id'] and s['eligible']}
    ads = {a['ad_id']:a for a in e['ads'] if a['ad_source']=='campaign' and a['campaign_id']==r['campaign_id']}
    limits = limits_for(e)
    t = rules(r)
    spent = defaultdict(float)
    group = 0
    funded = set()
    for x in row['allocations_json']:
        a,s,amount = x['ad_variant_id'], x['scope']['scope_id'], x['allocation_usd']
        check((a,s) not in funded and a in ads and s in scopes and amount>0,'Invalid placement')
        funded.add((a,s))
        spent[s] += amount
        if a in t['group']:
            group += amount
        limit = limits.get((a,s),{})
        cap = scopes.get(s,{}).get('max_spend_usd')
        check(cap is None or spent[s] <= cap+1e-7, 'Scope cap')
        cap = limit.get('max_spend_usd')
        check(cap is None or amount <= cap+1e-7, 'Ad cap')
        if limit:
            check(limit['limit_id'] in cited,'Missing limit citation')
        if t['exclusive']:
            check(amount==float(limit.get('max_spend_usd',r['budget_usd'])), 'Partial booking')
        metric = next((m for m in row['decision_metrics_json'] if m['ad_variant_id']==a and m['scope']==x['scope']),None)
        check(bool(metric),'Missing metric')
        if metric:
            check(metric['secondary']['meets_limit'] is True,'Unapproved risk')
            check(metric['primary']['name']==r['objective'] and metric['secondary']['name']==r['secondary_metric'],'Metric definition')
        if not metric:
            continue
        deliveries = [d for d in e['deliveries'] if (d['ad_id'],d['scope_id'])==(a,s)]
        check(bool(deliveries),'No delivery')
        cost = Decimal(0)
        count = num = den = 0
        for d in deliveries:
            cost += Decimal(str(d['spend_usd']))
            for table,field,key in [('outcome_reports','event','success_event'),('secondary_reports','metric','secondary_metric')]:
                rows = [z for z in e[table] if z['delivery_id']==d['delivery_id'] and z[field]==r[key]
                        and z.get('stage','outcome')=='outcome']
                if field=='event' and 'signed seven-day reconciliation' in r['question']:
                    rows = [z for z in rows if 'Signed seven-day reconciliation' in (z['measurement_definition'] or '')]
                if not rows:
                    errors.append('Missing source')
                    continue
                z = max(rows,key=lambda y:y['reported_on'])
                check(z['report_id'] in cited,'Missing metric citation')
                if field=='event':
                    check((z['settles_on'] or '')<=r['as_of'] and z['count'] is not None,'Unsettled primary')
                    count += z['count'] or 0
                elif (z['settles_on'] or '')<=r['as_of']:
                    num += z['numerator'] or 0
                    den += z['denominator'] or 0
                else:
                    check('worst_case_pct' in metric['secondary'],'Pending risk')
        check(count>=t['minimum'] and count>0,'Unsupported outcomes')
        if limit.get('remaining_capacity') is not None:
            check(Decimal(str(amount))*count<=cost*limit['remaining_capacity'],'Capacity exceeded')
        rate = 100*num/den if den else metric['secondary'].get('worst_case_pct')
        ceiling = float(r['secondary_limit_pct'])
        check(rate is not None and (rate<=ceiling if r['secondary_operator']=='<=' else rate>=ceiling),'Risk limit')
        if den:
            check(abs(rate-(metric['secondary']['value'] or 0))<1e-6,'Secondary mismatch')
        if count and cost:
            basis = Decimal(str(amount)) if t['exclusive'] else cost
            units = int(basis*count//cost)
            value = cost/count if r['objective']=='cost_per_outcome' else Decimal(units)
            if r['objective']=='net_value':
                signed = re.search(r'Contribution is \$([\d.]+)',limit.get('reason',''))
                price = signed[1] if signed else t['values'].get(a) or r['outcome_value_usd']
                value = units*(Decimal(price or '0')-Decimal(r['incentive_cost_usd'] or '0'))-basis
                check(value>0,'Nonpositive contribution')
            check(abs(float(value)-metric['primary']['value'])<1e-6,'Primary mismatch')
    check(group<=t['shared']+1e-6,'Shared cap')
    check(not t['exclusive'] or len(funded)<=1,'Exclusive booking')
    balance = row['unallocated_budget_usd']
    check(balance>=0 and abs(sum(spent.values())+balance-float(r['budget_usd']))<1e-6,'Budget mismatch')
    analyzed = set()
    for c in row['comparisons_json']:
        for key in ['arms','held_fixed','varied']:
            check(isinstance(c[key],list) and all(isinstance(x,str) for x in c[key]),'Invalid '+key)
        if c['status']=='analyzed':
            cid = c['comparison_id']
            analyzed.add(cid)
            arms = {x['arm_id'] for x in e['ab_tests'] if x['comparison_id']==cid}
            check(len(arms)>=2 and set(c['arms'])==arms and bool(c['finding']), 'Unverified comparison')
        else:
            check(c['status']=='proposed' and c['comparison_id'] is None and bool(c.get('decision_rule')),'Test design')
            if 'estimated_cost_usd' in c:
                check(c['fits_budget']==(c['estimated_cost_usd']<=balance) and
                      c['available_for_test_usd']==balance,'Test budget')
    check(all(not x['complete'] or x['comparison_id'] in analyzed for x in e['comparison_analysis']), 'Missing comparison')
    for c in row['creative_recommendations_json']:
        check(c.get('ad_variant_id') in ids or c.get('ad_variant_id') is None,'Unknown creative')
        check(bool(c.get('reference')), 'Missing creative evidence')
    proof(row,e,check,review,model)
    return dict(verdict='FAIL' if errors else 'REVIEW' if review else 'PASS',
                reasons=errors+review or ['Cutoff, citations, budget and funded metrics checked'],
                sources=len(cited), placements=len(funded))

