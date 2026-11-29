# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['desktop_app.py'],
    pathex=[],
    binaries=[],
    datas=[('../Get-CodexUsage.ps1', '.'),
           ('assets', 'assets'),
           ('build/codex_status.img', 'build')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['numpy', 'PIL', 'matplotlib', 'pytest'],
    noarchive=False,
    optimize=0,
)
a.binaries = [entry for entry in a.binaries
              if not entry[0].lower().startswith('api-ms-win-')
              and entry[0].lower() not in ('ucrtbase.dll', 'icuuc.dll')]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='DeskHost',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app-icon.ico'],
)

import os, subprocess, zipfile
from pathlib import Path

collection = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='DeskRuntime')
archive = Path(workpath)/'runtime.zip'
runtime = Path(DISTPATH)/'DeskRuntime'
with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED, compresslevel=4) as bundle:
    for file in runtime.rglob('*'):
        if file.is_file():
            bundle.write(file, file.relative_to(runtime))

launcher = Path(DISTPATH)/'CodexDesk.exe'
compiler = Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
subprocess.run([str(compiler), '/nologo', '/target:winexe', '/platform:x64',
                '/r:System.IO.Compression.dll', '/r:System.IO.Compression.FileSystem.dll',
                '/r:System.Windows.Forms.dll', '/win32icon:'+str(Path(SPECPATH)/'app-icon.ico'),
                '/resource:'+str(archive)+',runtime.zip', '/out:'+str(launcher),
                str(Path(SPECPATH)/'Launcher.cs')], check=True)
