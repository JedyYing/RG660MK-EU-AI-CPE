"""Rebuild the five touched objects from the local SDK's recorded Kbuild flags."""
import collections, difflib, os, re, shlex, subprocess, tempfile
from pathlib import Path

here = Path(__file__).resolve().parent
sdk = Path(os.environ.get("CSI_SDK", "/opt/RG660MK_SDK_old_T930")).resolve()
linux = next((sdk/"openwrt/build_dir").glob("target-aarch64*/linux-gem6xxx_evb6988_cpe_mt7992_emmc"))
kernel = linux/"linux-5.15.134"
src = linux/"mt_wifi7/mt_wifi"
ap = src.parent/"mt_wifi_ap"
tool = next((sdk/"mtk/prebuilt/openwrt-toolchain").glob("arm64-a55*/bin"))
os.environ["PATH"] = str(tool)+":"+os.environ["PATH"]
tmp = Path(tempfile.mkdtemp(prefix="t930-csi-"))
print(tmp, flush=True)
os.chdir(kernel)
prefix = "aarch64-openwrt-linux-musl-"

def cmd(path):
    line = path.read_text().splitlines()[0].split(' := ',1)[1].split(';')[0]
    return shlex.split(line.replace('/home/jedyying/RG660MK_SDK/T930',str(sdk)))

def run(args, **kw):
    subprocess.run(list(map(str,args)),check=True,**kw)

def compile_one(obj,source,out):
    args=cmd(obj.with_name('.'+obj.name+'.cmd'))
    assert args[0]==prefix+'gcc' and args[-3]=='-o'
    args=[x for x in args[:-2] if not x.startswith('-Wp,-MMD,')]
    run(args[:-1]+['-iquote',obj.parent,'-UCSI_TS_FALLBACK_SUPPORT',args[-1],out,source])

changed={}
patch=[]
for file in ['common/cmm_cfg.c','ap/ap_cfg.c','os/linux/rt_proc.c','chip/mcu/andes_mt.c','chip/mcu/cmm_fw_uni_event.c']:
    path=src/file
    original=path.read_text()
    s=re.sub(r'^#ifdef CSI_TS_FALLBACK_SUPPORT\n.*?^#endif[^\n]*\n','',original,flags=re.S|re.M)
    def replace(old,new):
        global s
        assert s.count(old)==1,old
        s=s.replace(old,new)
    if file=='common/cmm_cfg.c':
        start='bool wlanPushCSIData(RTMP_ADAPTER *pAd, struct CSI_DATA_T *prCSIData)\n{'
        replace(start,(here/'stream.inc').read_text()+start+'''
    struct timespec64 now;
    struct csi_session *st = csi_lookup(pAd);''')
        anchor='/* Put the CSI data into CSI event queue */'
        replace(anchor, '''if (st && READ_ONCE(st->owner) == pAd) {
        ktime_get_raw_ts64(&now);
        st->last_ns = timespec64_to_ns(&now);
        st->pushes++;
        if (prCSIInfo->u4CSIBufferUsed == CSI_RING_SIZE)
            st->overruns++;
    }
    '''+anchor)
        anchor='os_move_mem(&(prCSIInfo->arCSIBuffer[prCSIInfo->u4CSIBufferTail]),'
        replace(anchor,'''if (st && READ_ONCE(st->owner) == pAd)
        st->stamp[prCSIInfo->u4CSIBufferTail] = st->last_ns;
    '''+anchor)
        anchor='bool wlanPopCSIData(RTMP_ADAPTER *pAd, struct CSI_DATA_T *prCSIData)\n{'
        replace(anchor,'''bool csi_pop_timed(RTMP_ADAPTER *, struct CSI_DATA_T *, u64 *);
'''+anchor+'''
    return csi_pop_timed(pAd, prCSIData, NULL);
}

bool csi_pop_timed(RTMP_ADAPTER *pAd, struct CSI_DATA_T *prCSIData, u64 *ns)
{
    struct csi_session *st = csi_lookup(pAd);''')
        anchor='os_move_mem(prCSIData,\n\t\t&(prCSIInfo->arCSIBuffer[prCSIInfo->u4CSIBufferHead]),'
        replace(anchor,'''if (ns && st && READ_ONCE(st->owner) == pAd)
        *ns = st->stamp[prCSIInfo->u4CSIBufferHead];
    '''+anchor)
    if file=='ap/ap_cfg.c':
        anchor='/*clear the CSI buffer*/\n\t\tcsi_clean_ring_buffer(pAd);'
        replace(anchor,'''extern void csi_session_config(RTMP_ADAPTER *, struct CMD_CSI_CONTROL_T *);
        csi_session_config(pAd, prCSICtrl);''')
    if file=='os/linux/rt_proc.c':
        anchor='#define CSI_PROC_ROOT'
        replace(anchor,'''extern bool csi_pop_timed(RTMP_ADAPTER *, struct CSI_DATA_T *, u64 *);
extern bool csi_poll_empty(RTMP_ADAPTER *);
extern void csi_counters(RTMP_ADAPTER *, unsigned long *);
extern void csi_session_end(RTMP_ADAPTER *);
'''+anchor)
        anchor='mt_proc_show(seq, "csi_fw_version: %03d\\n", prCSIInfo->FWVer);'
        replace(anchor,anchor+'''
    {
        unsigned long n[3] = {0};
        csi_counters(pAd, n);
        mt_proc_show(seq, "csi_v3: pushes=%lu overruns=%lu restarts=%lu\\n", n[0], n[1], n[2]);
    }''')
        replace('UINT_32 u4CopySize = 0;', 'u64 stamp_ns = 0;\n    UINT_32 u4CopySize = 0;')
        anchor='/* alloc mem for CSIData */'
        replace(anchor,'''if (!prCSIInfo->bIncomplete && csi_poll_empty(pAd))
        return -EAGAIN;
    '''+anchor)
        replace('if (wlanPopCSIData(pAd, rTmpCSIData)) {','if (csi_pop_timed(pAd, rTmpCSIData, &stamp_ns)) {')
        anchor='prCSIInfo, rTmpCSIData);'
        replace(anchor,anchor+'''
            if (stamp_ns && i4Pos >= 6 && i4Pos <= Max_Stream_Bytes - 11) {
                __le64 ns = cpu_to_le64(stamp_ns);
                __le16 size = cpu_to_le16(i4Pos + 11 - 6);
                temp[i4Pos++] = 0xe1;
                temp[i4Pos++] = 8;
                temp[i4Pos++] = 0;
                memcpy(temp + i4Pos, &ns, sizeof(ns));
                i4Pos += sizeof(ns);
                memcpy(temp + 4, &size, sizeof(size));
            }''')
        anchor='int csi_proc_deinit(RTMP_ADAPTER *pAd)\n{'
        replace(anchor,anchor+'\n    csi_session_end(pAd);')
    item=tmp/path.name
    item.write_text(s)
    patch.extend(difflib.unified_diff(original.splitlines(True),s.splitlines(True),'a/'+file,'b/'+file))
    out=item.with_suffix('.o')
    changed[path.with_suffix('.o')]=out
    compile_one(path.with_suffix('.o'),item,out)

