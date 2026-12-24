"""Summarize and visualize change at recorded CSI array positions."""
import csv
import json
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties
from replay_v6 import ROOT, play, CHAINS, TZ, dt

plt.rcParams.update({'font.family': FontProperties(fname='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc').get_name(),
    'font.size':10,'text.color':'#162e48','axes.labelcolor':'#162e48','axes.spines.top':False,
    'axes.spines.right':False,'axes.spines.left':False,'axes.spines.bottom':False,
    'ytick.color':'#425870','xtick.color':'#425870','axes.unicode_minus':False})
thresholds = {int(k):v for k,v in json.loads((ROOT/'v6_thresholds.json').read_text()).items()}


def array(rows,k):
    result = np.array([r['rx'][k]['tones'] if r['rx'][k] else [np.nan]*64 for _,r in rows])
    return result.T


def main():
    baseline = list(play('empty_stim',thresholds,True))[123:300]
    rows = list(play('person_walking',thresholds,True))
    colors = dict(motion='#08776a',quiet='#d2dee9',unknown='#e89828')
    fig,axes = plt.subplots(4,1,figsize=(12,7),sharex=True,
                             gridspec_kw={'height_ratios':[.27,1,1,1]})
    fig.subplots_adjust(left=.083,right=.9,bottom=.15,top=.82,hspace=.19)
    fig.text(.04,.924,'音箱链路   /   三路 CSI 变化与第六版判定',fontsize=18,weight='bold')
    fig.text(.04,.866,'2026-12-22    ·    文件 person_walking    ·    动作起止未核实，虚线为单人静坐报告时点',fontsize=10)
    for x,label,c in [(.64,'疑似走动','#08776a'),(.75,'未触发','#8098ad'),(.85,'数据不足','#ba6908')]:
        fig.text(x,.927,'■ '+label,color=c,fontsize=10)
    axes[0].bar(range(len(rows)),1,align='edge',color=[colors[r['state']] for _,r in rows],width=1)
    axes[0].set_yticks([])
    axes[0].set_ylabel('联合判定',rotation=0,labelpad=29,va='center')
    cmap=plt.get_cmap('magma').copy()
    cmap.set_bad('#c6d4de')
    with (ROOT/'v6_tones.csv').open('w') as file:
        w=csv.writer(file,lineterminator='\n')
        w.writerow(['rx','index','empty_stim_median','first90_median','last90_median','last90_minus_empty'])
        for k in CHAINS:
            ax=axes[k]
            x=array(rows,k)
            ref=np.nanmedian(array(baseline,k),axis=1)
            early=np.nanmedian(x[:,:90],axis=1)
            late=np.nanmedian(x[:,90:],axis=1)
            for j in range(64):
                w.writerow([k,j,*[round(a,7) for a in (ref[j],early[j],late[j],late[j]-ref[j])]])
            print('RX',k,'largest differences',np.argsort(ref-late)[:6])
            im=ax.imshow(x,aspect='auto',interpolation='nearest',origin='lower',
                         vmin=0,vmax=.025,extent=(0,180,-.5,63.5),cmap=cmap)
            ax.set_ylabel('RX'+str(k),rotation=0,labelpad=24,va='center')
            ax.set_yticks([0,16,32,48,63])
    for ax in axes:
        ax.set_xlim(0,180)
        ax.axvline(1797902095-(rows[0][0]-1),ls='--',lw=1.6,c='#29cce0')
        ax.tick_params(length=0,pad=5)
    axes[-1].set_xticks(range(0,181,30),[dt.datetime.fromtimestamp(rows[0][0]-1+i,TZ).strftime('%H:%M:%S') for i in range(0,181,30)])
    cb=fig.colorbar(im,cax=fig.add_axes([.919,.15,.014,.59]))
    cb.outline.set_visible(False)
    fig.text(.083,.048,'纵轴为记录数组索引 0–63。颜色越亮，归一化幅度变化越大。灰蓝色为缺数。三条链使用相同色阶，超过 0.025 按上限显示。')
    fig.savefig(ROOT/'v6_heatmap.png',dpi=140)


if __name__=='__main__':
    main()
