"""Build the portable Python edition from the checked-out sources and models."""
import ast
import base64
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from fetch_models import MODELS

ROOT = Path(__file__).resolve().parent
FILES = ('KruGoZor.pyw', 'kgz_camera.py', 'kgz_camera.html', 'kgz_broadcast.py',
         'kgz_face_director.py', 'kgz_hybrid_chroma.py', 'style.qss', 'icon.ico',
         'face_landmarker.task', 'selfie_segmenter.tflite', 'LICENSE')


def archive(entries):
    stream = io.BytesIO()
    with ZipFile(stream, 'w') as bundle:
        for name, content in entries.items():
            bundle.writestr(ZipInfo(name), content, compress_type=ZIP_DEFLATED, compresslevel=9)
    return stream.getvalue()


def build(destination):
    entries = {name: (ROOT / name).read_bytes() for name in FILES}
    for path, size, digest in MODELS:
        content = entries[Path(path).name]
        if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
            raise ValueError(path)
    tree = ast.parse(entries['KruGoZor.pyw'])
    defaults = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                    and getattr(n.targets[0], 'id', '') == 'FACTORY')
    entries['KrugoZor_data/config.json'] = json.dumps(defaults, ensure_ascii=False, indent=2).encode()
    payload = archive(entries)
    stub = (ROOT / 'portable_template.py').read_text('utf-8')
    code = (f'_RUNTIME_FILES = {FILES!r}\n'
            f'_PAYLOAD_SHA256 = "{hashlib.sha256(payload).hexdigest()}"\n'
            f'_PAYLOAD = {base64.b64encode(payload)!r}')
    portable = stub.replace('# BUNDLE_CONTENTS', code).encode()
    compile(portable, 'KruGoZor.pyw', 'exec')
    contents = {'KruGoZor.pyw': portable}
    for name in ('LICENSE', 'README.md', 'CHANGELOG.md', 'requirements.txt', 'requirements-optional.txt'):
        contents[name] = (ROOT / name).read_bytes()
    package = archive(contents)
    name = 'KruGoZor-15.2-Windows-Python314.zip'
    digest = hashlib.sha256(package).hexdigest()
    outputs = {'KruGoZor.pyw': portable, name: package,
               'SHA256SUMS.txt': f'{digest}  {name}\n'.encode()}
    destination.mkdir(parents=True, exist_ok=True)
    for filename, data in outputs.items():
        path = destination / filename
        if path.exists() and path.read_bytes() != data:
            raise FileExistsError(path)
    for filename, data in outputs.items():
        path = destination / filename
        if not path.exists():
            with path.open('xb') as out:
                out.write(data)
        assert path.read_bytes() == data
    print(name, digest)


if __name__ == '__main__':
    build(ROOT / 'dist')
