"""设置窗“测试连接”回归测试：Key 不被清空、粘贴脏 Key 自动清理、本机 127.0.0.1 不走系统代理、请求头正确。"""
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.abspath("."))
from PySide6.QtWidgets import QApplication

from freefall_win.core import config
from freefall_win.providers import llm as providers
from freefall_win.core.config import Settings

store = {}
config.set_key = lambda p, k: store.__setitem__(p, k)
config.get_key = lambda p: store.get(p, "")
providers.get_key = config.get_key
seen = {}


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        seen["auth"] = self.headers.get("authorization")
        seen["xkey"] = self.headers.get("x-api-key")
        self.rfile.read(int(self.headers["content-length"]))
        if seen["auth"] != "Bearer sk-proxy-1234567890":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"Invalid proxy API key"}}')
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'data: {"choices":[{"delta":{"content":"done \\"ok\\""}}]}\n\ndata: [DONE]\n\n')

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]

app = QApplication(sys.argv)
from freefall_win.ui.settings_dialog import SettingsDialog  # noqa: E402

d = SettingsDialog(Settings(provider="custom", base_url=f"http://127.0.0.1:{port}/v1", model="gpt-6-luna"))
d.key.setText('  "Bearer sk-proxy-1234567890"\n')
d._test()
for _ in range(100):
    app.processEvents()
    if d.test_btn.isEnabled():
        break
    time.sleep(0.05)
print("result:", d.test_out.text())
print("key field kept:", repr(d.key.text()))
print("stored:", store)
print("headers:", seen)
assert d.test_out.text().startswith("✓"), d.test_out.toolTip()
assert d.key.text() == "sk-proxy-1234567890"
assert seen["xkey"] == "sk-proxy-1234567890"
print("SETTINGS TEST OK")
srv.shutdown()
