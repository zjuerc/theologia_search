"""Load Windows ICU before Qt wheels when Conda also supplies ICU."""
import ctypes
from importlib import metadata
import os
from pathlib import Path
import sys


_handles = []


def prepare_qt_runtime():
    if os.name != 'nt' or _handles:
        return
    if not getattr(sys, 'frozen', False):
        if not any((Path(prefix) / 'Library/bin/icuuc.dll').is_file()
                   for prefix in (sys.prefix, sys.base_prefix)):
            return
        try:
            series = tuple(int(part) for part in metadata.version('PySide6-Essentials').split('.')[:2])
        except metadata.PackageNotFoundError:
            return
        if series < (6, 12):
            return
    if os.environ.get('SystemRoot'):
        system = Path(os.environ['SystemRoot'])/'System32'
        paths = [system/name for name in ('icuuc.dll', 'icuin.dll')]
        if all(path.is_file() for path in paths):
            _handles.extend(ctypes.WinDLL(str(path)) for path in paths)
