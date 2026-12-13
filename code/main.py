"""Run one case through solve(), checkpoint the trace, and serialize verified records."""
import argparse
from quality import clearance, fixed_plan, describe_plan, risk_checks
import time
from pilot import PILOT, CACHE, lookup
from refine import refine
import csv
import hashlib
import os
import json
import re
from collections import Counter
from pathlib import Path
from agent import MarketingAgent
from database import ROOT, DATASET
from constraints import supported, current_limits
from optimizer import optimize_budget
from evaluation.main import evaluate
from llm import infer
from media_analysis import analyze
from recommend import recommend, feasibility

WORK = ROOT / '.run'
REPORTS = Path(__file__).parent / 'evaluation'
FIRST = REPORTS/'first_pilot'
FIELDS = next(csv.reader((DATASET/'output.csv').read_text(encoding='utf-8-sig').splitlines()))


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',',':'))


def save(path, text):
    temp = path.with_suffix(path.suffix+'.tmp')
    temp.write_text(text, encoding='utf8', newline='\n')
    temp.replace(path)


def merge(base, result, p):
    e = p['evidence']
    allowed = {x['source_id'] for x in base['evidence_refs_json']}
    allowed.update(x['report_id'] for k in ('outcome_reports','secondary_reports') for x in e[k])
    for ref in result['evidence_refs_json']:
        if ref['source_id'] not in allowed:
            raise ValueError('Unrecognized model source')
    base['evidence_refs_json'].extend(result['evidence_refs_json'])
    for c in result['creative_recommendations_json']:
        if isinstance(c['reference'],list):
            c['reference'] = ', '.join(c['reference'])
    base['creative_recommendations_json'] = result['creative_recommendations_json']
    for c in result['comparisons_json']:
        for k in ('arms','varied','held_fixed'):
            arr = c[k] if isinstance(c[k],list) else [c[k]]
            c[k] = [x if isinstance(x,str) else ' '.join(map(str,x.values())) for x in arr]
        if c['status']=='proposed':
            c['comparison_id'] = None
            c.update(feasibility(p['request'], e, p['optimization']['unallocated_budget_usd']))
        base['comparisons_json'] = [x for x in base['comparisons_json'] if x['comparison_id']!=c['comparison_id']]
        base['comparisons_json'].append(c)
    base['rationale'] = result['rationale']
    base['constraint_warnings'] = result.get('constraint_warnings',[])
    return base


def solve(agent, r, backend='offline'):
    if not supported(r):
        row = {k:[] for k in FIELDS}
        row.update(case_id=r['case_id'],unallocated_budget_usd=float(r['budget_usd']),
            rationale='Abstention. This campaign is outside the agent scope. No analysis, optimization or funding recommendation was made.')
        return dict(request={'case_id':r['case_id']},backend='abstain',row=row,media=[],
            evaluation=dict(verdict='ABSTAIN',reasons=['Scope exclusion. No performance assessment.'],sources=0,placements=0))
    p = agent.prepare_case(r)
    e = p['evidence']
    media, images = analyze(e, WORK/'media')
    p['media'] = media
    gate = re.search('placement approval requires|signed handoff|trafficking handoff|placement sign-off|artwork clearance',
        r['question']+' '+' '.join(x['reason'] for x in current_limits(e).values()),re.I)
    raw = None
    pilot_trace = None
    ai = None
    if backend=='second':
        pilot_trace = json.loads((PILOT/(r['case_id']+'.json')).read_text(encoding='utf8'))
        if pilot_trace['request']!=r:
            raise ValueError('Pilot input mismatch')
        ai = pilot_trace['response']
    e['requires_clearance'] = bool(gate)
    if backend=='codex':
        prompt = agent.build_prompt(p)+(
            '\nUse the attached numbered media previews. Times are sampled milliseconds, not continuous viewing. '
            'Use arrays of strings for arms, held_fixed and varied. Use analyzed or proposed for status. '
            'Use exact record IDs. If clearance is required return cleared_placements as objects with '
            'ad_id, scope_id and reference to an actual visible cue. Never infer clearance from performance.')
        raw = infer(prompt, images, WORK/'calls.jsonl',r['case_id'])
    elif backend=='pilot':
        call = json.loads((FIRST/'pilot.jsonl').read_text().splitlines()[-1])
        if call['case_id']!=r['case_id']:
            raise ValueError('Wrong pilot request')
        raw = json.loads((FIRST/'pilot.json').read_text(encoding='utf8'))
    e['risk_checks'] = risk_checks(e)
    if gate:
        cleared = set()
        if backend in ('observed','second'):
            e['clearances'] = list(clearance(e,media))
            cleared.update((x['ad_id'],x['scope_id']) for x in e['clearances'])
        e['blocked'] = [(d['ad_id'],d['scope_id']) for d in e['deliveries']
                        if (d['ad_id'],d['scope_id']) not in cleared]
    if gate or e['risk_checks'] or e.get('blocked'):
        p['optimization'] = optimize_budget(r,e)
    fixed_plan(r,e,p['optimization'])
    result = recommend(p)
    if raw:
        result = merge(result,raw,p)
    result = refine(p,result,ai,backend in ('pilot','second','observed'))
    if ai and not (set(ai['sources'])<={x['source_id'] for x in result['evidence_refs_json']}):
        raise ValueError('Unverified pilot source')
    for x in e.get('clearances',[]):
        ref = re.sub(r'Attachment [0-9]+[ ,]*','',x['reference'])
        result['creative_recommendations_json'].append(dict(ad_variant_id=x['ad_id'],element='placement clearance',
            proposed_change='Preserve the required presentation under '+x['source_id'],reference=ref))
    describe_plan(p,result)
    o = p['optimization']
    row = {k:o[k] if k in o else result[k] for k in FIELDS}
    verdict = evaluate(row,e,bool(raw or ai))
    trace = dict(request=r, backend=backend, media=media, rejected=o['rejected_candidates'],
        retrieved={k:len(v) for k,v in e.items() if isinstance(v,list)},
        warnings=result['constraint_warnings'],row=row,evaluation=verdict)
    if pilot_trace:
        trace['call'] = pilot_trace['call']
        trace['elapsed_s'] = pilot_trace['elapsed_s']
    return trace


