import hashlib
import json
import zipfile
from pathlib import Path

sessions=['seated_a','seated_b']
audits=[json.loads(Path(x+'.audit.json').read_text()) for x in sessions]
rows=[]
for name,a in zip(sessions,audits):
    states=a['states']
    rows.append(f"|{name}|{a['start'][11:19]}|{a['records']}|{len(a['missing_seconds'])}|{a['max_read_gap_ms']}|{states.get('quiet',0)}|{states.get('motion',0)}|{states.get('unknown',0)}|")
body="""# RG660MK 工位静坐 CSI 日志 · 2026-12-16

场景标签来自测试者的静坐说明。两段各 75 秒，中间有停采间隔，按北京时间标记。未独立记录姿势、附近人员或环境扰动。适合复核静坐期间的信道波动和活动报警，无法单独验证工位占用或判断呼吸。

|段|开始时间|记录条数|无记录秒数|最大读取间隔 ms|静止秒|活动秒|未知秒|
|---|---|---:|---:|---:|---:|---:|---:|
"""+"\n".join(rows)+"""

原厂驱动，ra0，2.4 GHz，信道 6，20 MHz。手机 HONOR-90。ping 载荷 1200 字节，目标间隔 20 ms。每 200 ms 重发启动命令。多链记录数不代表独立空口包数，秒级有覆盖也可能存在采集空隙。按会话独立校准前 15 秒，活动秒数按后 60 秒的状态累计。活动报警未做动作归因。

- seated_*.jsonl.gz 保存整数 I/Q、幅度、RSSI、收发链、原始序号、读取时刻及记录编号。手机地址替换为 peer。fw_ts_us 是固件原始字段，零值不可用。t_rel 为本段相对秒数，rx_ts_ns 为主机读取单调时钟。
- seated_*.scores.jsonl 为逐秒判定，second 从 0 起。seated_*.audit.json 为链路与校验摘要。ping.txt 为去除手机地址的流量统计。
- 解压后进入 seated_20261216 目录，用 python3 audit.py seated_a seated_b 重算。record.py 依赖板上 csilib，分析不依赖设备。
"""
Path('README.md').write_text(body)
files=[Path(s+ext) for s in sessions for ext in ['.jsonl.gz','.scores.jsonl','.audit.json']]
files += [Path(x) for x in ['README.md','audit.py','record.py','ping.txt','../detect.py']]
def key(p):
    return p.name if p.parent==Path('..') else 'seated_20261216/'+p.name
with zipfile.ZipFile('../RG660MK_CSI_seated_20261216.zip','w',zipfile.ZIP_DEFLATED) as z:
    for p in files:
        z.write(p,key(p),zipfile.ZIP_STORED if p.suffix=='.gz' else zipfile.ZIP_DEFLATED)
    z.writestr('SHA256SUMS',''.join(hashlib.sha256(p.read_bytes()).hexdigest()+'  '+key(p)+'\n' for p in files))
with zipfile.ZipFile('../RG660MK_CSI_seated_20261216.zip') as z:
    assert z.testzip() is None
print(*rows,sep='\n')
