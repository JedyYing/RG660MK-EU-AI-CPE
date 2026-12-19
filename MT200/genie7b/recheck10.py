import aicpe_demo as demo
import json,time,os,shutil,fcntl
from pathlib import Path
p=Path(demo.STATE_FILE)
with open(p.parent/'run.lock','a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    original=p.read_bytes()
    x=json.loads(original)
    assert x['done'] and x['phase']=='done' and demo.llm_gateway.get_mode()=='mt200-local'
    it=next(i for i in x['items'] if i['idx']==10)
    assert it['status']=='pass'
    it.update(t0=0,metrics=[],detail='')
    demo.check_local_compute(it)
    print(it)
    assert it['status']=='pass' and 'QnnHtp' in it['detail']
    it['detail']='单项复测 '+time.strftime('%m-%d %H:%M')+' · '+it['detail']
    assert p.read_bytes()==original
    backup=p.with_name('state_last.json.before_genie_'+str(time.time_ns()))
    shutil.copy2(p,backup)
    tmp=p.with_suffix('.genie.tmp')
    tmp.write_text(json.dumps(x,ensure_ascii=False))
    os.replace(tmp,p)
