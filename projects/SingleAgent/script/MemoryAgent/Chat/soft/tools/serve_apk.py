"""手机下载 APK 用的极简 HTTP 服务。

为什么不用 `python -m http.server`：
它的响应只有 Content-Type 和 Content-Length，缺 Content-Disposition，
也不支持 Range 分段。手机自带浏览器（尤其国产 ROM）的下载器看到这种
响应会「页面能打开、点链接毫无反应」——正好对应真机上的现象。

这里补齐四个关键点：
  1. Content-Disposition: attachment  告诉浏览器这是要存盘的附件
  2. Accept-Ranges + 206 分段          下载管理器可以断点续传 / 多线程
  3. APK 专用 Content-Type             不会被当成网页去「预览」
  4. /apk/latest 固定入口              不用管文件名，永远拿最新包

用法：
    python tools/serve_apk.py                 # 8000 端口，服务 dist/
    python tools/serve_apk.py --port 8080
"""

from __future__ import annotations

import argparse
import html
import os
import re
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MIME = {
    ".apk": "application/vnd.android.package-archive",
    ".zip": "application/zip",
    ".txt": "text/plain; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
}

CHUNK = 256 * 1024


def mb(size: int) -> str:
    return f"{size / 1048576:.1f} MB"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ApkServe/1.0"
    root = "."

    # ---------- 路由 ----------

    def do_GET(self):
        self.route(head=False)

    def do_HEAD(self):
        self.route(head=True)

    def route(self, head: bool):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            return self.page(head)
        if path in ("/apk/latest", "/latest"):
            latest = self.pick_latest()
            if not latest:
                return self.fail(404, "dist 里没有 apk")
            return self.send_file(latest, head)
        return self.send_file(path.lstrip("/"), head)

    # ---------- 首页 ----------

    def page(self, head: bool):
        files = self.scan()
        rows = []
        for name, size in files:
            rows.append(
                '<li><a href="/{}">{}</a><em>{}</em></li>'.format(
                    quote(name), html.escape(name), mb(size)
                )
            )
        latest = self.pick_latest()
        if latest:
            button = (
                '<a class="big" href="/apk/latest">下载最新版<br>'
                '<span>{} · {}</span></a>'.format(
                    html.escape(os.path.basename(latest)), mb(os.path.getsize(latest))
                )
            )
        else:
            button = '<p class="warn">dist 目录里还没有安装包</p>'

        body = PAGE.replace("__BUTTON__", button).replace(
            "__LIST__", "\n".join(rows) or "<li>空</li>"
        ).encode("utf-8")

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head:
            self.wfile.write(body)

    # ---------- 文件 ----------

    def send_file(self, rel: str, head: bool):
        full = os.path.normpath(os.path.join(self.root, rel))
        if not full.startswith(self.root) or not os.path.isfile(full):
            return self.fail(404, "没这个文件")
        size = os.path.getsize(full)
        ctype = MIME.get(os.path.splitext(full)[1].lower(), "application/octet-stream")

        start, end, status = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:  # bytes=-N 表示最后 N 字节
                    start = max(0, size - int(m.group(2)))
                start, end = min(start, size - 1), min(end, size - 1)
                if start > end:
                    return self.fail(416, "Range 越界")
                status = 206

        base = os.path.basename(full)
        ascii_name = base.encode("ascii", "ignore").decode().strip() or "download.apk"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header(
            "Content-Disposition",
            'attachment; filename="{}"; filename*=UTF-8\'\'{}'.format(ascii_name, quote(base)),
        )
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if head:
            return

        with open(full, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = fh.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # 手机上用户点了取消，正常

    # ---------- 工具 ----------

    def scan(self):
        out = []
        try:
            for name in os.listdir(self.root):
                if name.startswith("."):
                    continue
                full = os.path.join(self.root, name)
                if os.path.isfile(full) and name.lower().endswith(".apk"):
                    out.append((name, os.path.getsize(full)))
        except OSError:
            pass
        return sorted(out)

    def pick_latest(self):
        """挑版本号最大的 apk：按 versionCode 主序，文件名兜底。"""
        best, best_key = None, None
        for name, _ in self.scan():
            key = (self.version_key(name), os.path.getmtime(os.path.join(self.root, name)))
            if best_key is None or key > best_key:
                best, best_key = os.path.join(self.root, name), key
        return best

    @staticmethod
    def version_key(name: str):
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", name)
        return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)

    def fail(self, code: int, msg: str):
        body = f"<h1>{code}</h1><p>{html.escape(msg)}</p>".encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


PAGE = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>语音助手 安装包</title>
<style>
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  body { margin: 0; padding: 28px 18px 48px; font-family: system-ui, -apple-system, "PingFang SC", sans-serif;
         background: #f5f6f7; color: #1a1a1a; }
  h1 { font-size: 26px; margin: 0 0 6px; }
  .hint { color: #666; font-size: 15px; line-height: 1.7; margin: 0 0 22px; }
  .big { display: block; padding: 30px 20px; border-radius: 20px; background: #1a7f43; color: #fff;
         text-align: center; text-decoration: none; font-size: 22px; font-weight: 600; line-height: 1.5;
         box-shadow: 0 8px 20px rgba(26,127,67,.28); }
  .big:active { background: #156535; }
  .big span { font-size: 15px; font-weight: 400; opacity: .9; }
  .warn { color: #b00; }
  .sub { margin: 30px 0 10px; font-size: 14px; color: #888; }
  ul { list-style: none; margin: 0; padding: 0; }
  li { display: flex; justify-content: space-between; gap: 12px; align-items: center;
       background: #fff; border-radius: 12px; padding: 14px 16px; margin-bottom: 10px; font-size: 14px; }
  li a { color: #1a7f43; text-decoration: none; word-break: break-all; }
  li em { color: #999; font-style: normal; white-space: nowrap; font-size: 13px; }
</style>
<h1>语音助手</h1>
<p class="hint">点下面的大按钮开始下载，完成后点通知栏里的文件安装。</p>
__BUTTON__
<p class="sub">全部文件</p>
<ul>
__LIST__
</ul>
</html>
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--dir", default=os.path.join(ROOT, "dist"))
    args = ap.parse_args()

    root = os.path.abspath(args.dir)
    if not os.path.isdir(root):
        print(f"目录不存在：{root}")
        return 1

    Handler.root = root
    try:
        httpd = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    except OSError as e:
        print(f"端口 {args.port} 起不来：{e}")
        return 1

    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass

    print(f"服务目录：{root}")
    for ip in ips:
        print(f"手机打开：http://{ip}:{args.port}/")
    print("Ctrl+C 结束")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
