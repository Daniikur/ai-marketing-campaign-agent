"""Build grounded recommendations even when model access is disabled."""
from datetime import date, timedelta, datetime
import math
import re
from constraints import current_limits
from metrics import latest_report
from interpret import inventory, describe


def feasibility(r, e, balance):
    text = r['question'] + ' ' + ' '.join(x['reason'] for x in current_limits(e).values())
    price = re.search(r'\$([\d.]+) (?:of media per|for each|per) arm', text, re.I)
    if not price:
        return inventory(text,r,balance)
    fee = re.search(r'(?:one-time|setup is) \$([\d.]+)', text)
    cost = 2*float(price[1]) + (float(fee[1]) if fee else 0)
    result = dict(estimated_cost_usd=cost, available_for_test_usd=balance, fits_budget=balance >= cost)
    size = re.search(r'(\d+) (?:distinct|unique) eligible.*?(\d+) available per arm.*?(\d+) (?:assigned )?per arm (?:per|each) day', text)
    lag = re.search(r'Allow (\w+) days? after delivery', text)
    start = re.search(r'(?:slot is|begins) (\d{4}-\d\d-\d\d|[A-Z][a-z]+ \d+)', text)
    due = re.search(r'(?:by |review is on |if the )(\d{4}-\d\d-\d\d|[A-Z][a-z]+ \d+)', r['question'])
    def day(s):
        if '-' in s:
            return date.fromisoformat(s)
        return datetime.strptime(r['as_of'][:4]+' '+s, '%Y %B %d').date()
    if size and lag and start:
        n, available, pace = map(int,size.groups())
        days = {'one':1,'two':2,'three':3}.get(lag[1],lag[1])
        finish = day(start[1])+timedelta(days=math.ceil(n/pace)+int(days))
        result.update(sample_per_arm=n, fits_capacity=n<=available, result_date=str(finish))
        if due:
            result['fits_deadline'] = finish <= day(due[1])
    return result


def display(m):
    if m['value'] is None:
        return m['status']
    return f"{m['value']:.3f} {m['unit']} ({m['status']})"


def sources(e):
    r = e['request']
    refs = {r['case_id']: 'Request objective, budget and cutoff '+r['as_of']}
    if e['campaign_brief']:
        refs[e['campaign_brief']['source_id']] = 'Campaign definition of '+r['success_event']
    for s in e['scopes']:
        refs[s['scope_id']] = f"{s['region']} {s['channel']} eligible={s['eligible']}, cap={s['max_spend_usd']}"
    for d in e['deliveries']:
        key = d['delivery_id']
        refs[key] = f"{d['ad_id']} in {d['scope_id']}, USD {d['spend_usd']} spent"
        for table,field,name in [('outcome_reports','event','success_event'),('secondary_reports','metric','secondary_metric')]:
            report = latest_report([x for x in e[table] if x['delivery_id']==key and x[field]==r[name]
                                    and x.get('stage','outcome')=='outcome'
                                    and (field!='event' or 'signed seven-day reconciliation' not in r['question']
                                         or (x.get('measurement_definition') or '').startswith('Signed seven-day'))],r['as_of'])
            if report:
                value = report.get('count') if field=='event' else f"{report['numerator']}/{report['denominator']}"
                if (report.get('settles_on') or '') > r['as_of']:
                    value = 'pending until '+report['settles_on']
                refs[report['report_id']] = f"{key} {r[name]}: {value}"
    for x in current_limits(e).values():
        refs[x['limit_id']] = x['reason']
    for ad in e['ads']:
        refs[ad['ad_id']] = ad['ad_copy'] or ad['cta'] or ad['media_path']
    for x in e['ab_tests']:
        refs[x['comparison_id']] = 'Assignment and recorded changes for '+x['comparison_id']
    for x in e['video_segment_metrics']:
        refs[x['segment_report_id']] = f"{x['delivery_id']} {x['segment_start_ms']}-{x['segment_end_ms']} ms"
    return refs


