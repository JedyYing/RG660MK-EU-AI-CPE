"""Render the office experiment with identical time and score scales."""
from pathlib import Path
import csv
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.lines import Line2D

root = Path(__file__).resolve().parent
def read(name):
    with (root / name).open() as stream:
        return list(csv.DictReader(stream))

prior = read('ktouch_ticks.csv')
away = read('ktouch_away_ticks.csv')
assert len(prior) == len(away) == 120
plt.rcParams.update({'font.family':'Noto Sans CJK JP', 'axes.spines.top':False,
                     'axes.spines.right':False,'axes.spines.left':False,
                     'axes.spines.bottom':False,'text.color':'#18344a'})
fig, axes = plt.subplots(4, 1, figsize=(10,7.8), sharex=True, sharey=True)
fig.subplots_adjust(left=.08,right=.97,top=.87,bottom=.10,hspace=.5)
fig.text(.08,.948,'办公室 CSI 活动分数  |  CPE 与固定老人机',fontsize=16,weight='bold')
fig.text(.08,.907,'2026-12-19    ·    2.4 GHz   /   RX1    ·    每秒读取一次新版判定',fontsize=10)
fig.legend(handles=[Line2D([],[],color='#994056',ls='--',label='阈值 5'),
                    Patch(color='#dfe4e8',label='数据不足')],frameon=False,
           loc='upper right',bbox_to_anchor=(.98,.947),ncol=2)
for ax,rows,label,color in zip(axes,[prior[:60],prior[60:],away[:60],away[60:]],
        ['走动时段','回座后','离开后 · 第 1 分钟','离开后 · 第 2 分钟'],
        ['#ba5020','#45589c','#057469','#057469']):
    y=np.array([float(r['score'] or 'nan') for r in rows])
    ok=np.isfinite(y)
    x=np.arange(1,61)
    print(label,'BK',sum(r['BK']=='motion' for r in rows),'shadow',sum(y>5),sum(ok),
          'median',np.nanmedian(y),'p90',np.nanpercentile(y,90))
    ax.set_title(label+'    '+rows[0]['time'],fontsize=11,loc='left',color=color,weight='bold')
    ax.set_title(f'中位数 {np.nanmedian(y):.2f}    |    活动 {sum(y>5)} / 可判定 {sum(ok)} 秒',fontsize=10,loc='right')
    for i in x[~ok]:
        ax.axvspan(i-.5,i+.5,color='#dfe4e8',lw=0)
    ax.axhline(5,ls='--',lw=1,color='#994056')
    ax.plot(x,y,lw=1.5,color=color,marker='.',ms=4)
    ax.grid(axis='y',alpha=.2)
    ax.tick_params(length=0,labelsize=9)
    ax.set_xlim(.5,60.5)
axes[-1].set_ylim(bottom=0)
axes[-1].set_xticks([1,10,20,30,40,50,60])
axes[-1].set_xlabel('各段内时间（秒）')
fig.savefig(root/'ktouch_three_states.png',dpi=150)
