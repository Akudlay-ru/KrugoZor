# -*- coding: utf-8 -*-
"""КругоЗор v15.2. Переносимая версия для Windows x64 и Python 3.14.

Зависимости устанавливаются отдельно:
py -3.14 -m pip install PyQt5 opencv-contrib-python numpy psutil keyboard pyvirtualcam mediapipe==1.0.1

Обе модели, модули, тема и настройки первого запуска встроены.
"""
import base64
import ctypes
import hashlib
import io
import runpy
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def _portable_main():
    data = base64.b64decode(_PAYLOAD, validate=True)
    if hashlib.sha256(data).hexdigest() != _PAYLOAD_SHA256:
        raise ValueError("Встроенный комплект повреждён.")
    home = Path(__file__).resolve().parent
    with ZipFile(io.BytesIO(data)) as bundle, TemporaryDirectory(prefix="KruGoZor-assets-") as temporary:
        assets = Path(temporary)
        for name in _RUNTIME_FILES:
            (assets / name).write_bytes(bundle.read(name))

        config = home / "KrugoZor_data" / "config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        try:
            with config.open("xb") as stream:
                stream.write(bundle.read("KrugoZor_data/config.json"))
        except FileExistsError:
            pass

        sys.path.insert(0, str(assets))
        try:
            runpy.run_path(str(assets / "KruGoZor.pyw"), run_name="__main__",
                           init_globals={"_PORTABLE_HOME": str(home)})
        finally:
            sys.path.remove(str(assets))


def _portable_error(exc):
    message = f"Не удалось запустить КругоЗор.\n\n{exc}"
    if isinstance(exc, ImportError):
        message += (
            "\n\nПроверьте, что установлен Python 3.14 x64 и его библиотеки.\n"
            "py -3.14 -m pip install PyQt5 opencv-contrib-python numpy psutil "
            "keyboard pyvirtualcam mediapipe==1.0.1"
        )
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    elif sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(0, message, "КругоЗор v15.2", 0x10)


# BUNDLE_CONTENTS

if __name__ == "__main__":
    try:
        _portable_main()
    except Exception as exc:
        _portable_error(exc)
        sys.exit(1)
