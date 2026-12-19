"""Single inference from the RG660MK using the deployed dashboard's item 10."""
import json
import subprocess
import urllib.request

def get(port, path):
    with urllib.request.urlopen('http://127.0.0.1:%d/%s' % (port,path),timeout=6) as r:
        return json.load(r)

h=get(18091,'health')
if h['upstream_id']!='mt200-npu' or h['busy'] or get(18098,'mode')['mode']!='mt200-local':
    raise SystemExit('MT200 NPU 未就绪、繁忙或未选择端侧模式')
subprocess.run(['ssh','rg660mk','cd /data/ai_cpe/hermes/home/aicpe_demo && /data/hermes/venv/bin/python -'],input="""
import aicpe_demo as demo
it = dict(name='MT200 NPU 验收',idx=10,t0=0,metrics=[])
demo.check_local_compute(it)
print(it)
assert it['status']=='pass' and 'QnnHtp' in it['detail']
""", text=True,check=True,timeout=165)
h=get(18091,'health')
if not (h['inference_verified'] and h['npu']):
    raise SystemExit('未验证 NPU')
print(h)
