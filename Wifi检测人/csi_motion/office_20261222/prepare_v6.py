"""Read four csi_record JSONL files from a tar stream. Retain only the selected link."""
import argparse
import gzip
import json
import sys
import tarfile
from pathlib import Path

NAMES = ('empty','empty_stim','person_moving','person_walking')
FILES = {f'rec_{name}_20261222.jsonl':name for name in NAMES}


def convert(source, target, peer):
    session = None
    count = 0
    with gzip.open(target, 'xt', compresslevel=3) as dest:
        for line in source:
            f = json.loads(line)
            if session is None:
                session = f['capture_session']
                start = f['rx_ts_ns'] - round(f['t_rel']*1e9)
                print(json.dumps(dict(start_ts=f['ts']-f['t_rel'], version=1)),file=dest)
            if session != f['capture_session']:
                raise ValueError('Split the input by capture session first')
            if (f['tx_mac'],f['iface'],f['frame_mode'],f['bw']) != (peer,'ra0','HE-SU',20):
                continue
            if f['rx_path'] not in (1,2,3) or len(f.get('amp') or [])!=64:
                continue
            row = [f['rx_ts_ns']-start,f['rx_path'],f['rssi'],f['amp']]
            print(json.dumps(row,separators=(',',':'),allow_nan=False),file=dest)
            count += 1
    if not count:
        raise ValueError('No matching link')
    return count


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--peer',required=True)
    parser.add_argument('--output',type=Path,default=Path('v6_inputs'))
    args = parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    seen = set()
    with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as archive:
        for item in archive:
            name = FILES.get(Path(item.name).name)
            if item.isfile() and name:
                target = args.output/(name+'.jsonl.gz')
                print(name,convert(archive.extractfile(item),target,args.peer.lower()))
                seen.add(name)
    if seen != set(NAMES):
        raise ValueError('Missing recordings')
