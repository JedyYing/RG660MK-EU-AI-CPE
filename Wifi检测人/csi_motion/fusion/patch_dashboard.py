#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给 8099 看板：(1) 摄像头小窗叠加融合层 (2) 增加 /fuse 反代端点。"""
import sys

P = "/data/ai_cpe/hermes/home/aicpe_demo/aicpe_demo.py"
src = open(P, encoding="utf-8").read()
changed = False

# ================= 1) CSS =================
CSS_ANCHOR = "#fov{position:absolute;inset:0;pointer-events:none}"
CSS_ADD = (
    "#fov{position:absolute;inset:0;pointer-events:none}\n"
    "#fuseOverlay{position:absolute;left:0;right:0;bottom:0;padding:8px 10px;"
    "background:linear-gradient(transparent,rgba(6,12,24,.94));display:flex;"
    "align-items:center;gap:8px;flex-wrap:wrap;line-height:1.35;pointer-events:none}\n"
    "#fuseVerdict{font-size:15px;font-weight:800;letter-spacing:.3px}\n"
    "#fuseDetail{font-size:11.5px;color:#a8cdf0}\n"
    "#fuseMeta{font-size:10.5px;color:#7c93b0;margin-left:auto;text-align:right}\n"
    ".fv-person{color:#34d399}.fv-csi{color:#fbbf24}.fv-none{color:#94a3b8}.fv-unknown{color:#f87171}\n"
    ".fvdot{width:8px;height:8px;border-radius:50%;display:inline-block;flex:0 0 auto}\n"
    ".fvdot-on{background:#34d399;box-shadow:0 0 7px #34d399}.fvdot-off{background:#475569}"
)
if "#fuseOverlay" not in src:
    assert CSS_ANCHOR in src, "CSS 锚点缺失"
    src = src.replace(CSS_ANCHOR, CSS_ADD, 1)
    changed = True
    print("[1/3] CSS 已插入")
else:
    print("[1/3] CSS 已存在")

# ================= 2) HTML 叠加层 =================
HTML_ANCHOR = '<div id="fov"></div>'
HTML_ADD = (
    '<div id="fov"></div>\n'
    '        <div id="fuseOverlay">\n'
    '          <span class="fvdot fvdot-off" id="fuseDot"></span>\n'
    '          <span id="fuseVerdict" class="fv-unknown">CSI 融合 · 连接中</span>\n'
    '          <span id="fuseDetail"></span>\n'
    '          <span id="fuseMeta"></span>\n'
    '        </div>'
)
if 'id="fuseOverlay"' not in src:
    assert HTML_ANCHOR in src, "HTML 锚点缺失"
    src = src.replace(HTML_ANCHOR, HTML_ADD, 1)
    changed = True
    print("[2/4] HTML 叠加层已插入")
else:
    print("[2/4] HTML 已存在")

# ================= 3) JS 轮询 =================
JS_ANCHOR = 'var jsMode = (typeof fetch !== "undefined");'
JS_ADD = r"""var jsMode = (typeof fetch !== "undefined");

// === CSI + 摄像头融合轮询（2026-12-16）===
function fuseCls(v){
  if(!v) return 'fv-unknown';
  if(v.indexOf('有人')===0) return 'fv-person';
  if(v.indexOf('检测到活动')===0) return 'fv-csi';
  if(v==='无人') return 'fv-none';
  return 'fv-unknown';
}
function fuseTick(){
  fetch('/fuse', {cache:'no-store'}).then(function(r){return r.json()}).then(function(d){
    var v = document.getElementById('fuseVerdict');
    if(!v) return;
    v.textContent = d.verdict || '未知';
    v.className = fuseCls(d.verdict);
    var det = document.getElementById('fuseDetail');
    if(det){
      var parts = [];
      if(d.detail) parts.push(d.detail);
      if(d.faces) parts.push('人脸 '+d.faces);
      det.textContent = parts.join(' · ');
    }
    var meta = document.getElementById('fuseMeta');
    if(meta){
      if(d.csi_error){
        meta.textContent = d.csi_error==='8097 unreachable'?'融合服务离线':'CSI 连接异常';
      }else if(d.csi_version===6){
        var status = {motion:'疑似走动',quiet:'未触发走动',unknown:'数据不足'}[d.csi_state];
        if(d.csi_reason==='stale') status='数据过期';
        if(d.csi_reason==='peer_offline') status='终端离线';
        meta.textContent = 'CSI V6 · '+status+' · '+d.csi_valid+'/3 链有效';
      }else{
        meta.textContent = d.csi_score==null?'CSI 等待数据':'CSI '+d.csi_score;
      }
    }
    var dot = document.getElementById('fuseDot');
    if(dot) dot.className = 'fvdot ' + ((d.person||d.activity)?'fvdot-on':'fvdot-off');
  }).catch(function(){});
}
setTimeout(fuseTick, 1200);
setInterval(fuseTick, 2000);
// === 融合轮询结束 ===
"""
if "fuseTick" not in src:
    assert JS_ANCHOR in src, "JS 锚点缺失"
    src = src.replace(JS_ANCHOR, JS_ADD, 1)
    changed = True
    print("[3/4] JS 轮询已插入")
else:
    print("[3/4] JS 已存在")

# ================= 4) /fuse 反代路由 =================
ROUTE_ANCHOR = '        elif p == "/cam/stream":'
ROUTE_ADD = '''        elif p == "/fuse":
            # CSI + 摄像头融合状态（反代本地 8097）
            try:
                with _urlopen("http://127.0.0.1:8097/fusion", 6) as r:
                    _b = r.read()
                self._send(200, "application/json; charset=utf-8", _b.decode("utf-8", "ignore"))
            except Exception:
                self._send(200, "application/json; charset=utf-8",
                           json.dumps({"phase": "offline", "verdict": "融合服务离线",
                                       "detail": "", "person": False, "faces": 0,
                                       "activity": False, "csi_score": None,
                                       "csi_error": "8097 unreachable"},
                                      ensure_ascii=False))
        elif p == "/cam/stream":'''
if 'p == "/fuse"' not in src:
    assert ROUTE_ANCHOR in src, "路由锚点缺失"
    src = src.replace(ROUTE_ANCHOR, ROUTE_ADD, 1)
    changed = True
    print("[4/4] /fuse 反代路由已插入")
else:
    print("[4/4] /fuse 路由已存在")

if changed:
    open(P, "w", encoding="utf-8").write(src)
    print("已保存")
else:
    print("无需改动")
