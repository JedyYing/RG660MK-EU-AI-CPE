"""Compare amplitude scale and shape on each CSI link. Standard library only."""
import argparse
import csv
import gzip
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path

KEY = ('capture_session', 'tx_mac', 'tx_path', 'rx_path', 'bw', 'frame_mode',
       'requested_type', 'prim_ch_idx', 'n_sub')
META = ('accepted', 'rssi', 'snr', 'rx_mcs', 'stream', 'pkt_sn', 'fw_ts_us',
        'read_batch', 'capture_seq', 'rearm_count')
CHANGES = ('rx_mcs', 'stream', 'rearm_count', 'rssi')
FIELDS = ('index', 'seconds', *KEY, *META, 'mean_amp', 'gap_ms', 'raw_rms',
          'norm_rms', 'scale_db', 'spike', 'changes')


def vectors(f):
    a = f['amp']
    if not a or not all(math.isfinite(x) and x >= 0 for x in a):
        raise ValueError('invalid amplitudes')
    m = statistics.fmean(a)
    phase = None
    if f.get('i') is not None and f.get('q') is not None:
        if len(f['i']) != len(a) or len(f['q']) != len(a):
            raise ValueError('I/Q length mismatch')
        phase = [math.atan2(q, i) if i or q else None for i, q in zip(f['i'], f['q'])]
    return m, [x / m for x in a] if m else None, phase


def rms(a, b, indices):
    return math.sqrt(statistics.fmean((a[k] - b[k]) ** 2 for k in indices))


def analyze(source, directory, threshold=.15, max_gap=.6, export=False):
    directory = Path(directory)
    directory.mkdir(mode=0o700)
    groups = defaultdict(list)
    header = end = None
    count = 0
    opener = gzip.open if str(source).endswith('.gz') else open
    with opener(source, 'rt') as data:
        for raw in data:
            f = json.loads(raw)
            if end is not None:
                raise ValueError('data after trace footer')
            kind = f.get('kind')
            if kind == 'start' and not count and not header:
                header = f
                continue
            if kind == 'end' and header:
                end = f
                continue
            if (header and kind != 'frame') or (not header and kind is not None):
                raise ValueError('invalid trace structure')
            count += 1
            if header:
                t = (f['rx_ts_ns'] - header['start_ns']) / 1e9
                if not 0 <= t < header['seconds']:
                    continue
            else:
                t = f['t_rel']
            f['n_sub'] = len(f['amp'])
            groups[tuple(f.get(k) for k in KEY)].append((count, t, f))
    if header and (not end or count != end['frames']):
        raise ValueError('incomplete trace')
    if not groups:
        raise ValueError('no CSI frames in window')
    report = dict(start=header, end=end, threshold=threshold, max_gap=max_gap,
                  frames_read=count, links=[])
    with (directory / 'frames.csv').open('x', newline='') as out:
        writer = csv.DictWriter(out, FIELDS)
        writer.writeheader()
        for key, rows in groups.items():
            info = summarize(key, rows, writer, threshold, max_gap, header)
            report['links'].append(info)
    if export:
        with (directory / 'vectors.jsonl').open('x') as out:
            for rows in groups.values():
                for index, _, f in rows:
                    _, norm, phase = vectors(f)
                    print(json.dumps(dict(index=index, norm_amp=norm, phase_rad=phase)), file=out)
    (directory / 'summary.json').write_text(json.dumps(report, indent=2, allow_nan=False))
    return report


def summarize(key, rows, writer, threshold, max_gap, header):
    active = [k for k in range(key[-1]) if any(f['amp'][k] for _, _, f in rows)]
    info = dict(zip(KEY, key))
    info.update(frames=len(rows), active_bins=len(active), zero_frames=0,
                accepted=sum(f.get('accepted') is True for _, _, f in rows) if header else None,
                gaps=0, max_gap_ms=0, spikes=0, fw_time_nonzero=0, iq_frames=0)
    if header:
        info['fps'] = len(rows) / header['seconds']
    diffs, raw = [], []
    prev = None
    changes = {k: dict(observed=0, changed=0, observed_spikes=0, changed_spikes=0)
               for k in CHANGES}
    for index, t, f in rows:
        mean, norm, phase = vectors(f)
        info['iq_frames'] += phase is not None
        info['fw_time_nonzero'] += bool(f.get('fw_ts_us'))
        info['zero_frames'] += mean == 0
        row = {k: f.get(k) for k in KEY + META}
        row.update(index=index, seconds=t, mean_amp=mean)
        if prev:
            pt, pf, pm, pn = prev
            gap = t - pt
            row['gap_ms'] = gap * 1000
            info['max_gap_ms'] = max(info['max_gap_ms'], gap * 1000)
            if gap < 0 or gap > max_gap:
                info['gaps'] += 1
            elif mean and pm:
                d = rms(norm, pn, active)
                r = rms(f['amp'], pf['amp'], active)
                diffs.append(d)
                raw.append(r)
                spike = d >= threshold
                info['spikes'] += spike
                flags = []
                for k, stats in changes.items():
                    if f.get(k) is None or pf.get(k) is None:
                        continue
                    different = f[k] != pf[k]
                    stats['observed'] += 1
                    stats['changed'] += different
                    stats['observed_spikes'] += spike
                    stats['changed_spikes'] += spike and different
                    if different:
                        flags.append(k)
                row.update(raw_rms=r, norm_rms=d, scale_db=20*math.log10(mean/pm),
                           spike=int(spike), changes='|'.join(flags))
        writer.writerow(row)
        prev = t, f, mean, norm
    info.update(pairs=len(diffs), changes=changes,
                median_norm_rms=statistics.median(diffs) if diffs else None,
                median_raw_rms=statistics.median(raw) if raw else None)
    return info


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source')
    parser.add_argument('directory')
    parser.add_argument('--threshold', type=float, default=.15)
    parser.add_argument('--max-gap', type=float, default=.6)
    parser.add_argument('--vectors', action='store_true')
    args = parser.parse_args()
    if not all(math.isfinite(v) and v > 0 for v in (args.threshold, args.max_gap)):
        parser.error('threshold and max-gap must be finite and positive')
    result = analyze(args.source, args.directory, args.threshold, args.max_gap, args.vectors)
    for link in result['links']:
        print(link['tx_mac'], 'TX', link['tx_path'], 'RX', link['rx_path'],
              link['frame_mode'], 'frames', link['frames'], 'I/Q', link['iq_frames'],
              'spikes/pairs', link['spikes'], '/', link['pairs'], 'gaps', link['gaps'])
    end = result['end']
    if end and (end['dropped'] or end['reason'] != 'complete'):
        raise SystemExit('partial capture: ' + str(end))
