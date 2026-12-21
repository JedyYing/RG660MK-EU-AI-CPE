#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
可中断播放：播放期间持续检测唤醒词，命中立即停播并回到唤醒态。

用法（板端）：
    from barge_in import play_interruptible
    result = play_interruptible(dev, wav_path, infer, on_wake)
"""
import os
import subprocess
import time


def play_interruptible(dev, wav, infer, frame_fn=None, on_wake=None, timeout=30):
    """
    播放 wav，期间用 infer(b'K'+pcm) 检测唤醒词。
    命中 → 立即 kill aplay，调用 on_wake()，返回 'interrupted'
    正常播完 → 返回 'played'
    失败 → 返回 'failed'
    """
    p = subprocess.Popen(['aplay', '-q', '-D', dev, str(wav)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    t0 = time.monotonic()
    try:
        while p.poll() is None:
            if time.monotonic() - t0 > timeout:
                p.kill()
                p.wait()
                return 'timeout'

            # 有帧回调就边播边检测唤醒词
            if frame_fn is not None and infer is not None:
                try:
                    end, pcm = frame_fn()
                except Exception:
                    continue
                if pcm and infer(b'K' + pcm) == b'K':
                    p.kill()
                    p.wait()
                    if on_wake:
                        try:
                            on_wake()
                        except Exception:
                            pass
                    return 'interrupted'
            else:
                time.sleep(0.02)

        return 'played' if p.returncode == 0 else 'failed'
    except Exception:
        try:
            p.kill()
            p.wait()
        except Exception:
            pass
        return 'failed'
