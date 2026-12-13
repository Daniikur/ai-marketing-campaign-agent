"""Traceable comparisons and test inventory calculations."""
from datetime import datetime, timedelta
from math import ceil
import re
from metrics import latest_report


def inventory(text, r, balance):
    start = re.search(r'Start ([A-Z][a-z]+ \d+)',text)
    due = re.search(r'by (?:the )?([A-Z][a-z]+ \d+)',r['question'])
    if not start or not due:
        return {}
    def day(m):
        return datetime.strptime(r['as_of'][:4]+' '+m[1],'%Y %B %d').date()
    alternatives = []
    for name,cost,n,rest in re.findall(r'(\w+) costs \$(\d+) total, needs (\d+) ([^.]+)',text):
        cap = re.search(r'has (\d+)',rest)
        pace = re.search(r'(\d+) per arm per day',rest)
        lag = re.search(r'allow (\w+) more days',text)
        if not (cap and pace and lag):
            continue
        days = {'one':1,'two':2,'three':3}.get(lag[1],lag[1])
        finish = day(start)+timedelta(days=ceil(int(n)/int(pace[1]))+int(days))
        alternatives.append(dict(slot=name,estimated_cost_usd=int(cost),sample_per_arm=int(n),
            available_for_test_usd=balance, fits_budget=int(cost)<=balance,
            fits_capacity=int(n)<=int(cap[1]), fits_deadline=finish<=day(due), result_date=str(finish)))
    if not alternatives:
        return {}
    def priority(x):
        return (all(x[k] for k in ('fits_capacity','fits_deadline','fits_budget')), x['sample_per_arm'])
    best = max(alternatives,key=priority)
    return dict(best, alternatives=alternatives, approved=priority(best)[0])


def describe(p, refs, notes, creatives):
    e,r = p['evidence'],p['request']
    q = r['question']
    scopes = {x['scope_id']:x for x in e['scopes']}
    for x in p['optimization']['allocations_json']:
        s = scopes[x['scope']['scope_id']]
        notes.append(f"{x['ad_variant_id']} serves {s['audience']} in {s['region']} via {s['channel']} on {s['os']}.")
    for d in e['deliveries']:
        did = d['delivery_id']
        reports = [x for x in e['outcome_reports'] if x['delivery_id']==did]
        if 'disagree' in q:
            for stage in ['funnel','outcome']:
                x = latest_report([x for x in reports if x['stage']==stage],r['as_of'])
                if x and (x['settles_on'] or '')<=r['as_of']:
                    refs[x['report_id']] = f"{did} {x['event']} {x['count']}"
                    notes.append(f"{did} recorded {x['count']} {x['event']}.")
            notes.append(f"Only {r['success_event']} qualifies.")
        if not re.search(r'\b'+re.escape(did)+r'\b',q):
            continue
        ad = next(a for a in e['ads'] if a['ad_id']==d['ad_id'])
        if ad['ad_source']=='peer' and ad['ad_copy']:
            quote = ad['ad_copy'].splitlines()[0]
            creatives.append(dict(ad_variant_id=None,element='opening copy',
                proposed_change='Test a client-specific opening that states the qualifying offer early. Keep the existing CTA.',
                reference=quote))
            notes.append(f"Use {ad['ad_id']} as inspiration only. Its opening reads “{quote}”.")
        comparable = False
        for x in reports:
            if x['measurement_definition'] and (x['settles_on'] or '')<=r['as_of']:
                refs[x['report_id']] = f"{did} {x['event']}: {x['measurement_definition']}"
                notes.append(f"{did} reports {x['count']} {x['event']}. {x['measurement_definition']}")
        client = [x for x in e['outcome_reports'] if x['event']=='outbound_click'
                  and x['delivery_id']!=did and (x['settles_on'] or '')<=r['as_of']]
        source = next((x for x in reports if x['event']=='outbound_click' and (x['settles_on'] or '')<=r['as_of']),None)
        for z in client:
            other = next(y for y in e['deliveries'] if y['delivery_id']==z['delivery_id'])
            s1,s2 = scopes[d['scope_id']], scopes[other['scope_id']]
            if not s2['eligible'] or not z['count']:
                continue
            refs[z['report_id']] = f"{z['delivery_id']} {z['count']} {z['measurement_definition']}"
            notes.append(f"{z['delivery_id']} has {z['count']} paid outbound clicks "
                         f"at USD {other['spend_usd']/z['count']:.3f} each. {z['measurement_definition']}")
            if source and source['count']:
                def window(x):
                    dates = re.findall(r'\d{4}-\d{2}-\d{2}',x['measurement_definition'] or '')
                    if len(dates)==2:
                        return (datetime.fromisoformat(dates[1])-datetime.fromisoformat(dates[0])).days+1
                comparable = (bool(window(z)) and window(z)==window(source)
                    and all(s1[k]==s2[k] for k in ('audience','region','language','channel'))
                    and all((x['measurement_definition'] or '').startswith('Paid outbound clicks.') for x in (source,z)))
                notes.append(f"{did} cost USD {d['spend_usd']/source['count']:.3f} per outbound click.")
        if comparable:
            notes.append('Use the matched duration and audience for a descriptive outbound-click benchmark only. '
                         'The reporting periods differ, so no causal comparison follows.')
        else:
            notes.append('Do not set a target from mismatched event definitions, incomplete windows or unmatched audiences.')
        if not any(x['event']==r['success_event'] and x['stage']=='outcome' for x in reports):
            notes.append(f"The extract cannot establish cost per {r['success_event']}.")
    if e.get('blocked') and not e.get('clearances') and e.get('requires_clearance'):
        notes.append('Hold placements until the supplied artwork or footage is verified against the current clearance.')

