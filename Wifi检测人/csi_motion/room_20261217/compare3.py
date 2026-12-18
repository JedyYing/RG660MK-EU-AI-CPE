import json, numpy as np, datetime as dt, sys
def read(name):
    with open(name+'.txt') as f:
        start=int(f.readline()) - (8 if name=='walk2' else 0)
        data=json.load(f)
    print(name,dt.datetime.fromtimestamp(start,dt.timezone(dt.timedelta(hours=8))),data['last'],data['ts']-start)
    rows=[(t-start,x) for t,x in data['rows'] if start<=t<start+60]
    t=np.array([r[0] for r in rows])
    x=np.array([r[1] for r in rows])
    x=x[:,np.any(x!=0,axis=0)]
    diff=np.sqrt(np.mean(np.diff(x,axis=0)**2,axis=1))
    sec=np.array([np.median(v) if len(v) else np.nan for i in range(60) for v in [diff[t[1:].astype(int)==i]]])
    print(x.shape,t[0],t[-1],np.diff(t).max(), 'rms mean/median/p90', diff.mean(),np.percentile(diff,[50,90]), 'sd',x.std(0).mean())
    print('5s',np.round(np.nanmedian(sec.reshape(-1,5),axis=1),4))
    print('scores',np.percentile([s for a,s,d in data['scores'] if start<=a<start+60],[50,90]))
    return t,x,sec
a=read('walk2')
if len(sys.argv)>1: sys.exit()
from pathlib import Path
confirmed=Path('away2.txt').exists()
b=read('away2' if confirmed else 'post2')
c=read('seated2')
np.savetxt("seconds3.csv",np.column_stack([np.arange(60),a[2],b[2],c[2]]),delimiter=",",header="second_start,walk_median_rms,post_median_rms,seated_median_rms",comments="",fmt=["%d","%.6f","%.6f","%.6f"])
import matplotlib.pyplot as plt
plt.rcParams.update({'font.family':'Noto Sans CJK JP','axes.spines.top':False,'axes.spines.right':False,'axes.unicode_minus':False})
fig,axs=plt.subplots(2,3,figsize=(14,5.7),sharey='row',layout='constrained')
lim=np.percentile(np.concatenate([abs(x-np.median(x,0)) for t,x,s in (a,b,c)]),99)
for j,((t,x,s),label,color) in enumerate(zip((a,b,c),('室内走动','离开后' if confirmed else '提示离开后（状态待确认）','回座后'),('#c24c22','#087575','#524aa8'))):
    ax=axs[0,j]
    ax.set_title(label+'   ·   '+str(len(t))+' 帧',loc='left',weight='bold',color=color)
    ax.plot(np.arange(60)+.5,s,color=color,lw=1.7)
    ax.grid(axis='y',alpha=.25)
    ax.set_ylim(bottom=0)
    ax.set_xlim(0,60)
    ax=axs[1,j]
    im=ax.pcolormesh(np.r_[0,(t[:-1]+t[1:])/2,60],np.arange(x.shape[1]+1),(x-np.median(x,0)).T,cmap='RdBu_r',vmin=-lim,vmax=lim)
    ax.set_xlabel('时间（秒）')
axs[0,0].set_ylabel('帧间幅度均方根差（每秒中位数）')
axs[1,0].set_ylabel('有效子载波序号')
fig.colorbar(im,ax=axs[1,:],label='归一化幅度相对本段中位数的偏差',orientation='horizontal',aspect=55,pad=.04)
fig.savefig('compare3.png',dpi=160)
fig.savefig('/tmp/csi_chk3.png',dpi=75)
