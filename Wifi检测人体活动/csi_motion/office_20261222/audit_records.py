"""Read a tar stream of CSI recordings without extracting raw identifiers or I/Q."""
import collections, csv, datetime, json, math, statistics, sys, tarfile
from pathlib import Path

def stamp(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone(datetime.timedelta(hours=8))).strftime('%H:%M:%S')

def audit(f, name, wr):
    links = collections.defaultdict(list)
    bad = 0
    first = None
    sessions = set()
    prev = n = 0
    for line in f:
        try:
            r = json.loads(line)
        except ValueError:
            bad += 1
            continue
        t = r['ts']
        if first is None:
            first = t
        prev = t
        n += 1
        sessions.add(r['capture_session'])
        a = r.get('amp') or []
        mac = r.get('tx_mac')
        peer = {'0e:65:20:66:07:de':'ktouch','14:90:7a:72:34:07':'soundbox','d8:fc:92:b8:b1:41':'bulb'}.get(mac,'other')
        key = (peer, r['frame_mode'], r['bw'], r['rx_path'], len(a))
        norm = math.hypot(*a)
        vector = tuple(x/norm for x in a) if len(a)==64 and math.isfinite(norm) and norm>0 and isinstance(r.get('rssi'),(int,float)) and -75<=r['rssi']<0 else None
        links[key].append((t, r['rssi'],vector))
    if not n:
        print(name,'no readable rows')
        return
    print(name,stamp(first),stamp(prev),round(prev-first,1),n,'malformed',bad,'sessions',len(sessions),collections.Counter({p:sum(len(rows) for k,rows in links.items() if k[0]==p) for p,*_ in links}))
    for key,rows in sorted(links.items(),key=lambda x:-len(x[1])):
        good=[x for x in rows if x[2]]
        gaps=[b[0]-a[0] for a,b in zip(good,good[1:])]
        d=[math.dist(a[2],b[2]) for a,b in zip(good,good[1:]) if 0<b[0]-a[0]<=.6]
        signal = [x[1] for x in rows if isinstance(x[1], (int,float))]
        detail=[*key,len(rows),len(good),round(statistics.median(signal),1) if signal else '',len(set(int(x[0]-first) for x in good)),round(max(gaps,default=0),2),round(statistics.median(d),4) if d else '']
        wr.writerow([name,stamp(first),stamp(prev),round(prev-first,2),bad,*detail])
        if len(rows)>100: print(*detail)

with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as archive, open(sys.argv[1],'w') as output:
    w=csv.writer(output)
    w.writerow('file start end span_s malformed peer mode bw rx n_sub rows basic_pass median_rssi nonempty_bins_s max_gap_s median_change'.split())
    for item in archive:
        if item.isfile():
            audit(archive.extractfile(item),Path(item.name).stem,w)
