import urllib.request,json,time,subprocess,re
url='http://127.0.0.1:18098/'
html=urllib.request.urlopen(url).read().decode()
assert '测原始回答' in html
for script in re.findall(r'<script[^>]*>(.*?)</script>',html,re.S):
    subprocess.run(['node','--check'],input=script,text=True,check=True)
for mode in ['full','short']*3:
    t=time.monotonic()
    with urllib.request.urlopen(url+'local-timing/'+mode,b'',timeout=30) as r:
        frames=[(round(time.monotonic()-t,3),json.loads(line)) for line in r]
    print(mode,len(frames),frames[0],frames[-1],flush=True)
    assert len(frames)>1 and frames[-1][1]['done'] and 'MT200' in frames[-1][1]['text']
