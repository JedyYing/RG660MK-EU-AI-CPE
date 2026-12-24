import csv
from pathlib import Path
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

root = Path(__file__).resolve().parent
plt.rcParams['font.family'] = 'Noto Sans CJK JP'
fig,axes=plt.subplots(2,1,figsize=(10,5.4))
fig.subplots_adjust(left=.15,right=.97,top=.78,hspace=.85,bottom=.13)
fig.text(.045,.92,'老人机链路  /  走动提示与算法响应',size=16,weight='bold',color='#10364c')
fig.text(.045,.85,'横轴为采集开始后的秒数。提示时刻为估计值，包含阅读提示和走回工位的时间。',size=10)
colors={'walking':'#087b71','unknown':'#b1bdc9','not_walking':'#e8eff2','cue':'#cf6832'}
for ax,name,start,stop,title in zip(axes,['walk_validation','walk_holdout'],[22,17],[84,50],['第一轮','第二轮']):
    ax.barh(2,stop-start,left=start,color=colors['cue'],height=.6)
    for y,version in [(1,2),(0,3)]:
        with (root/f'walk_ticks_v{version}.csv').open() as f:
            rows=[r for r in csv.DictReader(f) if r['segment']==name]
        ax.barh([y]*len(rows),[1]*len(rows),left=range(len(rows)),height=.60,
                color=[colors[r['state']] for r in rows],linewidth=0)
        for lo,hi in [(0,start),(start,stop),(stop,len(rows))]:
            part=rows[lo:hi]
            print(name,version,lo,hi,sum(r['state']=='walking' for r in part),sum(r['state']=='unknown' for r in part))
    for x in (start,stop):
        ax.axvline(x,ls=':',color='#cf6832',lw=1)
    ax.set_xlim(0,len(rows))
    ax.set_yticks([2,1,0],['提示走动','第二版','第三版'])
    ax.tick_params(length=0,pad=6)
    ax.set_title(title+'   ·   '+str(len(rows))+' 秒',loc='left',size=11)
    for spine in ax.spines.values():
        spine.set_visible(False)
fig.legend(handles=[Patch(color=colors[k],label=t) for k,t in [('walking','疑似走动'),('not_walking','未检出'),('unknown','数据不足')]],loc='upper right',ncol=3,frameon=False,bbox_to_anchor=(.98,.99))
fig.savefig(root/'walking.png',dpi=145)
