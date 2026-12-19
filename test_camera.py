"""Local integration test. No physical camera, user profile or network required."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import runpy
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
from http.client import HTTPConnection

import cv2
import numpy as np
from PyQt5.QtWidgets import QApplication
from kgz_camera import BROWSER_CAMERA, read_frame
from kgz_broadcast import BroadcastWindow


class Direct:
    def __init__(self, index, backend):
        self.open = index in (0, 1)

    def isOpened(self):
        return self.open

    def release(self):
        self.open = False

    def get(self, prop):
        return 30

    def set(self, *args):
        return True

    def grab(self):
        return self.open

    def retrieve(self):
        return True, np.full((120, 160, 3), 91, np.uint8)


def send(cam, color, origin=None, key=None):
    data = cv2.imencode('.jpg', np.full((180, 320, 3), color, np.uint8))[1].tobytes()
    con = HTTPConnection(cam.host, timeout=3)
    con.request('POST', '/frame', data, {'Origin': origin or 'http://' + cam.host,
                'X-Camera': key or cam.key, 'Content-Type': 'image/jpeg'})
    reply = con.getresponse()
    reply.read()
    con.close()
    return reply.status


def test_cameras():
    app = QApplication.instance() or QApplication([])
    bad = Direct(0, 0)
    bad.retrieve = lambda: (False, np.ones((5, 5, 3), np.uint8))
    assert read_frame(bad) == (False, None)
    with tempfile.TemporaryDirectory() as home, patch('cv2.VideoCapture', Direct), \
            patch('webbrowser.open_new_tab', return_value=True), \
            patch('kgz_broadcast.DisplayAwake.start'), patch('kgz_broadcast.DisplayAwake.stop'):
        mod = runpy.run_path('KruGoZor.pyw', init_globals={'_PORTABLE_HOME': home})
        import logging
        mod['RoundCamWindow'].__init__.__globals__['_logger'] = logging.getLogger('test')
        args = SimpleNamespace(camera=0, width=0, height=0, fps=30, vcam_res=None,
                               vcam_res_explicit=None, start_hidden=False, debug=False)
        cls = mod['RoundCamWindow']
        cls._apply_hotkeys = lambda self: None
        w = cls(args)
        try:
            w.dynamic_crop.enabled = w.chroma.enabled = False
            w.show()
            b = BroadcastWindow(w, mod['CameraCaptureLoop'])
            w._broadcast_window = b
            b.show()
            def pump():
                for _ in range(10):
                    app.processEvents()
                    time.sleep(.015)
                w._on_tick()
                b._render()
            pump()
            assert w.last_frame_bgr.shape == (120, 160, 3)
            assert set(w.available_cameras) == {-1, 0, 1}
            b._source_box.setCurrentIndex(b._source_box.findData(1))
            b.start()
            pump()
            assert b.reserved_indices() == (1,) and b._painted is not None
            w.switch_camera(BROWSER_CAMERA)
            cam = w.cap
            assert send(cam, 88, 'https://invalid.example') == 403
            assert send(cam, 88, key='invalid') == 403
            assert send(cam, 123) == 204
            pump()
            assert int(w.last_frame_bgr.mean()) == 123 and int(b._painted.mean()) == 91
            assert w._last_window_layer is not None
            b.stop()
            pump()
            b.refresh_sources()
            b._source_box.setCurrentIndex(0)
            b.start()
            assert send(cam, 167) == 204
            pump()
            assert int(b._painted.mean()) == 167
            b.stop()
            pump()
            b._source_box.setCurrentIndex(b._source_box.findData(-1))
            b.start()
            second = b._worker._cap
            assert second.host != cam.host and b.reserved_indices() == ()
            assert send(second, 210) == 204 and send(cam, 112) == 204
            pump()
            assert int(b._painted.mean()) == 210 and int(w.last_frame_bgr.mean()) == 112
            time.sleep(1.1)
            pump()
            assert b._painted is None and w.last_frame_bgr is None
            b.stop()
            pump()
            assert not second.isOpened()
            w.save_config(immediate=True)
            w.state.camera_index = 0
            w.load_config()
            assert w.state.camera_index == -1
            old = cam.key
            w.switch_camera(-1)
            assert send(cam, 121, key=old) == 403
            w.switch_camera(0)
            pump()
            assert not cam.isOpened() and int(w.last_frame_bgr.mean()) == 91
            print('PASS: direct, browser, independent and shared broadcast, timeout, reopen, config, cleanup')
        finally:
            w._cleanup_resources()


if __name__ == '__main__':
    test_cameras()
