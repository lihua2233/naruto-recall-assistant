from pathlib import Path
import os
import sys
from contextlib import contextmanager
from tempfile import NamedTemporaryFile

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
HOME = Path(sys.executable).parent if getattr(sys, "frozen", False) else ROOT
ASSETS = ROOT / "assets"
DATA = HOME / "运行记录"

def ensure_data():
    try:
        DATA.mkdir(parents=True, exist_ok=True)
    except OSError:
        alternate = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / '好友召回助手' / '运行记录'
        alternate.mkdir(parents=True, exist_ok=True)
        return alternate
    return DATA

@contextmanager
def atomic_text(path, encoding='utf-8'):
    stream = NamedTemporaryFile(mode='w', newline='', encoding=encoding, dir=path.parent,
                                prefix=path.name + '.', suffix='.tmp', delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            yield stream
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
