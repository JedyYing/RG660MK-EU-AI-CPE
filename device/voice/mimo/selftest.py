import tempfile, wave, json, base64, hashlib
from pathlib import Path
import mimo
seen=[]
def fake(text):
    seen.append(text)
    data=base64.b64encode(bytes(4800)).decode()
    row=b'data: '+json.dumps(dict(choices=[dict(delta=dict(audio=dict(data=data)))])).encode()
    return mimo.decode([b': ping',row,row,b'data: [DONE]'])
with tempfile.TemporaryDirectory() as temp:
    d=Path(temp)
    mimo.build(d,['ready','guest_on','count_06'],fake)
    mimo.build(d,list(mimo.LINES),fake)
    obj=mimo.read(d/'manifest.json')
    assert len(obj['events'])==len(seen)==45
    for item in obj['events'].values():
        p=d/item['file']
        assert hashlib.sha256(p.read_bytes()).hexdigest()==item['sha256']
        with wave.open(str(p)) as f:
            assert f.getparams()[:4]==(1,2,24000,4800)
    assert mimo.request('test')['audio']['voice']==obj['voice']
    try:list(mimo.decode([b'data: {"choices":[]}']))
    except RuntimeError:pass
    else:raise AssertionError('incomplete response accepted')
print('OK: offline only, mock PCM, 45 events and interrupted response')
