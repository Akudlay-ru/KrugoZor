"""Direct capture and a loopback-only browser camera."""
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np
from PyQt5.QtCore import QBuffer, QIODevice
from PyQt5.QtGui import QImageReader

BROWSER_CAMERA = -1


def read_frame(cap):
    if isinstance(cap, BrowserCamera):
        return cap.read()
    # DirectShow can allocate a buffer even when retrieval failed.
    if not cap.grab():
        return False, None
    ok, frame = cap.retrieve()
    if not ok or frame is None or not frame.size:
        return False, None
    return True, frame


def decode_frame(data):
    buf = QBuffer()
    buf.setData(data)
    buf.open(QIODevice.ReadOnly)
    size = QImageReader(buf, b"jpeg").size()
    if not (0 < size.width() <= 1920 and 0 < size.height() <= 1920
            and size.width() * size.height() <= 2073600):
        return None
    try:
        return cv2.imdecode(np.frombuffer(data, np.uint8),
                            cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    except cv2.error:
        return None


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def log_message(self, *args):
        pass

    def reply(self, status, data=b''):
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Permissions-Policy', 'camera=(self), microphone=()')
        self.send_header('Content-Security-Policy',
                         "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "connect-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'")
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_GET(self):
        cam = self.server.cam
        if self.headers.get('Host') != cam.host or self.path != '/':
            return self.reply(404)
        self.reply(200, cam.page)

    def do_POST(self):
        cam = self.server.cam
        if (self.path != '/frame' or self.headers.get('Host') != cam.host
                or self.headers.get('Origin') != 'http://' + cam.host
                or self.headers.get('X-Camera') != cam.key or not cam.active):
            return self.reply(403)
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            length = 0
        if self.headers.get('Content-Type') != 'image/jpeg' or not 0 < length <= 4194304:
            return self.reply(400)
        data = self.rfile.read(length)
        frame = decode_frame(data) if len(data) == length else None
        if frame is None:
            return self.reply(400)
        with cam.lock:
            if not cam.active or self.headers.get('X-Camera') != cam.key:
                return self.reply(403)
            cam.frame = frame
            cam.height, cam.width = frame.shape[:2]
        time.sleep(1 / cam.fps)
        self.reply(204)


class BrowserCamera:
    def __init__(self, title, width=0, height=0, fps=30):
        self.lock = threading.Lock()
        self.frame = None
        self.width = self.height = 0
        self.fps = min(60, max(1, int(fps or 30)))
        self.active = False
        page = Path(__file__).with_name('kgz_camera.html').read_text('utf-8')
        self.page = (page.replace('@TITLE@', title).replace('@WIDTH@', str(int(width or 1280)))
                     .replace('@HEIGHT@', str(int(height or 720))).replace('@FPS@', str(self.fps))).encode()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.host = '127.0.0.1:' + str(self.server.server_port)
        self.server.cam = self
        self.key = secrets.token_urlsafe(32)
        self.active = True
        threading.Thread(target=self.server.serve_forever, args=(.05,), daemon=True).start()
        try:
            if not self.reopen():
                self.release()
        except Exception:
            self.release()
            raise

    def reopen(self):
        with self.lock:
            if not self.active:
                return False
            self.key = secrets.token_urlsafe(32)
            self.frame = None
        return webbrowser.open_new_tab('http://' + self.host + '/#' + self.key)

    def read(self):
        with self.lock:
            frame, self.frame = self.frame, None
        return frame is not None, frame

    def release(self):
        with self.lock:
            if not self.active:
                return
            self.active = False
            self.frame = None
        self.server.shutdown()
        self.server.server_close()

    def isOpened(self):
        return self.active

    def getBackendName(self):
        return 'Browser'

    def get(self, prop):
        return {cv2.CAP_PROP_FRAME_WIDTH: self.width, cv2.CAP_PROP_FRAME_HEIGHT: self.height,
                cv2.CAP_PROP_FPS: self.fps}.get(prop, 0)

    def set(self, prop, value):
        return False
