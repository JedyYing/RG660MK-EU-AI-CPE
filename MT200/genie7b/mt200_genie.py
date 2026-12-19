"""MT200. One bounded request via stdin. Use the vendor CLI and its own profiler."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path('/data/local/tmp/qnn')
cfg = json.loads((root / 'deepseek-7b/cfg_spill0.json').read_text())
if cfg['dialog']['engine']['backend']['type'] != 'QnnHtp':
    raise RuntimeError('Expected QnnHtp')
if '--check' in sys.argv:
    if not (root/'bin/genie-t2t-run').is_file():
        raise RuntimeError('Missing Genie')
    print('READY')
    sys.exit()

req = json.load(sys.stdin)
turns = []
for msg in req['messages']:
    role = msg['role']
    content = msg['content'].strip()
    if role == 'system':
        turns.append(content)
    else:
        turns.append(('Assistant: ' if role == 'assistant' else 'User: ') + content)
prompt = '｜begin▁of▁sentence｜' + '\n\n'.join(turns) + '\n\nAssistant: '
cfg['dialog']['max-num-tokens'] = req['max_tokens']
env = dict(os.environ, LD_LIBRARY_PATH=str(root/'lib'), ADSP_LIBRARY_PATH=str(root/'dsp/lib'))
with tempfile.TemporaryDirectory() as td:
    path = Path(td)
    (path/'cfg').write_text(json.dumps(cfg))
    (path/'prompt').write_text(prompt)
    run = subprocess.run([str(root/'bin/genie-t2t-run'), '-c', str(path/'cfg'),
                          '--prompt_file', str(path/'prompt'), '--profile', str(path/'profile')],
                         cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         timeout=80, check=True)
    events = json.loads((path/'profile').read_text())['components'][0]['events']
ev = next(e for e in reversed(events) if e['type']=='GenieDialog_query')
def value(key):
    return ev[key]['value']
answer = run.stdout.decode(errors='replace').rsplit('[BEGIN]:',1)[1].split('[END]')[0]
answer = answer.split('\nUser:')[0].split('\n/prj/')[0].strip()
if not answer:
    raise RuntimeError('empty answer')
n = value('num-generated-tokens')
result = dict(model='deepseek-7b-npu', choices=[dict(index=0,
    message=dict(role='assistant',content=answer), finish_reason='length' if n>=req['max_tokens'] else 'stop')],
    usage=dict(prompt_tokens=value('num-prompt-tokens'),completion_tokens=n),
    timings=dict(prompt_n=value('num-prompt-tokens'), predicted_n=n,
        prompt_per_second=value('prompt-processing-rate'), predicted_per_second=value('token-generation-rate'),
        prompt_ms=value('time-to-first-token')/1000,predicted_ms=value('token-generation-time')/1000))
print(json.dumps(result,ensure_ascii=False))
