import hashlib,json,zipfile
from pathlib import Path
s=json.loads(Path("comparison.json").read_text())
rows=[]
for name,summary in s["motion"].items():
    stats=json.loads((Path('..')/(name.split('_')[0]+'_20261216')/(name+'.audit.json')).read_text())
    rows.append(f"|{name}|{stats['start'][11:19]}|{stats['records']}|{len(stats['missing_seconds'])}|{stats['max_read_gap_ms']}|{summary['valid_s']}|{summary['activity_s']}|{summary['median']:.4f}|")
text="""# 工位无人对照 · 2026-12-16

按用户提供的场景标签记录。RG660MK、同一手机、jedy、2.4 GHz、信道 6、20 MHz。原厂驱动，QoS Data，ping 载荷 1200 字节，目标间隔 20 ms，每 200 ms 发送启动命令。两段各 75 秒，分开校准，各剔除前 15 秒再评估。时间为北京时间。每条链单独记录，不能将记录数当成独立空口包数。

|段|开始时间|记录数|整秒缺失|最大读取间隔 ms|有效检测秒|活动秒|分数中位数|
|---|---|---:|---:|---:|---:|---:|---:|
"""+'\n'.join(rows)+"""

- empty 为本轮无人对照，seated 为较早采集的静坐样本。未独立核实人员或其他运动，活动报警只表示信道变化。手机标识已替换为 peer。原始固件时戳为零时使用主机读取时间，无法作精确空口时序分析。
- 两类样本采集时段不同，速率、链路和环境随时间变化可能造成差异。各段活动阈值随基线变化，不能从活动秒数直接推断工位占用。
- comparison.json 的 profile_rms 采用 TX0、RX1–3、64 子载波 HE-SU。按帧均值归一化，逐链每秒至少 5 条才取中位数，再跨秒取中位数。两段间 192 维差值的均方根越小，信道形状越相似。仅作探索，未据此训练或验收在场检测器。
- 解压后在 empty_20261216 下运行 python3 audit.py empty_a empty_b 校验 I/Q、幅度与编号并重算。使用本次与静坐两份解压目录并列，运行 python3 compare.py 可重新比较。record.py 采集依赖板上 csilib，离线分析只用 Python 标准库。
"""
Path('README.md').write_text(text)
files = [Path('empty_'+n+x) for n in 'ab' for x in ('.jsonl.gz','.scores.jsonl','.audit.json')]
files += list(map(Path,('audit.py','record.py','compare.py','comparison.json','ping.txt','README.md','../detect.py')))
def key(p):
    return p.name if p.parent==Path('..') else 'empty_20261216/'+p.name
target='../RG660MK_CSI_empty_20261216.zip'
with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED) as z:
    for p in files:
        z.write(p,key(p),zipfile.ZIP_STORED if p.suffix=='.gz' else zipfile.ZIP_DEFLATED)
    z.writestr('SHA256SUMS',''.join(hashlib.sha256(p.read_bytes()).hexdigest()+'  '+key(p)+'\n' for p in files))
with zipfile.ZipFile(target) as z:
    assert z.testzip() is None
print(*rows,sep='\n')