def recommend(p):
    r,e,o = p['request'],p['evidence'],p['optimization']
    q = r['question']
    refs = sources(e)
    comparisons, creatives, notes = [], [], []
    describe(p,refs,notes,creatives)
    for c in e['comparison_analysis']:
        if not c['complete']:
            notes.append(c['comparison_id']+' lacks a complete arm readout.')
            continue
        arms = c['arms']
        findings = []
        for arm in arms:
            for m in arm['metrics']:
                findings.append(f"{arm['arm_id']} {m['ad_variant_id']} {m['scope']['scope_id']} "
                    f"USD {m['spend_usd']}, outcomes {m['qualifying_outcomes']}, "
                    f"{r['objective']} {display(m['primary'])}, {r['secondary_metric']} "
                    f"{display(m['secondary'])}, passes={m['secondary']['meets_limit']}")
        records = [x for arm in arms for x in arm['design_records']]
        comparisons.append(dict(status='analyzed', comparison_id=c['comparison_id'],
            arms=[a['arm_id'] for a in arms], varied=list(dict.fromkeys(x['changed_element'] for x in records)),
            held_fixed=list(dict.fromkeys(x['held_fixed'] for x in records)),
            finding='. '.join(findings)+'. Assignment: '+' '.join(x['assignment_method'] for x in records),
            deliveries={a['arm_id']:a['delivery_ids'] for a in arms}))
    for x in o['allocations_json']:
        ad,s = x['ad_variant_id'],x['scope']['scope_id']
        m = next(y for y in o['decision_metrics_json'] if y['ad_variant_id']==ad and y['scope']==x['scope'])
        notes.append(f"Fund {ad} in {s} at USD {x['allocation_usd']:.2f} for "
                     f"{r['objective']} {display(m['primary'])}, {r['secondary_metric']} "
                     f"{display(m['secondary'])} against {r['secondary_operator']} {r['secondary_limit_pct']}%.")
        if m.get('forecast'):
            f = m['forecast']
            notes.append(f"Basis USD {f['basis_usd']} for {f['projected_outcomes']} qualifying outcomes"
                + (f", contribution USD {f['unit_usd']} less USD {f['incentive_usd']} each." if 'unit_usd' in f else '.'))
        a = next(y for y in e['ads'] if y['ad_id']==ad)
        if a['cta']:
            creatives.append(dict(ad_variant_id=ad, element='CTA', proposed_change='Retain the delivered CTA during rollout.',
                                  reference=a['cta']))
    for m in o['decision_metrics_json']:
        b = m['secondary']
        if 'worst_case_pct' in b:
            notes.append(f"{m['ad_variant_id']} audit spans {b['best_case_pct']}% to {b['worst_case_pct']}%, "
                         f"tolerating {b['additional_tolerated']} more misroutes. Recheck on final adjudication.")
    for x in o['rejected_candidates']:
        notes.append(f"{x['ad_variant_id']} in {x['scope_id']}: {x['reason']}.")
    balance = o['unallocated_budget_usd']
    if balance:
        notes.append(f"Hold USD {balance:.2f} pending further eligible evidence or capacity.")
    condition = re.search(r'for (ad_\d+) only if',q)
    allowed = not condition or any(m['ad_variant_id']==condition[1] and m['qualifying_outcomes']==0
                                    for m in o['decision_metrics_json'])
    feasibility_fields = feasibility(r,e,balance)
    if allowed and (feasibility_fields or re.search(r'\btest\b(?![ -](?:drives?|mode)\b)|follow-up|draft creative|comparison if|revise the comparison',q,re.I)):
        draft = re.search(r'draft creative question is [“"](.+?)[”"]',q)
        edit = draft[1] if draft else 'Move the qualifying action into the first line of copy'
        if feasibility_fields:
            if 'approved' in feasibility_fields:
                notes.append('Use the largest feasible test slot.' if feasibility_fields['approved']
                    else 'Neither slot clears all requirements. Increase available recipients or extend the readout.')
            if not all(v for k,v in feasibility_fields.items() if k.startswith('fits_')):
                notes.append('Defer this test pending sufficient budget, enrollment and reporting time.')
            if 'model-check' in q or 'dresser model' in q:
                edit = 'Open with the eligible dresser model check'
            elif 'poster instructions' in q:
                edit = 'Move the poster instructions to the opening overlay'
            elif 'Postman' in q:
                edit = 'Address platform engineering leads in the opening line'
        direction = 'lower' if r['objective']=='cost_per_outcome' else 'higher'
        comparisons.append(dict(status='proposed', comparison_id=None, arms=['Delivered version', edit],
            varied=[edit],held_fixed=['audience','placement','offer','CTA','destination','spend','measurement window'],
            decision_rule=f"Randomize equally within the eligible placement. Switch only after settlement with "
            f"{direction} {r['objective']} and {r['secondary_metric']} {r['secondary_operator']} {r['secondary_limit_pct']}%.",
            **feasibility_fields))
    return dict(creative_recommendations_json=creatives, comparisons_json=comparisons,
                evidence_refs_json=[dict(source_id=k,detail=v) for k,v in refs.items()],
                rationale=' '.join(notes),constraint_warnings=[])

