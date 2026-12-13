"""Independent acceptance checks. No imports from the planner or its rule parser."""
import re
import math
from datetime import date, datetime, timedelta


def limits_for(e):
    eligible = {}
    cutoff = e['request']['as_of']
    for x in e['ad_limits']:
        if x['effective_on']<=cutoff and x['reported_on']<=cutoff:
            key = x['ad_id'],x['scope_id']
            eligible.setdefault(key,[]).append(x)
    return {k:max(v,key=lambda x:(x['effective_on'],x['reported_on'])) for k,v in eligible.items()}


def rules(r):
    q = r['question']
    pairs = re.findall(r'\$([0-9]+(?:\.[0-9]+)?)(?: per qualifying unit)? for (ad_\d+)',q)
    dates = re.findall(r'effective on (\d{4}-\d\d-\d\d)',q)
    values = {a:v for v,a in pairs} if dates and dates[0]<=r['as_of'] else {}
    caps = [(day,float(n)) for day,n in re.findall(
        r'shared cap published.*?(\d{4}-\d\d-\d\d).*?\$(\d+(?:\.\d+)?)',q)
        if day<=r['as_of']]
    minimum = re.search(r'(\d+) confirmed outcomes before funding',q)
    return dict(shared=max(caps)[1] if caps else float(r['budget_usd']),
        group=re.findall(r'ad_\d+',q.split('together.')[0]) if caps else [],
        minimum=int(minimum[1]) if minimum else 0, values=values,
        exclusive=bool(values or 'full-budget alternatives' in q or 'No partial blocks' in q))


def test_audit(c,r,e,check):
    text = r['question']+' '+' '.join(x['reason'] for x in limits_for(e).values())
    price = re.search(r'\$(\d+) (?:of media per arm|for each arm|per arm)',text)
    setup = re.search(r'(?:one-time |setup is )\$(\d+)',text)
    if price:
        expected = 2*int(price[1])+(int(setup[1]) if setup else 0)
        check(c.get('estimated_cost_usd')==expected,'Both arms and fees')
    if 'slots attach' in text:
        options = c.get('alternatives',[])
        check(len(options)==2,'Test inventory absent')
        for opt in options:
            match = re.search(re.escape(opt['slot'])+r' costs \$(\d+) total, needs (\d+) ([^.]+)',text)
            check(bool(match),'Unknown slot')
            if match:
                cap = re.search(r'has (\d+)',match[3])
                pace = re.search(r'(\d+) per arm per day',match[3])
                check(int(match[1])==opt['estimated_cost_usd'] and int(match[2])==opt['sample_per_arm']
                      and (int(cap[1])>=int(match[2]))==opt['fits_capacity'],'Slot terms')
                check_date(opt,text,r,int(match[2]),int(pace[1]),check)
        feasible = [x for x in options if all(x[k] for k in ('fits_capacity','fits_deadline','fits_budget'))]
        check(bool(feasible)==c.get('approved'),'Slot approval')
        if feasible:
            check(max(x['sample_per_arm'] for x in feasible)==c['sample_per_arm'],'Slot size')
    elif 'full delivery days' in text:
        size = re.search(r'(\d+) (?:unique|distinct) eligible',text)
        pace = re.search(r'(\d+) (?:assigned )?per arm (?:each|per) day',text)
        cap = re.search(r'(\d+) available per arm',text)
        if size and pace and cap:
            check(c.get('fits_capacity')==(int(size[1])<=int(cap[1])),'Enrollment limit')
            check_date(c,text,r,int(size[1]),int(pace[1]),check)


