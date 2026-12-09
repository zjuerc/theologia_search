from pathlib import Path
import os
import sys
from importlib import metadata
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

PROJECT_ROOT = Path(SPECPATH).parent
sys.path.insert(0, str(Path(SPECPATH)))
if '+cpu' not in metadata.version('torch'):
    raise ValueError('Use the CPU PyTorch wheel to build the public installer.')
qt_series = tuple(int(part) for part in metadata.version('PySide6-Essentials').split('.')[:2])
if sys.platform == 'win32' and qt_series >= (6, 12):
    # PyInstaller imports Qt in fresh Python processes. Give them the same
    # Windows ICU setup as the source launcher.
    roots = [str(PROJECT_ROOT / 'installer' / 'qt-build'), str(PROJECT_ROOT)]
    if os.environ.get('PYTHONPATH'):
        roots.append(os.environ['PYTHONPATH'])
    os.environ['PYTHONPATH'] = os.pathsep.join(roots)
conda_dlls = Path(sys.base_prefix) / "Library" / "bin"
binaries = [
    (str(conda_dlls / name), ".")
    for name in ("sqlite3.dll", "tcl86t.dll", "tk86t.dll")
    if (conda_dlls / name).is_file()
]
if sys.platform == 'win32':
    qt_platforms = metadata.distribution('PySide6-Essentials').locate_file('PySide6/plugins/platforms')
    binaries += [
        (str(qt_platforms / name), 'PySide6/plugins/platforms')
        for name in ('qwindows.dll', 'qoffscreen.dll')
    ]
datas = [
    (str(PROJECT_ROOT / "assets"), "assets"),
    (str(PROJECT_ROOT / "installer" / "README.txt"), "."),
    (str(PROJECT_ROOT / "CATALOG.txt"), "."),
    (str(PROJECT_ROOT / "license"), "license"),
]
for package in ("torch", "transformers", "huggingface_hub", "safetensors", "tokenizers", "numpy", "psutil"):
    datas += copy_metadata(package)
datas += collect_data_files('kernels', includes=['_internals/python_depends.json'])

hiddenimports = [
    "pagination",
    "common",
    "gui",
    "periods",
    "search",
    "transformers.models.qwen3.configuration_qwen3",
    "transformers.models.qwen3.modeling_qwen3",
    "transformers.models.qwen2.tokenization_qwen2",
]

a = Analysis(
    [str(PROJECT_ROOT / "qt_gui.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "pandas", "scipy", "sklearn", "torchvision", "torchaudio", "sentence_transformers"],
    noarchive=False,
)
# Keep distribution metadata for runtime version checks. The installer copies
# the original notices into a short, separate path for Windows installations.
a.datas = [
    entry for entry in a.datas
    if not any(part.endswith('.dist-info') for part in Path(entry[0]).parts[:-1])
    or Path(entry[0]).name in {'METADATA', 'top_level.txt', 'entry_points.txt'}
]
if sys.platform == 'win32' and qt_series >= (6, 12):
    # Qt uses unversioned Windows ICU DLLs. Conda can expose incompatible
    # same-name files to PyInstaller's dependency scanner.
    a.binaries = [entry for entry in a.binaries
                  if Path(entry[0]).name.lower() not in {'icuuc.dll', 'icuin.dll'}]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    name="TheologiaSearch",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    exclude_binaries=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="TheologiaSearch",
)
