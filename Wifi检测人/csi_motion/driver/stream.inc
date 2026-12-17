/* T930 diagnostic mode. CSI=1-1-16-0 selects passive timing.
 * CSI=1-1-16-200 enables bounded restart after 200 ms of silence.
 * Keep the public CSI_DATA_T layout and firmware timestamp unchanged. */
#include <linux/timekeeping.h>
#include <linux/mutex.h>
struct csi_session {
    RTMP_ADAPTER *owner;
    u64 stamp[CSI_RING_SIZE], last_ns, request_ns;
    unsigned long pushes, overruns, restarts;
    UINT32 delay_ms;
    UINT8 band;
};
static struct csi_session csi_sessions[3];
static DEFINE_MUTEX(csi_cmd_lock);

static struct csi_session *csi_lookup(RTMP_ADAPTER *ad)
{
    unsigned int i = hc_get_hw_band_idx(ad);
    return i < ARRAY_SIZE(csi_sessions) ? &csi_sessions[i] : NULL;
}

void csi_session_end(RTMP_ADAPTER *ad)
{
    struct csi_session *st = csi_lookup(ad);
    if (!st)
        return;
    mutex_lock(&csi_cmd_lock);
    NdisAcquireSpinLock(&ad->rCSIInfo.CSIBufferLock);
    if (st->owner == ad)
        WRITE_ONCE(st->owner, NULL);
    NdisReleaseSpinLock(&ad->rCSIInfo.CSIBufferLock);
    mutex_unlock(&csi_cmd_lock);
}

void csi_session_config(RTMP_ADAPTER *ad, struct CMD_CSI_CONTROL_T *cmd)
{
    struct csi_session *st = csi_lookup(ad);
    struct timespec64 now;
    mutex_lock(&csi_cmd_lock);
    csi_clean_ring_buffer(ad);
    if (st) {
        NdisAcquireSpinLock(&ad->rCSIInfo.CSIBufferLock);
        if (st->owner == ad)
            WRITE_ONCE(st->owner, NULL);
        if (!st->owner && cmd->ucMode == CSI_CONTROL_MODE_START &&
            cmd->ucCfgItem == CSI_PROC && cmd->ucValue1 == 16 &&
            (cmd->ucValue2 == 0 || cmd->ucValue2 == 200)) {
            memset(st, 0, sizeof(*st));
            st->delay_ms = cmd->ucValue2;
            st->band = cmd->BandIdx;
            ktime_get_raw_ts64(&now);
            st->request_ns = timespec64_to_ns(&now);
            cmd->ucValue1 = 0;
            cmd->ucValue2 = 0;
            WRITE_ONCE(st->owner, ad);
        }
        NdisReleaseSpinLock(&ad->rCSIInfo.CSIBufferLock);
    }
    mutex_unlock(&csi_cmd_lock);
}

void csi_counters(RTMP_ADAPTER *ad, unsigned long *out)
{
    struct csi_session *st = csi_lookup(ad);
    if (st && READ_ONCE(st->owner) == ad) {
        out[0] = READ_ONCE(st->pushes);
        out[1] = READ_ONCE(st->overruns);
        out[2] = READ_ONCE(st->restarts);
    }
}

/* Only while a timed proc reader is polling. Never flush pending samples. */
bool csi_poll_empty(RTMP_ADAPTER *ad)
{
    struct csi_session *st = csi_lookup(ad);
    struct CSI_INFO_T *info = &ad->rCSIInfo;
    struct CMD_CSI_CONTROL_T cmd = {0};
    struct timespec64 ts;
    u64 now, last;
    bool retry = false, empty = false;
    if (!st || READ_ONCE(st->owner) != ad || READ_ONCE(info->u4CSIBufferUsed))
        return false;
    mutex_lock(&csi_cmd_lock);
    NdisAcquireSpinLock(&info->CSIBufferLock);
    if (st->owner == ad && info->CSI_report_mode == CSI_PROC &&
        info->csi_wdev && !info->u4CSIBufferUsed) {
        empty = true;
        ktime_get_raw_ts64(&ts);
        now = timespec64_to_ns(&ts);
        last = max(st->last_ns, st->request_ns);
        if (st->delay_ms && st->restarts < 750 && now > last &&
            now - last >= (u64)st->delay_ms * 1000000) {
            st->request_ns = now;
            st->restarts++;
            cmd.BandIdx = st->band;
            cmd.ucMode = CSI_CONTROL_MODE_START;
            retry = true;
        }
    }
    NdisReleaseSpinLock(&info->CSIBufferLock);
    if (retry)
        HW_CSI_CTRL(ad, &cmd);
    mutex_unlock(&csi_cmd_lock);
    return empty;
}