def write_csv(rows, expected, path):
    ids = [r['case_id'] for r in rows]
    if len(set(ids))!=len(ids) or set(ids)!=set(expected):
        raise ValueError('Invalid case coverage')
    temp = path.with_suffix('.csv.tmp')
    with temp.open('w',encoding='utf8',newline='') as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS,lineterminator='\n')
        writer.writeheader()
        for row in rows:
            writer.writerow({k:compact(v) if k.endswith('_json') else v for k,v in row.items()})
    with temp.open(encoding='utf8',newline='') as f:
        reader = csv.DictReader(f)
        if reader.fieldnames!=FIELDS:
            raise ValueError('Invalid header')
        actual = []
        for x in reader:
            actual.append(x['case_id'])
            for k in FIELDS:
                if k.endswith('_json'):
                    items = json.loads(x[k])
                    if not isinstance(items,list) or not all(isinstance(y,dict) for y in items):
                        raise ValueError(k)
        if actual!=ids:
            raise ValueError('CSV did not round trip')
    temp.replace(path)


def reports(traces, missing, live):
    lines = ['# Evaluation', '',f'{len(traces)} records. {len(missing)} missing. Abstentions are unevaluated. '
        'PASS covers numerical and structural checks only. REVIEW requires interpretation.', '']
    calls = []
    for t in traces:
        v = t['evaluation']
        key = t['row']['case_id']
        lines.append(f"- {key} {v['verdict']} ({v['sources']} citations, {v['placements']} funded). "
                     + ', '.join(v['reasons']))
        if t.get('call'):
            calls.append(t['call'])
    save(REPORTS/'evaluation.md','\n'.join(lines)+'\n')
    usage = ['# Usage report', '## Final execution',
        f'{len(traces)} records, {len(missing)} missing, {sum(t["backend"]=="abstain" for t in traces)} abstentions.']
    if not live:
        usage.append('No live model calls. Input 0, output 0, total 0 tokens, average 0 per request. '
                     'Incremental inference cost USD 0 total and USD 0 per request. No credits purchased.')
    else:
        usage.append(f'{len(live)} new Codex calls. See the run ledger for any failures.')
    notes = [m['observation'] for t in traces for m in t['media'] if 'observation' in m]
    usage.extend(['## Reused inputs',f'{len(notes)} observation references from '
        f'{len(set((x["sha256"],x["time_ms"]) for x in notes))} distinct asset and timestamp pairs. '
        f'{sum(t["backend"] in ("pilot","second") for t in traces)} full pilot responses replayed. '
        'Local observation lookup consumes no new model tokens.'])
    previous = [json.loads(x.read_text(encoding='utf8')) for x in sorted(PILOT.glob('*.jsonl'))]
    initial = [json.loads((FIRST/'pilot.jsonl').read_text().splitlines()[-1])]
    usage.append('## Development inference, separate from final execution')
    for title,batch in [('First pilot',initial),('Second pilot',previous),('Pilots combined',initial+previous),
                        ('New live calls',live)]:
        if not batch:
            continue
        if not all(c['usage'] for c in batch):
            usage.append(title+' usage incomplete.')
            continue
        inp,out,cached = [sum(c['usage'].get(k,0) for c in batch) for k in ('input_tokens','output_tokens','cached_input_tokens')]
        usage.append(f'{title} - OpenAI Codex CLI default, {len(batch)} calls, {inp} input '
            f'(including {cached} cached), {out} output, {inp+out} total. '
            f'{(inp+out)/len(batch):.2f} tokens per call, {(inp+out)/max(len(traces),1):.2f} per output record if amortized.')
        rates = [os.getenv('COST_'+k+'_PER_MILLION') for k in ('INPUT','CACHED','OUTPUT')]
        if all(rates):
            from llm import estimate
            cost = sum(estimate(c['usage'],list(map(float,rates))) for c in batch)
            usage.append(f'Rate-based equivalent USD {cost:.6f} or {cost/len(batch):.6f} per call.')
    usage.append('Pilot calls used the existing ChatGPT subscription. Exact model snapshot and billed dollar costs '
                 'were unavailable. No subscription cost estimate is inferred. Coding-assistant development chat is excluded.')
    save(REPORTS/'usage_report.md','\n\n'.join(usage)+'\n')


