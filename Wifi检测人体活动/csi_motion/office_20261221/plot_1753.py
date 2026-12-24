"""Plot the frozen 17:53 paired test by cue interval."""
import csv
from pathlib import Path
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties

folder = Path(__file__).resolve().parent
font = FontProperties(fname='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc')
plt.rcParams.update({'font.family':font.get_name(),'axes.spines.top':False,
    'axes.spines.right':False,'axes.spines.left':False,'axes.spines.bottom':False,
    'text.color':'#163550','ytick.color':'#45586d','xtick.color':'#45586d'})
with (folder/'ktouch_1753_verify.csv').open() as file:
    rows = list(csv.DictReader(file))
assert len(rows)==300
fig,ax = plt.subplots(figsize=(11,3.1))
fig.subplots_adjust(left=.093,right=.96,top=.64,bottom=.25)
fig.text(.038,.86,'老人机链路  /  双人场景验证',fontsize=17,weight='bold')
colors = {'walking':'#007c77','not_walking':'#d6dee7','unknown':'#db8124'}
for x,s,c in [(.56,'检出走动','#007c77'),(.70,'未检出','#78899d'),(.84,'数据不足','#db8124')]:
    fig.text(x,.86,'■ '+s,color=c,fontsize=11)
for y,k in [(1,'v3'),(0,'v4')]:
    ax.bar(range(300),[.78]*300,bottom=y,width=1,align='edge',
           color=[colors[r[k]] for r in rows],linewidth=0)
for x,s in [(30,'两人静坐'),(150,'一人往返，另一人静坐'),(270,'回座静坐')]:
    ax.text(x,1.95,s,ha='center',fontsize=11)
for x in [60,240]:
    ax.axvline(x,color='#213454',linewidth=1.2)
ax.set_xlim(0,300)
ax.set_xticks(range(0,301,60),[f'17:{m}:01' for m in range(53,59)])
ax.set_yticks([1.39,.39],['第三版','第四版'])
ax.tick_params(length=0,pad=7)
fig.text(.093,.045,'按提示时间分段，每格对应一秒末的判定。橙色时段不计为静止。',fontsize=10)
fig.savefig(folder/'ktouch_1753_verify.png',dpi=135)
