import csv
from pathlib import Path
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
p=Path(__file__).resolve().parent
with (p/'seated_v3_ticks.csv').open() as fp:
    rows=list(csv.DictReader(fp))
with (p/'seated_v3_live.csv').open() as fp:
    live=list(csv.DictReader(fp))
plt.rcParams['font.family']='Noto Sans CJK JP'
fig,ax=plt.subplots(figsize=(10,3.4))
fig.subplots_adjust(left=.2,right=.97,top=.68,bottom=.23)
colors={'walking':'#b7411b','not_walking':'#cae5e1','unknown':'#a3a8b3'}
fig.text(.045,.87,'老人机链路  /  回座后两分钟',weight='bold',size=16,color='#173249')
fig.text(.045,.75,'实时接口从第 19 秒开始采样。回放从空状态启动，每秒末读取一次。',size=10)
for i,r in enumerate(live):
    t=float(r['elapsed_s'])
    width=min(.5,float(live[i+1]['elapsed_s'])-t) if i<len(live)-1 else .2
    ax.broken_barh([(t,width)],(1.72,.55),facecolor=colors[r['walking']],antialiased=False)
for y,key in [(1,'state'),(0,'shadow')]:
    for i,r in enumerate(rows):
        c=colors.get(r[key],colors['walking'] if r[key]=='motion' else colors['not_walking'])
        ax.broken_barh([(i,1)],(y-.28,.55),facecolor=c,antialiased=False)
ax.set_yticks([2,1,0],['第三版 · 板端实时','第三版 · 逐秒回放','两秒波动 · 逐秒回放'])
ax.set_xticks(range(0,121,10))
ax.set_xlim(0,120);ax.tick_params(length=0,pad=6)
ax.set_xlabel('相对采集开始时间（秒）')
for s in ax.spines.values():s.set_visible(False)
fig.legend(handles=[Patch(color=c,label=l) for c,l in zip(colors.values(),['有提示','无提示','数据不足'])],ncol=3,frameon=False,loc='upper right',bbox_to_anchor=(.98,.97))
fig.savefig(p/'seated_v3.png',dpi=140)