def run():
    start = time.monotonic()
    parser = argparse.ArgumentParser()
    parser.add_argument('--fresh',action='store_true',help='Recompute plans instead of loading checkpoints')
    parser.add_argument('--observations-only',action='store_true')
    parser.add_argument('--reuse-pilot',action='store_true')
    parser.add_argument('--codex-case',action='append',default=[])
    parser.add_argument('--limit',type=int)
    args = parser.parse_args()
    agent = MarketingAgent()
    data = agent.db.get_requests()
    requests = data[:args.limit]
    pilot = None
    if args.reuse_pilot:
        pilot = json.loads((FIRST/'pilot.jsonl').read_text().splitlines()[-1])['case_id']
    folder = REPORTS/'traces'
    folder.mkdir(parents=True,exist_ok=True)
    version = hashlib.sha256()
    for path in sorted(REPORTS.parent.rglob('*.py')):
        version.update(path.read_bytes())
    for path in sorted(list(PILOT.glob('*.json'))+list(CACHE.glob('*.json'))):
        version.update(path.read_bytes())
    for path in sorted(FIRST.glob('pilot.*')):
        version.update(path.read_bytes())
    for path in sorted(DATASET.rglob('*')):
        if path.is_file():
            version.update(str((path.name,path.stat().st_size,path.stat().st_mtime_ns)).encode())
    live = []
    traces = []
    for r in requests:
        key = r['case_id']
        backend = 'codex' if key in args.codex_case else 'pilot' if key==pilot else 'offline'
        if not supported(r):
            backend = 'abstain'
        elif args.reuse_pilot and (PILOT/(key+'.json')).exists():
            backend = 'second'
        elif (args.reuse_pilot or args.observations_only) and backend=='offline':
            backend = 'observed'
        path = folder/(key+'.json')
        t = json.loads(path.read_text(encoding='utf8')) if path.exists() and not args.fresh else {}
        if t.get('version')!=version.hexdigest() or t.get('backend')!=backend:
            t = solve(agent,r,backend)
            if backend in ('pilot','codex'):
                ledger = FIRST/'pilot.jsonl' if backend=='pilot' else WORK/'calls.jsonl'
                t['call'] = json.loads(ledger.read_text().splitlines()[-1])
                if backend=='codex':
                    live.append(t['call'])
            t['version'] = version.hexdigest()
            save(path,compact(t)+'\n')
        traces.append(t)
        if len(traces)%50==0:
            print(len(traces),flush=True)
    missing = {r['case_id'] for r in data}-{r['case_id'] for r in requests}
    path = ROOT/('output.partial.csv' if missing else 'output.csv')
    write_csv([t['row'] for t in traces],[r['case_id'] for r in requests],path)
    reports(traces,missing,live)
    print('Elapsed seconds',round(time.monotonic()-start,3))
    print(path.name,len(traces),Counter(t['evaluation']['verdict'] for t in traces))


if __name__=='__main__':
    run()

