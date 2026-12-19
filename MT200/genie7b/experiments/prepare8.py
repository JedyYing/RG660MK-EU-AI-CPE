"""Run on MT200 once the QCS9075 v0.64.0 model and QAIRT 2.45 are staged."""
import json
import sys
from pathlib import Path

root = Path('/data/tmp/aicpe8b')
model = root/'model'
meta = json.loads((model/'metadata.json').read_text())
assert (meta['model_id'],meta['precision'],meta['tool_versions']['qairt']) == (
    'qwen3_8b','w4a16','2.45.0.260326154327')
cfg = json.loads((model/'genie_config.json').read_text())
ext = json.loads((model/'htp_backend_ext_config.json').read_text())
cfg['dialog']['sampler']['greedy']=True
engine = cfg['dialog']['engine']
assert engine['backend']['type']=='QnnHtp'
assert len(engine['model']['binary']['ctx-bins'])==5
for name in engine['model']['binary']['ctx-bins']:
    assert (model/name).is_file(), name
context=int(sys.argv[1]) if len(sys.argv)>1 else 4096
assert context in meta['genie']['context_lengths']
cfg['dialog']['context']['size']=context
for device in [0,1]:
    ext['devices'][0]['device_id']=device
    name=f'test-ext{device}.json'
    (model/name).write_text(json.dumps(ext))
    engine['backend']['extensions']=name
    (model/f'test-genie{device}.json').write_text(json.dumps(cfg))
    print('device',device,'context',context)
