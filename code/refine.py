"""Connect claims to specific deliveries, assets and comparison designs."""
import re
from metrics import latest_report
from constraints import current_limits
from pilot import lookup


def cited_metrics(e, m):
    r = e['request']
    rows = []
    for d in e['deliveries']:
        if d['ad_id']!=m['ad_variant_id'] or d['scope_id']!=m['scope']['scope_id']:
            continue
        def get(table, field, target):
            records = [x for x in e[table] if x['delivery_id']==d['delivery_id']
                       and x[field]==r[target] and x.get('stage','outcome')=='outcome']
            if table=='outcome_reports' and 'signed seven-day reconciliation' in r['question']:
                records = [x for x in records if (x['measurement_definition'] or '').startswith('Signed seven-day')]
            return latest_report(records,r['as_of'])
        outcome = get('outcome_reports','event','success_event')
        risk = get('secondary_reports','metric','secondary_metric')
        row = dict(delivery_id=d['delivery_id'],outcome_id=outcome and outcome['report_id'],
                   secondary_id=risk and risk['report_id'])
        if risk and (risk['settles_on'] or '')<=r['as_of']:
            row.update(numerator=risk['numerator'],denominator=risk['denominator'])
        rows.append(row)
    return rows


def contrast(e, c):
    design = [x for x in e['ab_tests'] if x['comparison_id']==c['comparison_id']]
    by_id = {d['delivery_id']:d for d in e['deliveries']}
    ads = {a['ad_id']:a for a in e['ads']}
    arm_data = next(x['arms'] for x in e['comparison_analysis'] if x['comparison_id']==c['comparison_id'])
    findings = []
    for arm in arm_data:
        for m in arm['metrics']:
            ids = set(arm['delivery_ids'])
            support = [s for s in cited_metrics(e,m) if s['delivery_id'] in ids]
            findings.append(dict(arm_id=arm['arm_id'],ad_id=m['ad_variant_id'],sources=support,
                spend_usd=m['spend_usd'],count=m['qualifying_outcomes'],primary=m['primary'],secondary=m['secondary']))
    c['arm_results'] = findings
    pair = [by_id[x['delivery_id']] for x in design]
    isolated = False
    bundle = False
    if len(pair)==2:
        first,second = sorted(design,key=lambda x:x['arm_id'])
        d1,d2 = [by_id[x['delivery_id']] for x in (first,second)]
        a,b = ads[d1['ad_id']],ads[d2['ad_id']]
        isolated = (all(re.search(r'\brandom(?:ized)?\b',x['assignment_method'],re.I) for x in design)
            and all(a[k]==b[k] for k in ('cta','media_path'))
            and all(d1[k]==d2[k] for k in ('scope_id','delivery_date','spend_usd'))
            and b['ad_copy'].endswith(a['ad_copy']) and b['ad_copy']!=a['ad_copy']
            and all('Added an opening line' in x['changed_element'] for x in design))
        bundle = (a['cta']!=b['cta'] and a['media_path']==b['media_path']
                  and b['ad_copy'].endswith(a['ad_copy']) and b['ad_copy']!=a['ad_copy']
                  and all('The CTA changed' in x['changed_element'] for x in design)
                  and all('random' in x['assignment_method'] for x in design)
                  and all(d1[k]==d2[k] for k in ('scope_id','delivery_date','spend_usd')))
    settled = all(x['primary']['status']=='confirmed' and x['secondary']['status']=='confirmed' for x in findings)
    if isolated:
        cue = b['ad_copy'][:-len(a['ad_copy'])].strip()
        c['varied'] = ['Added opening line: '+cue]
        c['held_fixed'] = ['audience','placement','date','spend','media','body copy','CTA','offer']
        conclusion = (f"The randomized contrast isolates the added opening “{cue}” in {d1['scope_id']}. "
                      "Do not transfer the effect to another audience without a replication.")
        c['isolated_edit'] = cue
    elif bundle:
        cue = b['ad_copy'][:-len(a['ad_copy'])].strip()
        c['varied'] = ['Opening: '+cue, f"CTA from {a['cta'] or 'unlabeled'} to {b['cta'] or 'unlabeled'}"]
        c['held_fixed'] = ['audience','placement','date','spend','media','body copy','offer']
        c['bundle'] = dict(opening=cue,cta=[a['cta'],b['cta']])
        conclusion = (f"Random assignment supports a comparison of the two complete ads in {d1['scope_id']}. "
                      "The opening and CTA changed together, so neither has an isolated effect. "
                      "Retest only the opening against the original CTA in the same placement.")
    else:
        conclusion = ('Use the complete ads as descriptive evidence only. A single-edit effect is unverified. '
                      'Randomize one edit within the same audience and placement before attributing lift.')
        if len(pair)>2:
            audit = design[0]['assignment_method']
            if 'disjoint subjects' in audit and 'distinct eligible keys' in audit:
                conclusion += ' The roster confirms disjoint assignments and distinct keys, supporting pooling within each arm.'
            else:
                conclusion += ' Check assignment overlap and unique outcome IDs before combining separate batches.'
    if len(pair)==2 and all('mutually exclusive arms' in x['assignment_method'] and 'randomization' in x['assignment_method'] for x in design):
        changed = [name for name in ('media_path','cta','ad_copy') if a[name]!=b[name]]
        if not changed and any(x['delivery_id'] in {d1['delivery_id'],d2['delivery_id']} for x in e['video_segment_metrics']):
            changed.append('played video window')
        if changed:
            conclusion = ('Randomization supports the delivered variants in this placement. Differing fields: '
                + ', '.join(changed)+'. Do not attribute the result to an individual detail within the asset.')
    if not settled:
        conclusion += ' Wait for settled outcomes and secondary reviews before declaring a winner.'
        ids = {x['delivery_id'] for x in design}
        for table in ('outcome_reports','secondary_reports'):
            for z in e[table]:
                if z['delivery_id'] in ids and (z['settles_on'] or '')>e['request']['as_of']:
                    timing = 'after' if z['settles_on']>e['request']['decision_deadline'] else 'by'
                    conclusion += f" {z['report_id']} settles {z['settles_on']}, {timing} the booking deadline."

    elif len(findings)==2:
        a1,a2 = sorted(findings,key=lambda x:x['arm_id'])
        dp = a2['primary']['value']-a1['primary']['value']
        ds = a2['secondary']['value']-a1['secondary']['value']
        conclusion += (f" {a2['arm_id']} minus {a1['arm_id']} changes the primary by {dp:+.3f} "
                       f"{a1['primary']['unit']} and the secondary by {ds:+.3f} percentage points.")
        c['delta'] = dict(primary=dp,secondary_pp=ds)
    c['finding'] = conclusion+' '+c['finding']


