"""Paired evaluation of saved predictions. Never writes predictions."""
from collections import Counter
import csv
import json
from time import monotonic
from main import WORK,REPORTS,ROOT,solve,FIELDS
from agent import MarketingAgent
from evaluation.main import evaluate
from constraints import supported
from pilot import PILOT


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def run():
    agent = MarketingAgent()
    old = WORK/'baseline2'
    matrix = Counter()
    groups = Counter()
    current = Counter()
    before = Counter()
    pilot_rows = []
    calls = []
    matches = changes = assets = occurrences = 0
    inputs = agent.db.get_requests()
    with (ROOT/'output.csv').open(encoding='utf8',newline='') as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames==FIELDS
        records = list(reader)
    assert len(records)==len(inputs)==len(set(x['case_id'] for x in records))
    assert b'\r' not in (ROOT/'output.csv').read_bytes()
    for r,record in zip(inputs,records):
        key = r['case_id']
        assert record['case_id']==key
        t = read(REPORTS/'traces'/(key+'.json'))
        row = t['row']
        for k,v in record.items():
            assert row[k]==(json.loads(v) if k.endswith('_json') else float(v) if k=='unallocated_budget_usd' else v)
        if not supported(r):
            assert t['evaluation']['verdict']=='ABSTAIN' and not row['allocations_json']
            assert row['unallocated_budget_usd']==float(r['budget_usd'])
            continue
        baseline = read(old/(key+'.json'))
        assert r==baseline['request']
        reasons = baseline['evaluation']['reasons']
        if baseline['evaluation']['verdict']=='REVIEW':
            group = ('Clearance' if 'Unverified creative clearance' in reasons else
                     'Comparison' if 'Check assignment and causal interpretation' in reasons else
                     'First pilot' if baseline['backend']=='pilot' else 'Broad wording')
            groups[group]+=1
        e = agent.retrieve_evidence(r)
        v = evaluate(baseline['row'],e,baseline['backend']=='pilot')['verdict']
        new = evaluate(row,e,t['backend'] in ('pilot','second'))['verdict']
        assert new==t['evaluation']['verdict'],key
        before[v]+=1
        current[new]+=1
        matrix[v,new]+=1
        changes+=baseline['row']['allocations_json']!=row['allocations_json']
        for m in t['media']:
            if m.get('observation'):
                occurrences+=1
                if m['observation']['origin']!=key:
                    matches+=1
        if (PILOT/(key+'.json')).exists():
            start = monotonic()
            control = solve(agent,r,'control')
            duration = monotonic()-start
            control_dir = WORK/'controls'
            control_dir.mkdir(exist_ok=True)
            (control_dir/(key+'.json')).write_text(json.dumps(control),encoding='utf8')
            trace = read(PILOT/(key+'.json'))
            calls.append(trace)
            u = trace['call']['usage']
            changed = row['allocations_json']!=control['row']['allocations_json']
            pilot_rows.append(f"| {key} | {control['evaluation']['verdict']} | {new} | {changed} | "
                              f"{duration:.3f} | {trace['elapsed_s']} | {u['input_tokens']} | {u['output_tokens']} |")
    counts = [sum(x['call']['usage'][k] for x in calls) for k in ('input_tokens','cached_input_tokens','output_tokens')]
    report = ['# Paired evaluation','',f'Original reviews, counted once with clearance first: {dict(groups)}.',
              f'Original predictions with revised checks: {dict(before)}.',
              f'Regenerated supported predictions with the same checks: {dict(current)}.',
              f'{changes} supported cases changed allocations. Sixteen abstentions are outside these comparisons.',
              f'{occurrences} asset references used cached observations, {matches} from another request.',
              '', '## Verdict transitions','']
    report.extend(f'- {a} to {b} — {n}' for (a,b),n in sorted(matrix.items()))
    report.extend(['','## Limited pilot','',
        f'{len(calls)} calls took {sum(x["elapsed_s"] for x in calls):.3f} seconds including preparation. '
        f'{counts[0]} input tokens including {counts[1]} cached, {counts[2]} output. '
        f'{counts[0]+counts[2]} total. No credits purchased.',
        'Control runs use the same revised solver with no model or observation reuse. '
        'Pilot times and tokens are developmental. The final column of verdicts uses cached asset observations only. '
        'A changed allocation is not proof of improvement. No external scoring was requested.',
        '', '| Case | Offline | Final | Spend changed | Offline s | Pilot s | Input | Output |',
        '|---|---|---|---|---:|---:|---:|---:|', *pilot_rows])
    (REPORTS/'comparison.md').write_text('\n'.join(report)+'\n',encoding='utf8')
    print('\n'.join(report).encode('ascii','replace').decode())


if __name__=='__main__':
    run()
