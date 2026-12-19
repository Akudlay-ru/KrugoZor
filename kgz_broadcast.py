"""Local camera viewing with an active-only Windows power request."""
import ctypes
import logging
import sys
import threading
import time

import cv2
from kgz_camera import BROWSER_CAMERA, BrowserCamera
from PyQt5 import QtCore, QtGui, QtWidgets


logger = logging.getLogger("KrugoZor.broadcast")


class DisplayAwake:
    CONTINUOUS = 0x80000000
    ACTIVE = CONTINUOUS | 0x00000001 | 0x00000002

    def __init__(self):
        self.active = False

    def start(self):
        if not self.active and sys.platform == "win32":
            self.active = bool(ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(self.ACTIVE)))
        return self.active

    def stop(self):
        if self.active:
            if ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(self.CONTINUOUS)):
                self.active = False


class BroadcastWindow(QtWidgets.QWidget):
    def __init__(self, owner, capture_factory):
        super().__init__()
        self.owner = owner
        self.capture_factory = capture_factory
        self._active = False
        self._source = None
        self._worker = None
        self._retiring_worker = None
        self._frame = None
        self._last_main_id = -1
        self._last_signal_at = 0.0
        self._painted = None
        self._signal_size = None
        self._signal_state = "waiting"
        self._dark_since = None
        self._awake = DisplayAwake()

        self.setWindowTitle("КругоЗор / Трансляция без обработки")
        self.resize(960, 600)
        self._image = QtWidgets.QLabel("Выберите камеру и нажмите «Начать»")
        self._image.setAlignment(QtCore.Qt.AlignCenter)
        self._image.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Ignored)
        self._image.setStyleSheet("background: #111; color: #eee;")
        self._source_box = QtWidgets.QComboBox()
        self._source_box.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
        self._source_box.setToolTip("Источник видео в окне трансляции")
        self._capture_mode = QtWidgets.QComboBox()
        self._capture_mode.addItem("1920×1080", (1920, 1080))
        self._capture_mode.addItem("Авто", None)
        self._capture_mode.setToolTip("Режим захвата отдельной камеры. Для основной камеры используется её текущий поток.")
        self._source_box.currentIndexChanged.connect(self._update_capture_mode)
        self._toggle = QtWidgets.QPushButton("Начать")
        self._refresh_button = QtWidgets.QPushButton("Обновить список")
        self._fullscreen_scale = QtWidgets.QComboBox()
        self._fullscreen_scale.addItem("Заполнить экран", True)
        self._fullscreen_scale.addItem("Сохранить пропорции", False)
        self._fullscreen_scale.setToolTip("Масштаб в полном экране. Заполнение растягивает весь кадр до краёв.")
        fullscreen = QtWidgets.QPushButton("На весь экран")
        fullscreen.setToolTip("F11: полный экран. Esc: вернуться в окно.")
        self._status = QtWidgets.QLabel()
        self._status.setWordWrap(True)

        self._controls = QtWidgets.QWidget()
        controls = QtWidgets.QHBoxLayout(self._controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addWidget(QtWidgets.QLabel("Камера"))
        controls.addWidget(self._source_box, 1)
        controls.addWidget(self._refresh_button)
        controls.addWidget(QtWidgets.QLabel("Захват"))
        controls.addWidget(self._capture_mode)
        controls.addWidget(self._toggle)
        controls.addWidget(self._fullscreen_scale)
        controls.addWidget(fullscreen)
        self._layout = QtWidgets.QVBoxLayout(self)
        self._window_margins = self._layout.getContentsMargins()
        self._layout.addWidget(self._image, 1)
        self._layout.addWidget(self._controls)
        self._layout.addWidget(self._status)
        self._toggle.clicked.connect(self._toggle_capture)
        self._refresh_button.clicked.connect(self._refresh)
        fullscreen.clicked.connect(self._toggle_fullscreen)
        QtWidgets.QShortcut(QtGui.QKeySequence("F11"), self, activated=self._toggle_fullscreen)
        QtWidgets.QShortcut(QtGui.QKeySequence("Esc"), self, activated=self.showNormal)
        self._timer = QtCore.QTimer(self, interval=15)
        self._timer.timeout.connect(self._render)
        self.refresh_sources()

    @property
    def uses_main(self):
        return self._active and self._source is None

    def reserved_indices(self):
        if self._source not in (None, BROWSER_CAMERA) and (self._active or self._retiring_worker is not None):
            return (self._source,)
        return ()

    def refresh_sources(self):
        if self._active:
            return
        selected = self._source_box.currentData()
        self._source_box.clear()
        current = self.owner.camera_index
        name = self.owner.camera_display_name(current, include_props=False)
        self._source_box.addItem(f"Основная ({name})", None)
        for index in sorted(set(self.owner.available_cameras) - {current, BROWSER_CAMERA}):
            self._source_box.addItem(self.owner.camera_display_name(index, include_props=False), index)
        self._source_box.addItem("Другая камера через браузер", BROWSER_CAMERA)
        match = self._source_box.findData(selected)
        self._source_box.setCurrentIndex(max(0, match))
        self._update_capture_mode()

    def _update_capture_mode(self):
        self._capture_mode.setEnabled(not self._active and self._source_box.currentData() is not None)

    def _refresh(self):
        self.owner.refresh_cameras()
        self.refresh_sources()

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.WindowStateChange:
            full = self.isFullScreen()
            self._layout.setContentsMargins(*(0, 0, 0, 0) if full else self._window_margins)
            self._controls.setVisible(not full)
            self._status.setVisible(not full)
            self._painted = None

    def _toggle_capture(self):
        if self._active:
            self.stop()
        else:
            self.start()

    def start(self):
        if self._active:
            return
        if self._retiring_worker is not None:
            self._status.setText("Камера ещё освобождается. Повторите попытку.")
            return
        self._source = self._source_box.currentData()
        self._frame = self._painted = None
        self._last_main_id = self.owner._pending_frame_id
        if self._source is None:
            # Reuse the primary camera, including when the vignette is hidden.
            if not self.owner._ensure_frame_source():
                self._status.setText("Не удалось открыть основную камеру.")
                return
        elif not self._open_secondary():
            return
        self._signal_state = "waiting"
        self._dark_since = None
        self._last_signal_at = time.monotonic()
        logger.info("Broadcast: started source=%s", self.owner.camera_index if self._source is None else self._source)
        self._active = True
        self._update_capture_mode()
        self._source_box.setEnabled(False)
        self._refresh_button.setEnabled(False)
        self._toggle.setText("Остановить")
        self._image.setText("Ожидание видеосигнала…")
        self._awake.start()
        self._update_status()
        self._timer.start()

    def _open_secondary(self):
        backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
        try:
            cap = (BrowserCamera("Трансляция", *(self._capture_mode.currentData() or (0, 0)))
                   if self._source == BROWSER_CAMERA else cv2.VideoCapture(self._source, backend))
        except (OSError, cv2.error):
            self._status.setText("Не удалось запустить источник камеры.")
            return False
        if not cap.isOpened():
            cap.release()
            self._status.setText("Камера недоступна или занята другим приложением.")
            return False
        resolution = self._capture_mode.currentData()
        if resolution is not None:
            width, height = resolution
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        fps = cap.get(cv2.CAP_PROP_FPS)
        capture_fps = round(fps) if 1 <= fps <= 240 else 30
        worker = self.capture_factory(threading.RLock())
        try:
            worker.set_capture(cap, self._source, capture_fps)
        except RuntimeError:
            cap.release()
            self._status.setText("Не удалось запустить захват с выбранной камеры.")
            return False
        self._worker = worker
        return True

    def _update_status(self):
        status = "Экран остаётся включённым, автосон приостановлен." if self._awake.active else (
            "Windows не подтвердила защиту от сна."
        )
        if self._signal_size is not None:
            width, height = self._signal_size
            status = f"Сигнал {width}×{height}. {status}"
        if self._signal_state == "dark":
            status = f"Источник передаёт почти чёрные кадры. {status}"
        elif self._signal_state == "missing":
            status = f"Нет новых кадров. {status}"
        self._status.setText(status)

    def _set_signal_state(self, state):
        if self._signal_state == state:
            return
        self._signal_state = state
        logger.info("Broadcast: signal=%s size=%s fullscreen=%s", state, self._signal_size, self.isFullScreen())
        self._update_status()

    def stop(self):
        was_main = self.uses_main
        self._active = False
        self._timer.stop()
        self._awake.stop()
        self._frame = self._painted = None
        self._last_signal_at = 0.0
        self._signal_size = None
        self._stop_secondary()
        if was_main:
            self.owner._release_frame_source_if_idle()
        self._source_box.setEnabled(True)
        self._refresh_button.setEnabled(True)
        self._toggle.setText("Начать")
        self._image.setText("Выберите камеру и нажмите «Начать»")
        self._status.clear()
        self.refresh_sources()

    def _stop_secondary(self):
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.stop_capture(release=True, wait=False)
            if worker.is_running():
                self._retiring_worker = worker
                QtCore.QTimer.singleShot(100, self._reap_worker)

    def _reap_worker(self):
        worker = self._retiring_worker
        if worker.is_running():
            QtCore.QTimer.singleShot(100, self._reap_worker)
            return
        worker.stop_capture(release=True, wait=False)
        self._retiring_worker = None

    def _render(self):
        now = time.monotonic()
        if self.uses_main and self.owner._pending_frame_id != self._last_main_id:
            self._last_main_id = self.owner._pending_frame_id
            self._frame = self.owner._pending_frame_bgr
            if self._frame is not None:
                self._last_signal_at = self.owner._pending_frame_at
        elif self._worker is not None:
            packet = self._worker.take_latest_frame()
            if packet is not None:
                self._last_signal_at, self._frame = packet

        if now - self._last_signal_at > 1.0:
            if self._signal_state != "missing":
                self._image.setText("Нет видеосигнала")
                self._painted = None
                self._dark_since = None
                self._set_signal_state("missing")
            return
        if self._frame is None:
            return
        size = self._image.size()
        ratio = self._image.devicePixelRatioF()
        keep_aspect = not (self.isFullScreen() and self._fullscreen_scale.currentData())
        render_key = size, ratio, keep_aspect
        if self._frame is self._painted and render_key == self._render_key:
            return
        height, width = self._frame.shape[:2]
        if self._signal_size != (width, height):
            self._signal_size = (width, height)
            self._update_status()
        if self._frame is not self._painted:
            # Sample the capture before conversion or scaling so display faults stay distinguishable.
            sample = self._frame[::max(1, height // 32), ::max(1, width // 32)]
            if sample.max() <= 8:
                if self._dark_since is None:
                    self._dark_since = now
                state = "dark" if now - self._dark_since >= 2.0 else "receiving"
            else:
                self._dark_since = None
                state = "receiving"
            self._set_signal_state(state)
        rgb = cv2.cvtColor(self._frame, cv2.COLOR_BGR2RGB)
        image = QtGui.QImage(rgb.data, width, height, rgb.strides[0], QtGui.QImage.Format_RGB888)
        aspect = QtCore.Qt.KeepAspectRatio if keep_aspect else QtCore.Qt.IgnoreAspectRatio
        pixmap = QtGui.QPixmap.fromImage(image).scaled(
            size * ratio, aspect, QtCore.Qt.SmoothTransformation)
        pixmap.setDevicePixelRatio(ratio)
        self._image.setPixmap(pixmap)
        self._painted = self._frame
        self._render_key = render_key

    def closeEvent(self, event):
        self.stop()
        if self.isFullScreen():
            self.showNormal()
        super().closeEvent(event)