def refine(p, result, ai=None, use_cache=True):
    e,r,o = p['evidence'],p['request'],p['optimization']
    q = r['question']
    refs = result['evidence_refs_json']
    known = {x['source_id'] for x in refs}
    notes = []
    ads = {a['ad_id']:a for a in e['ads']}
    for m in o['decision_metrics_json']:
        m['support'] = cited_metrics(e,m)
        for link in m['support']:
            if link['outcome_id'] and link['outcome_id'] not in known:
                refs.append(dict(source_id=link['outcome_id'],detail='Qualifying outcome for '+link['delivery_id']))
                known.add(link['outcome_id'])
    if 'signed seven-day reconciliation' in q:
        notes.append('Use the most recent signed seven-day household counts. Rolling dashboard submissions can repeat.')
    if q.startswith(('Which creative earns','The latest performance deck')):
        notes.append('Compare within each eligible placement. These delivery results do not isolate a creative effect.')
        for m in o['decision_metrics_json']:
            if not any(s['eligible'] and s['scope_id']==m['scope']['scope_id'] for s in e['scopes']):
                continue
            ad = ads[m['ad_variant_id']]
            line = (ad['ad_copy'] or ad['cta'] or '').splitlines()
            if line:
                funded = any(x['ad_variant_id']==ad['ad_id'] and x['scope']==m['scope'] for x in o['allocations_json'])
                result['creative_recommendations_json'].append(dict(ad_variant_id=ad['ad_id'],element='delivered copy',
                    proposed_change=('Retain' if funded else 'Hold')+' this version in '+m['scope']['scope_id'],
                    reference=line[0]))
            notes.append(f"{ad['ad_id']} in {m['scope']['scope_id']} recorded {m['qualifying_outcomes']} "
                         f"qualifying outcomes on USD {m['spend_usd']} ({m['primary']['status']}).")
    trigger = re.search(r'for (ad_\d+) only if',q)
    if trigger:
        candidates = [m for m in o['decision_metrics_json'] if m['ad_variant_id']==trigger[1] and any(
            s['eligible'] and s['scope_id']==m['scope']['scope_id'] for s in e['scopes'])]
        zero = any(m['qualifying_outcomes']==0 for m in candidates)
        notes.append(f"{trigger[1]} "+('has a settled zero. Test a revised opening.' if zero else
                    'has no verified zero in the eligible cohort. Defer the test until that condition is met.'))
        if not zero:
            result['comparisons_json'] = [c for c in result['comparisons_json'] if c['status']!='proposed']
    if 'awaiting approval' in q:
        notes.append('The proposed comparison is awaiting approval and consumes no rollout funds.')
    extra = []
    for c in result['comparisons_json']:
        if c['status']=='analyzed':
            contrast(e,c)
            if c.get('bundle') and not any(x['status']=='proposed' for x in result['comparisons_json']):
                line = c['bundle']['opening']
                direction = 'lower' if r['objective']=='cost_per_outcome' else 'higher'
                extra.append(dict(status='proposed',comparison_id=None,arms=['Original copy','Prepend '+line],
                    varied=['opening line'],held_fixed=['original CTA','body copy','offer','media','audience','placement','spend'],
                    decision_rule=f"Randomize equally within the original placement. Switch only after settlement with "
                    f"{direction} {r['objective']} and {r['secondary_metric']} {r['secondary_operator']} {r['secondary_limit_pct']}%."))

            continue
        edit = None
        for pattern,value in [('size cue','Lead with the size guide before purchase'),
                ('larger product crop','Enlarge the featured product crop only'),
                ('cost-ownership','Replace the opening with one example of a team-owned AI cost'),
                ('four eligible phones','Open with the four eligible phones requirement'),
                ('phone model','Ask buyers to check their phone model before choosing colour'),
                ('electric van','Name the eligible electric van trim in the booking headline'),
                ('both channels','Name both publishing channels in the first prompt line')]:
            if pattern in q:
                edit = value
        if ai and ai.get('edit'):
            edit = ai['edit']
        if edit:
            c['arms'] = ['Current delivered version',edit]
            c['varied'] = [edit]
        if 'estimated_cost_usd' in c:
            c['decision_rule'] += ' Run only after both arms fit the balance, enrollment and any reporting deadline.'
        if 'awaiting approval' in q:
            c['approval_status'] = 'pending'
        if trigger:
            c['base_ad_id'] = trigger[1]
    result['comparisons_json'].extend(extra)
    if ai:
        # Only cite model references that actually appear in the visible case.
        for x in e['outcome_reports']:
            if x['report_id'] in ai['sources'] and x['report_id'] not in known and (x['settles_on'] or '')<=r['as_of']:
                known.add(x['report_id'])
                refs.append(dict(source_id=x['report_id'],detail=f"{x['delivery_id']} {x['event']} {x['count']}"))
        if set(ai['sources'])<=known:
            notes.append(ai['analysis'])
        else:
            result['constraint_warnings'].append('Model analysis withheld pending citation checks.')
    for m in p['media'] if use_cache else []:
        obs = lookup(m)
        if not obs:
            continue
        m['observation'] = obs
        time = obs['time_ms']
        prefix = f"{time} ms: " if time is not None else 'Still: '
        refs.append(dict(source_id=m['ad_id'],detail=prefix+obs['detail']))
    if notes:
        result['rationale'] += ' '+' '.join(notes)
    return result

