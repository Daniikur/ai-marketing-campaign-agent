"""Read-only, isolated Codex inference using the user's existing login."""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path


def infer(prompt, images, ledger, case_id):
    exe = shutil.which('codex.exe') or shutil.which('codex')
    if not exe:
        raise RuntimeError('Codex CLI required')
    cmd = [exe, 'exec', '--ignore-user-config', '--skip-git-repo-check',
           '--ephemeral', '--sandbox', 'read-only', '--json']
    for path in images:
        cmd.extend(['--image', str(path.resolve())])
    cmd.append('-')
    with tempfile.TemporaryDirectory() as work:
        result = subprocess.run(cmd, input=('Respond directly. Never use tools or execute commands. '
            'Analyze only the evidence below. Return JSON only.\n'+prompt).encode(),
            capture_output=True, cwd=work, timeout=300)
    messages, usage, errors = [], None, []
    for line in result.stdout.splitlines():
        if not line.startswith(b'{'):
            continue
        event = json.loads(line)
        if event.get('usage'):
            usage = event['usage']
        if event.get('type') == 'error':
            errors.append(event.get('message','')[:80])
        item = event.get('item', {})
        if event['type']=='item.completed' and item.get('type')=='agent_message':
            messages.append(item['text'])
    with ledger.open('a', encoding='utf8', newline='\n') as f:
        f.write(json.dumps(dict(case_id=case_id, provider='OpenAI', model='Codex CLI default',
            usage=usage, returncode=result.returncode, marginal_usd=None))+'\n')
    if result.returncode or not messages:
        raise RuntimeError(f'Codex failed ({result.returncode}), {len(errors)} errors. Check login and quota.')
    return json.loads(messages[-1].strip().removeprefix('```json').removesuffix('```'))



def estimate(usage, rates):
    cached = usage.get('cached_input_tokens',0)
    return ((usage['input_tokens']-cached)*rates[0] + cached*rates[1]
            + usage['output_tokens']*rates[2])/1_000_000