(here/'mt_wifi.patch').write_text(''.join(patch))
# Reconstruct the SDK's ordered ld -r common object list and verify it byte for byte.
index=collections.defaultdict(list)
for obj in src.rglob('*.o'):
    index[obj.name].append(obj)
files=subprocess.check_output([prefix+'readelf','-Ws',src/'cmm_objs.o'],text=True)
objs=[]
for line in files.splitlines():
    cols=line.split()
    if len(cols)>7 and cols[3]=='FILE':
        obj,=index[Path(cols[7]).stem+'.o']
        objs.append(obj)
assert src/'common/cmm_cfg.o' in objs
run([prefix+'ld','-r','-o',tmp/'control.o',*objs])
run(['cmp',tmp/'control.o',src/'cmm_objs.o'])
run([prefix+'ld','-r','-o',tmp/'cmm_objs.o',*(changed.get(o,o) for o in objs)])
changed[src/'cmm_objs.o']=tmp/'cmm_objs.o'
link=cmd(ap/'.mt_wifi.o.cmd')
ix=link.index('-o')
inputs=[Path(os.path.normpath(x)) for x in link[ix+2:]]
assert set(changed)-set(inputs)=={src/'common/cmm_cfg.o'}
run(link[:ix+1]+[tmp/'mt_wifi.o']+[changed.get(x,x) for x in inputs])
(tmp/'mt_wifi.mod').write_text((ap/'mt_wifi.mod').read_text().replace('/home/jedyying/RG660MK_SDK/T930',str(sdk)))
post=['scripts/mod/modpost','-m','-o',tmp/'Module.symvers','-e','-i','Module.symvers']
for module in ('mt_wifi_osal','mac80211','hw_nat','wifi_md_coex'):
    post.extend(['-i',linux/'symvers'/f'{module}.symvers'])
run(post+[tmp/'mt_wifi.o'])
compile_one(ap/'mt_wifi.mod.o',tmp/'mt_wifi.mod.c',tmp/'mt_wifi.mod.o')
link=cmd(ap/'.mt_wifi.ko.cmd')
run([a.replace(str(ap),str(tmp)) for a in link])
run([prefix+'strip','--strip-debug',tmp/'mt_wifi.ko'])
run(['modinfo', '-F','vermagic',tmp/'mt_wifi.ko'])
print('module:',tmp/'mt_wifi.ko')
