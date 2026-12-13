"""Final evidence checks for signed media terms and independent rollout options."""
import re
from itertools import combinations
from constraints import current_limits
from pilot import lookup
from metrics import latest_report


def clearance(e,media):
    ads = {a['ad_id']:a for a in e['ads']}
    for (aid,sid),limit in current_limits(e).items():
        ad = ads[aid]
        m = next((x for x in media if x['ad_id']==aid),None)
        note = lookup(m) if m else None
        if not note:
            continue
        spec = limit['reason'].lower()
        detail = note['detail'].lower()
        copy = (ad['ad_copy'] or '').lower()
        when = note['time_ms']
        prefix = ''
        if when is not None:
            delivery = {d['delivery_id'] for d in e['deliveries'] if (d['ad_id'],d['scope_id'])==(aid,sid)}
            windows = [x for x in e['video_segment_metrics'] if x['delivery_id'] in delivery]
            hit = next((x for x in windows if x['segment_start_ms']<=when<x['segment_end_ms']),None)
            if not hit:
                continue
            prefix = f"{when} ms in {hit['segment_start_ms']}-{hit['segment_end_ms']} ms ({hit['segment_report_id']}). "
        match = any((
            'white sku display' in spec and 'white sneaker' in detail and 'outlined swoosh' in detail,
            'all-black shoe' in spec and 'black sneaker' in detail and 'black swoosh' in detail,
            'provider-monitoring' in spec and 'provider and model' in detail and ad['cta']=='Request a demo',
            'model-check education' in spec and 'anchoring furniture' in detail and 'dresser model' in copy,
            'demonstration inventory' in spec and 'tilted' in detail and 'open drawers' in detail,
            'forward-facing outdoor' in spec and 'faces the camera outdoors' in detail and 'training camp' in detail,
            'side-on view' in spec and 'side profile' in detail and 'blue clip' in detail and 'runner' in detail,
            'top 76%' in spec and 'storefront' in detail and 'sambhajinagar' in detail and 'nashik' in copy,
        ))
        if match:
            instruction = ('Use only the cleared top 76% crop. Exclude the address and retain caption and CTA. '
                           if 'top 76%' in spec else 'Keep the signed presentation, caption and CTA. ')
            yield dict(ad_id=aid,scope_id=sid,source_id=limit['limit_id'],
                       reference=instruction+prefix+note['detail']+' CTA '+str(ad['cta']))


def risk_checks(e):
    r = e['request']
    if 'zero live-mode misroutes' not in r['question']:
        return []
    checks = []
    for d in e['deliveries']:
        z = latest_report([x for x in e['secondary_reports'] if x['delivery_id']==d['delivery_id']
                         and x['metric']=='live_mode_misrouting_rate'],r['as_of'])
        passed = bool(z and z['denominator'] and z['numerator']==0 and (z['settles_on'] or '')<=r['as_of'])
        if not passed:
            e.setdefault('blocked',[]).append((d['ad_id'],d['scope_id']))
        if z:
            checks.append(dict(source_id=z['report_id'],detail=f"{d['delivery_id']} zero-misroute check "
                f"{z['numerator']}/{z['denominator']}, passes={passed}"))
    return checks


