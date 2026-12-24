"""Compare equal-duration K-Touch recordings without filling missing seconds."""
import csv
from pathlib import Path
import numpy as np
from matplotlib import pyplot as plt
from matplotlib.patches import Patch
from matplotlib.lines import Line2D

root = Path(__file__).resolve().parent
plt.rcParams.update({'font.family':'Noto Sans CJK JP','axes.spines.top':False,
                     'axes.spines.right':False,'axes.spines.left':False,
                     'axes.spines.bottom':False,'text.color':'#1d3748'})
fig, axes = plt.subplots(2, 1, figsize=(10,5.6), sharex=True, sharey=True)
fig.subplots_adjust(left=.075,right=.97,top=.78,bottom=.13,hspace=.4)
fig.text(.075,.91,'离开与回座后的 CSI 活动分数',fontsize=17,weight='bold')
fig.text(.075,.845,'2026-12-19    ·    K-Touch 老人机    /    RX1    /    2.4 GHz',fontsize=10)
fig.legend(handles=[Line2D([],[],color='#a5314b',ls='--',label='阈值 5'),
                    Patch(color='#dae1e6',label='数据不足')],frameon=False,
           loc='upper right',bbox_to_anchor=(.98,.92),ncol=2)
for ax,name,label,color in zip(axes,['away','return'],['离开办公室后','回座后'],['#07736e','#bd4919']):
    with (root / f'ktouch_{name}_ticks.csv').open() as fp:
        rows=list(csv.DictReader(fp))
    assert [int(r['tick']) for r in rows]==list(range(1,121))
    y=np.array([float(r['score'] or 'nan') for r in rows])
    x=np.arange(1,121)
    for part in [y,y[:60],y[60:],y[15:]]:
        print(label,len(part),'valid',np.isfinite(part).sum(),'median',np.nanmedian(part),
              'motion',sum(part>5),'p90',np.nanpercentile(part,90))
    for i in x[np.isnan(y)]:
        ax.axvspan(i-.5,i+.5,color='#dae1e6',lw=0)
    ax.axvline(60.5,color='#728494',ls=':',lw=.8)
    ax.axhline(5,ls='--',lw=1,color='#a5314b')
    ax.plot(x,y,color=color,lw=1.3,marker='.',ms=4)
    ax.set_title(label+'    '+rows[0]['time'],fontsize=11,loc='left',color=color,weight='bold')
    ax.set_title(f'中位数 {np.nanmedian(y):.2f}    |    活动 {sum(y>5)} / 可判定 {np.isfinite(y).sum()} 秒',fontsize=10,loc='right')
    ax.grid(axis='y',alpha=.18)
    ax.tick_params(length=0,labelsize=9)
    ax.set_xlim(.5,120.5)
axes[-1].set_ylim(bottom=0)
axes[-1].set_xticks([1,15,30,45,60,75,90,105,120])
axes[-1].set_xlabel('各段内时间（秒）')
fig.savefig(root/'ktouch_return.png',dpi=150)
