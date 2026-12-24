"""Draw the last trial with approximate labels and both decision series."""
import json
from pathlib import Path

root = Path(__file__).parent


def read(name):
    return list(map(json.loads, (root / name).read_text().splitlines()))


data = read("validation.jsonl")
tuned = read("tuned.jsonl")
svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="426" viewBox="0 0 1000 426">',
       '<rect width="100%" height="100%" fill="#fafbfc"/>',
       '<g font-family="sans-serif" font-size="15" fill="#1b3549">']


def label(x, y, text):
    svg.append(f'<text x="{x}" y="{y}">{text}</text>')


def box(x, y, w, h, color):
    svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{color}"/>')


label(28, 31, "RG660MK  /  2.4 GHz CSI    ·    80 秒实测    ·    走动时段按通知与自计时估算")
box(145, 55, 150, 177, "#e2e8f0")
box(445, 55, 200, 177, "#c4efdb")
label(163, 78, "静止校准")
label(468, 78, "约 20 秒真人走动")
label(25, 127, "变化分数")
for value in [0, .1, .2]:
    y = 232 - 600 * value
    box(145, y, 800, 1, "#c6d1db")
    label(100, y+4, str(value))
points = " ".join(f'{150+10*r["second"]},{232-600*r["score"]:.2f}' for r in data)
svg.append(f'<polyline points="{points}" fill="none" stroke="#125da0" stroke-width="2"/>')
for row, name, top in [(data, "板上实时", 253), (tuned, "调参回放", 298)]:
    label(25, top+18, name)
    for r in row:
        box(145+10*r["second"], top, 10, 24, dict(motion="#cb532c", quiet="#cfe1eb",
            calibrating="#e2e8f0", unknown="#2a3946")[r["state"]])
for t in range(0, 81, 10):
    label(141+t*10, 348, str(t))
label(959, 348, "秒")
box(145, 380, 20, 14, "#cb532c")
label(173, 393, "检测到活动")
box(310, 380, 20, 14, "#cfe1eb")
label(340, 393, "静止")
label(470, 393, "回程和落座时间未知，第 65–76 秒的报警待核实。")
(root / "validation.svg").write_text("\n".join(svg + ["</g></svg>"]))
