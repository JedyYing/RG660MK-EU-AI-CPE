#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SG885G 上的轻量 NLU HTTP 服务（Termux Python，标准库）。

GET /health
GET /nlu?text=上海天气怎么样
GET /predict?text=...
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from nlu_model import SmallNLU  # noqa: E402

MODEL = SmallNLU(os.path.join(HERE, "model.json"))


class H(BaseHTTPRequestHandler):
    server_version = "SG885G-NLU/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self._send(200, {"ok": True, "model": "tiny_nlu", "runtime": "termux-python"})
        if u.path in ("/nlu", "/predict"):
            q = parse_qs(u.query)
            text = (q.get("text") or [""])[0]
            if not text:
                return self._send(400, {"error": "missing text"})
            label, meta = MODEL.route(text)
            return self._send(200, {"text": text, "intent": label, "meta": meta})
        return self._send(404, {"error": "not found"})


if __name__ == "__main__":
    port = int(os.environ.get("NLU_PORT", "18094"))
    print("SG885G NLU listening on 127.0.0.1:%d" % port, flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
