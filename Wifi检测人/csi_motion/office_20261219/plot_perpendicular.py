from pathlib import Path
import csv
from matplotlib import pyplot as plt
from matplotlib.patches import Patch

root=Path(__file__).resolve().parent
def read(n):
    with (root/n).open() as f:
        return list(csv.DictReader(f))
fig=plt.figure(figsize=(10.5,4.8))
plt.rcParams['font.family']='Noto Sans CJK JP'
fig.text(.045,.90,'老人机链路  /  走动路线与回座记录',size=16,weight='bold',color='#123849')
ax=fig.add_axes([.04,.22,.32,.57])
ax.plot([0,1],[.5,.5],color='#728493',lw=2)
ax.scatter([0,1],[.5,.5],s=95,c='#193d55',zorder=3)
ax.text(0,.38,'CPE',ha='center');ax.text(1,.38,'老人机',ha='center')
ax.annotate('',xy=(.43,.93),xytext=(.43,.07),arrowprops=dict(arrowstyle='<->',lw=3,color='#087b71'))
ax.plot([.43,.49,.49],[.56,.56,.5],color='#193d55')
ax.text(.5,.83,'来回走动',color='#087b71')
ax.set(xlim=(-.18,1.18),ylim=(0,1));ax.set_aspect('equal');ax.axis('off')
fig.text(.055,.14,'方向示意，交点位置未测量',color='#476275',size=10)
ax=fig.add_axes([.48,.31,.48,.43])
colors={'walking':'#ba491e','not_walking':'#c9e6df','unknown':'#9caebd'}
rows=read('seated_v3_162248_ticks.csv')
live=read('seated_v3_162248_live.csv')
for i,r in enumerate(live):
    t=float(r['elapsed_s'])
    w=min(.5,float(live[i+1]['elapsed_s'])-t) if i<len(live)-1 else .2
    ax.broken_barh([(t,w)],(.72,.55),facecolor=colors[r['walking']],antialiased=False)
for i,r in enumerate(rows):
    ax.broken_barh([(i,1)],(-.28,.55),facecolor=colors[r['state']],antialiased=False)
ax.set(xlim=(0,120),xlabel='回座记录时间（秒）')
ax.set_yticks([1,0],['板端实时','逐秒回放'])
ax.tick_params(length=0,pad=6)
for s in ax.spines.values():s.set_visible(False)
ax.legend(handles=[Patch(color=c,label=l) for c,l in zip(colors.values(),['疑似走动','未检出','数据不足'])],ncol=3,frameon=False,loc='lower center',bbox_to_anchor=(.5,1.0))
fig.text(.43,.11,'实时接口从第 18 秒开始记录，前段留白。',color='#476275',size=10)
fig.savefig(root/'perpendicular.png',dpi=145)