def check_date(c,text,r,n,pace,check):
    start = re.search(r'(?:Start |slot is |begins )([A-Z][a-z]+ \d+|\d{4}-\d\d-\d\d)',text)
    due = re.search(r'([A-Z][a-z]+ \d{1,2})\b',r['question'])
    def parse(s):
        return date.fromisoformat(s) if '-' in s else datetime.strptime(s+' '+r['as_of'][:4],'%B %d %Y').date()
    if start and due and re.search(r'allow two (more )?days',text,re.I):
        finish = parse(start[1])+timedelta(days=(n+pace-1)//pace+2)
        check(c.get('result_date')==str(finish) and c.get('fits_deadline')==(finish<=parse(due[1])),
              'Settlement deadline')


def proof(row,e,check,review,model):
    r = e['request']
    q = r['question']
    ad = {a['ad_id']:a for a in e['ads']}
    deliveries = {d['delivery_id']:d for d in e['deliveries']}
    scopes = {s['scope_id'] for s in e['scopes'] if s['eligible']}
    refs = {x['source_id'] for x in row['evidence_refs_json']}
    proposals = [x for x in row['comparisons_json'] if x['status']=='proposed']
    for c in proposals:
        test_audit(c,r,e,check)
    if ('of media per arm' in q or any('full delivery days' in x['reason'] for x in limits_for(e).values())):
        check(bool(proposals),'Priced test missing')
    signed_text = ' '.join(x['reason'] for x in limits_for(e).values())
    if (re.search('placement approval requires|artwork clearance|placement sign-off|signed handoff|trafficking handoff',
                  q+' '+signed_text,re.I) or e.get('blocked')):
        review.append('Check artwork against signed clearance')
    if model:
        review.append('Verify model interpretation against primary evidence')
    if e['ab_tests']:
        analyzed = {c['comparison_id']:c for c in row['comparisons_json'] if c['status']=='analyzed'}
        for cid in {x['comparison_id'] for x in e['ab_tests']}:
            rows = sorted([x for x in e['ab_tests'] if x['comparison_id']==cid],key=lambda x:x['arm_id'])
            c = analyzed.get(cid,{})
            if len(rows)!=2 or not (c.get('isolated_edit') or c.get('bundle')) or not c.get('delta'):
                review.append('Check assignment, pooling or settlement')
                continue
            d1,d2 = [deliveries[x['delivery_id']] for x in rows]
            a,b = [ad[d['ad_id']] for d in (d1,d2)]
            bundle = c.get('bundle',{})
            if bundle:
                check(a['cta']!=b['cta'] and bundle['cta']==[a['cta'],b['cta']] and
                      not c.get('isolated_edit') and len(c['varied'])>=2 and
                      any('original CTA' in x['held_fixed'] for x in proposals),'Confounded treatment')
            else:
                check(a['cta']==b['cta'],'Changed CTA')
            check(a['media_path']==b['media_path'] and
                  b['ad_copy'].strip()==((c.get('isolated_edit') or bundle['opening'])+'\n'+a['ad_copy']).strip()
                  and all('random' in x['assignment_method'].lower() for x in rows)
                  and all(d1[k]==d2[k] for k in ('scope_id','delivery_date','spend_usd')),
                  'Unsubstantiated single edit')
            raw = []
            for d in (d1,d2):
                out = [x for x in e['outcome_reports'] if x['delivery_id']==d['delivery_id']
                       and x['stage']=='outcome' and x['event']==r['success_event']]
                risk = [x for x in e['secondary_reports'] if x['delivery_id']==d['delivery_id']
                        and x['metric']==r['secondary_metric']]
                if not out or not risk:
                    break
                x,y = [max(z,key=lambda z:z['reported_on']) for z in (out,risk)]
                if not x['count'] or not y['denominator'] or y['numerator'] is None:
                    break
                check({x['report_id'],y['report_id'],d['delivery_id'],cid}<=refs,'Incomplete arm citations')
                if r['objective']=='net_value':
                    primary = x['count']*float(r['outcome_value_usd'] or 0)-d['spend_usd']
                else:
                    primary = d['spend_usd']/x['count'] if r['objective']=='cost_per_outcome' else x['count']
                raw.append((primary,100*y['numerator']/y['denominator']))
            if len(raw)==2:
                for i,k in enumerate(('primary','secondary_pp')):
                    check(math.isclose(c['delta'][k],raw[1][i]-raw[0][i],abs_tol=1e-6),'Incorrect arm delta')
            else:
                review.append('Arm results incomplete')
        return
    if q.startswith(('Which creative earns','The latest performance deck')):
        for d in deliveries.values():
            if d['scope_id'] not in scopes:
                continue
            a = ad[d['ad_id']]
            proof = [c for c in row['creative_recommendations_json'] if c.get('ad_variant_id')==a['ad_id']
                     and c.get('reference') and c['reference'] in (a['ad_copy'] or '')
                     and d['scope_id'] in c['proposed_change']]
            if not proof or a['ad_id'] not in refs or d['delivery_id'] not in refs:
                review.append('Missing placement-specific copy evidence')
                break
        return
    target = re.search(r'for (ad_\d+) only if',q)
    if target:
        eligible = {k for k,d in deliveries.items() if d['ad_id']==target[1] and d['scope_id'] in scopes}
        zeros = []
        for k in eligible:
            reports = [x for x in e['outcome_reports'] if x['delivery_id']==k and x['stage']=='outcome'
                       and x['event']==r['success_event']]
            if reports:
                z = max(reports,key=lambda x:x['reported_on'])
                zeros.append(z['count']==0 and (z['settles_on'] or '')<=r['as_of'])
        check(bool(proposals)==any(zeros),'Settled zero condition')
        if not eligible or not all(c.get('base_ad_id')==target[1] for c in proposals) or 'zero' not in row['rationale']:
            review.append('Check cohort test trigger')
        return
    if 'awaiting approval' in q:
        if not proposals or not all(c.get('approval_status')=='pending' and
            r['objective'] in c['decision_rule'] and r['secondary_metric'] in c['decision_rule'] and
            len(c['arms'])==2 and len(c['varied'])==1 and len(c['held_fixed'])>=4 for c in proposals):
            review.append('Unresolved test approval or design')
        return
    if q.startswith('A past campaign report'):
        named = re.search(r'delivery_\d+',q)
        if not named or named[0] not in deliveries:
            review.append('Reference unavailable')
            return
        named_id = named[0]
        reports = [x for x in e['outcome_reports'] if x['delivery_id']==named_id]
        other = [x for x in e['outcome_reports'] if x['delivery_id']!=named_id and
                 x['event']=='outbound_click' and deliveries[x['delivery_id']]['scope_id'] in scopes]
        if len(other)!=1 or not reports or not {x['report_id'] for x in reports+other}<=refs:
            review.append('Verify reference and client definitions')
            return
        target = other[0]
        d = deliveries[target['delivery_id']]
        rationale = row['rationale']
        if not target['count'] or f"{d['spend_usd']/target['count']:.3f}" not in rationale:
            review.append('Missing client benchmark')
            return
        src = deliveries[named_id]
        inputs = [x for x in reports if x['event']=='outbound_click']
        if inputs and inputs[0]['count']:
            x = inputs[0]
            s1,s2 = [next(s for s in e['scopes'] if s['scope_id']==z['scope_id']) for z in (src,d)]
            def duration(z):
                days = re.findall(r'\d{4}-\d{2}-\d{2}',z['measurement_definition'] or '')
                return (date.fromisoformat(days[1])-date.fromisoformat(days[0])).days if len(days)==2 else None
            match = (duration(target)==duration(x) and duration(x) is not None
                     and all(s1[k]==s2[k] for k in ('audience','region','language','channel'))
                     and all('Paid outbound clicks.' in (z['measurement_definition'] or '') for z in (target,x)))
            if (f"{src['spend_usd']/x['count']:.3f}" not in rationale or
                match!=('descriptive outbound-click benchmark only' in rationale)):
                review.append('Reference duration or cost mismatch')
        elif not ('partial' in rationale and 'Do not set a target' in rationale):
            review.append('Incomplete session export')
        return
    if re.search(r'\b(creative|benchmark|video|image|peer|footage|poster|opening|caption|comparison|test)\b',q,re.I):
        review.append('Review qualitative evidence or benchmark')

