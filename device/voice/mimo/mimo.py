"""Python 3.9+ MiMo TTS reference for trusted workstation/server only."""
import argparse, base64, hashlib, http.client, json, os, sys, time, wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent
def read(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))
P = read(ROOT/'profile.json')
LINES = read(ROOT/'prompts.json')
assert (P['format'],P['sample_rate'],P['channels'],P['pcm_bits'])==('pcm16',24000,1,16)
def digest(b):
    return hashlib.sha256(b).hexdigest()
PROFILE = digest(json.dumps(P,sort_keys=True).encode())
def request(text):
    return dict(model=P['model'],messages=[dict(role="user",content=P['style']),
                dict(role="assistant",content=text)],audio=dict(format=P['format'],voice=P['voice']),stream=True)

def decode(lines):
    seen=finished=False
    for raw in lines:
        line=raw.strip()
        if not line.startswith(b'data:'):continue
        data=line[5:].strip()
        if data==b'[DONE]':
            finished=True
            break
        obj=json.loads(data)
        if 'error' in obj:raise RuntimeError("MiMo error in stream")
        for item in obj.get('choices',[]):
            reason=item.get('finish_reason')
            if reason and reason!='stop':raise RuntimeError("Unexpected end: "+str(reason))
            if reason=='stop':finished=True
            audio=(item.get('delta') or {}).get('audio') or {}
            if audio.get('data'):
                pcm=base64.b64decode(audio['data'],validate=True)
                if len(pcm)%2:raise ValueError('Invalid PCM16 frame')
                if pcm:
                    seen=True
                    yield pcm
    if not (seen and finished):raise RuntimeError('Missing audio or incomplete stream')

class Session:
    def __init__(self):
        self.key=os.environ.get('MIMO_API_KEY','').strip()
        if not self.key:raise RuntimeError('Set MIMO_API_KEY on trusted host')
        self.conn=None  # 每次 generate() 新建连接：服务端会关闭 keep-alive 复用连接，
                        # 第 2 次起会 BadStatusLine: 0（实测 2026-12-22）
    def generate(self,text):
        if not text.strip():raise ValueError('Empty text')
        self.conn=http.client.HTTPSConnection('api.xiaomimimo.com',timeout=20)
        t=time.monotonic()
        self.conn.request('POST','/v1/chat/completions',json.dumps(request(text),ensure_ascii=False).encode(),
            {'Content-Type':'application/json','Authorization':'Bearer '+self.key,'Accept':'text/event-stream'})
        with self.conn.getresponse() as r:
            if r.status!=200:raise RuntimeError(f'MiMo HTTP {r.status}, check key, account and quota')
            for i,b in enumerate(decode(r)):
                if i==0:print('first_pcm_ms',round((time.monotonic()-t)*1000),file=sys.stderr)
                yield b
        self.conn.close()
        self.conn=None

def build(folder,ids,generate):
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/'manifest.json'
    m=read(path) if path.exists() else dict(P,profile_sha256=PROFILE,events={})
    if m.get('profile_sha256')!=PROFILE:raise ValueError('Profile changed, build into a fresh folder')
    for k in ids:
        if k not in LINES or not k.replace('_','').isalnum():raise ValueError('Invalid event id')
        text=LINES[k]
        out=folder/(k+'.wav')
        previous=m['events'].get(k,{})
        if previous.get('text')==text and out.is_file() and digest(out.read_bytes())==previous.get('sha256'):
            continue
        tmp=out.with_suffix('.part')
        print('building',k,file=sys.stderr)
        try:
            with wave.open(str(tmp),'wb') as w:
                w.setparams((1,2,24000,0,'NONE','NONE'))
                for pcm in generate(text):w.writeframesraw(pcm)
                n=w.getnframes()
            if n<2400:raise RuntimeError('Audio too short, check service')
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)
        m['events'][k]=dict(file=out.name,text=text,seconds=round(n/24000,4),sha256=digest(out.read_bytes()))
        stage=path.with_suffix('.tmp')
        stage.write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf8')
        stage.replace(path)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['plan','pilot','all','stream'])
    p.add_argument('--out',type=Path,default=Path('cache'))
    a=p.parse_args()
    if a.mode=='plan':
        print(json.dumps(dict(example=request(LINES['ready']),events=len(LINES),profile=PROFILE),ensure_ascii=False,indent=2))
        return
    session=Session()
    try:
        if a.mode=='stream':
            if sys.stdout.isatty():raise RuntimeError('Pipe stdout to PCM player or redirect to file')
            text=sys.stdin.buffer.read().decode('utf-8-sig').strip()
            for b in session.generate(text):
                sys.stdout.buffer.write(b)
                sys.stdout.buffer.flush()
        else:
            build(a.out,['ready','guest_on','count_06'] if a.mode=='pilot' else list(LINES),session.generate)
    finally:
        if session.conn:session.conn.close()
if __name__=='__main__':
    main()
