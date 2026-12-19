from pathlib import Path
import json,os
base=Path('/data/local/tmp/qnn')
for mode,ids in [("dsp1",[1])]:
    d=Path.home()/'aicpe'/mode/'deepseek-7b'
    d.mkdir(parents=True,exist_ok=True)
    for sub in ('lib','dsp'):
        path=d.parent/sub
        if not path.exists(): path.symlink_to(base/sub)
    cfg=json.loads((base/'deepseek-7b/cfg_spill0.json').read_bytes())
    backend=cfg['dialog']['engine']['backend']
    ext=json.loads(Path(backend['extensions']).read_bytes())
    ext['devices']=[dict(ext['devices'][0],device_id=i) for i in ids]
    target=d/'ext.json'
    target.write_text(json.dumps(ext))
    backend['extensions']=str(target)
    (d/'cfg_spill0.json').write_text(json.dumps(cfg))
