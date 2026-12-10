# Building the Windows Installer

This document is for the build machine only. End users do not need Python,
PySide6, pip, PyInstaller, or Inno Setup.

## One-time build-machine setup

Use x64 Windows 10 or 11, Python 3.12, and Inno Setup 6.7. Build in an isolated
environment from the repository root on `master`. The CPU build can live
under the ignored `build` directory.

```powershell
python -m venv .\build\installer-cpu
$InstallerPython = '.\build\installer-cpu\Scripts\python.exe'
& $InstallerPython -m pip install --index-url https://download.pytorch.org/whl/cpu --no-deps 'torch==2.14.1+cpu'
& $InstallerPython -m pip install -r .\installer\requirements-public.txt
& $InstallerPython -m pip check
```

Prepare the public SQLite library and its Qwen profile under
`generated`. Keep the two verified snapshots available to the build for
the semantic smoke test. These must be the same revisions and receipts the
public profile expects. Pass `-ModelsDir` for a custom checkpoint location and
`-IsccPath` if the compiler is outside the standard installation paths.

The installer stages the search-only SQLite file, its manifest, and the
matching Qwen profile and vectors. It rejects auxiliary KB tables, indexes,
and views. The rebuild uses the complete source KB to produce the compact
search index.

For a new approved public library, update the KB and SQLite fingerprints in
`installer/public_library.py` from the verified public bundle.

## Create the installer

```powershell
.\installer\build_installer.ps1 -PythonExe $InstallerPython
```

The output directory contains the setup executable, all numbered data files,
and checksums.

```text
theologia_search\release\public-vVERSION-YYYYMMDD-HHMMSS\
```

The build verifies the public database, vector mapping, and model contract,
then freezes the Qt application with CPU Torch. It runs regular and semantic
search in the frozen app before compiling setup. The smoke reports are saved
in the build staging directory. The installed app downloads official Qwen
weights only when selected in setup.
For unattended installs, pass `/TASKS=qwen` explicitly to request that
download. An unsuccessful download leaves regular search available.
