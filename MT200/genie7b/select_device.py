from pathlib import Path
import urllib.request as req,time,json,sys
def wait(device):
    for _ in range(65):
        try:
            h=json.load(req.urlopen('http://127.0.0.1:18091/health',timeout=2))
            if h.get('active_cdsp')==device and not h['busy']:
                print('CDSP',device,'ready',h['init_seconds'],flush=True)
                return
        except OSError:
            pass
        time.sleep(1)
    raise TimeoutError(device)
if __name__=='__main__':
    target=int(sys.argv[1])
    assert target in [0,1]
    path=Path.home()/'Agent工作区/MT200_AICPE离线集成/mt200-device'
    path.write_text(str(target))
    wait(target)