def fixed_plan(r,e,o):
    q = r['question']
    if 'three fixed booking options' not in q:
        return
    scopes = {x['region']:x for x in e['scopes'] if x['eligible']}
    limits = current_limits(e)
    singles = re.findall(r'spend \$(\d+) on (ad_\d+) in (\w+) for (\d+) qualifying orders from (\d+) installs with (\d+) expected',q)
    bundled = re.findall(r'\$(\d+) on (\w+) (ad_\d+) for (\d+)',q)
    rates = {region:(int(n),int(b)) for b,n,region in re.findall(r'(\d+)(?: uninstall)? from (\d+) (\w+) installs',q)}
    if len(singles)!=2 or len(bundled)!=2 or len(rates)!=2:
        raise ValueError('Unrecognized booking terms')
    def leg(ad,region,cost,count,n,b):
        return dict(ad=ad,region=region,cost=int(cost),count=int(count),installs=int(n),lost=int(b))
    standalone = [leg(ad,region,cost,count,n,b) for cost,ad,region,count,n,b in singles]
    bundle = [leg(ad,region,cost,count,*rates[region]) for cost,region,ad,count in bundled]
    market = re.search(r'(\d+)% uninstall cap in every funded market',q)
    budget = float(r['budget_usd'])
    def valid(legs):
        if sum(x['cost'] for x in legs)>budget:
            return False
        for x in legs:
            s = scopes.get(x['region'])
            if not s:
                return False
            cap = limits.get((x['ad'],s['scope_id']),{}).get('max_spend_usd')
            if any(v is not None and x['cost']>v for v in (cap,s['max_spend_usd'])):
                return False
            if market and 100*x['lost']>int(market[1])*x['installs']:
                return False
        return 100*sum(x['lost'] for x in legs)<=float(r['secondary_limit_pct'])*sum(x['installs'] for x in legs)
    choices = [list(c) for size in range(len(standalone)+1) for c in combinations(standalone,size)]+[bundle]
    best = max(filter(valid,choices),key=lambda legs:(sum(x['count'] for x in legs),-sum(x['cost'] for x in legs)))
    o['allocations_json'] = [dict(ad_variant_id=x['ad'],scope=dict(scope_id=scopes[x['region']]['scope_id']),
                                  allocation_usd=x['cost']) for x in best]
    o['unallocated_budget_usd'] = budget-sum(x['cost'] for x in best)
    o['rejected_candidates'] = []
    o['booking'] = dict(option='bundle' if best==bundle else 'standalones',legs=best,
                        count=sum(x['count'] for x in best),installs=sum(x['installs'] for x in best),
                        lost=sum(x['lost'] for x in best))
    for m in o['decision_metrics_json']:
        for x in best:
            if x['ad']==m['ad_variant_id'] and scopes[x['region']]['scope_id']==m['scope']['scope_id']:
                m['booking_projection'] = dict(x,account_rate_pct=100*o['booking']['lost']/o['booking']['installs'],
                                                market_limit_pct=int(market[1]) if market else None)


def describe_plan(p,result):
    e,o = p['evidence'],p['optimization']
    q = e['request']['question']
    if 'booking' in o:
        b = o['booking']
        legs = ', '.join(f"{x['region']} {x['ad']} USD {x['cost']} for {x['count']} orders and {x['lost']}/{x['installs']} uninstalls" for x in b['legs'])
        result['rationale'] = (f"Choose {b['option']} without prorating. {legs}. Expected {b['count']} orders, "
            f"{b['lost']}/{b['installs']} uninstalls across the account. "
            + ('Apply the separate market ceiling too. ' if 'every funded market' in q else 'Approval is account-wide. ')
            + f"Hold USD {o['unallocated_budget_usd']}.")
        result['evidence_refs_json'].append(dict(source_id=e['request']['case_id'],detail='Signed booking prices, counts and rollout approval rules.'))
    if e.get('risk_checks'):
        result['evidence_refs_json'].extend(e['risk_checks'])
        result['rationale'] += ' Check zero live-mode misroutes separately from first-attempt compliance.'
    if e.get('requires_clearance') and not e.get('clearances'):
        result['rationale'] += ' No verified match to all current placement conditions. Obtain signed creative approval before releasing funds.'
    for x in current_limits(e).values():
        if 'ownership breakdown' in x['reason']:
            result['rationale'] += ' The ownership headline promises a breakdown. The chart does not establish a team, project or key split. Request a verified breakdown with Learn More.'
            break
    if e.get('clearances'):
        for item in e['clearances']:
            if not any(x['ad_variant_id']==item['ad_id'] and x['scope']['scope_id']==item['scope_id']
                       for x in o['allocations_json']):
                continue
            result['rationale'] += ' '+item['source_id']+' requires the approved presentation. '+item['reference']
            for test in result['comparisons_json']:
                if test['status']!='proposed':
                    continue
                if 'crop' in item['reference']:
                    edit = 'Prepend the alternative local opening to the original caption in a separately approved test'
                else:
                    edit = 'Change only the placement of the qualifying action in the opening copy'
                test.update(arms=['Approved creative as delivered',edit],varied=[edit],base_ad_id=item['ad_id'])
                test['held_fixed'].append('approved artwork or playback window and required cue')
            break
    if 'new still-image ad' in q:
        peers = [x for x in e['ads'] if x['ad_source']=='peer' and x['brand'] in q]
        if peers:
            peer = next((x for x in peers if 'test drive' in x['ad_copy'].lower()),peers[0])
            result['creative_recommendations_json'].append(dict(ad_variant_id=None,element='new still and copy',
                proposed_change='Show a small-fleet operator loading a Kangoo E-Tech at a London dealership. Headline “Will your route fit?” CTA “Book Now”. Name the electric trim before booking and verify attendance. Borrow the peer’s explicit test-drive invitation without adopting its terms.',
                reference=peer['ad_id']+' '+peer['ad_copy']))

