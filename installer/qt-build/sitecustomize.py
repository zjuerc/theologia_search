"""Prepare Qt in the isolated Python processes started by PyInstaller."""
from qt_runtime import prepare_qt_runtime

prepare_qt_runtime()
