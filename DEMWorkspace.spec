from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH)
sys.path.insert(0, str(root))
from dem_tool.assets import packaged_assets
datas = []
datas.extend(packaged_assets(root))
oauth_client = root/'assets'/'google-desktop-client.json'
if oauth_client.is_file():
    datas.append((str(oauth_client), 'assets'))
report_defaults = root/'assets'/'team-report-defaults.json'
if report_defaults.is_file():
    datas.append((str(report_defaults), 'assets'))
for folder, extensions in [('public', {'.html','.js','.css'}),
                           ('templates', {'.html','.txt','.xlsx'})]:
    base = root / folder
    for path in base.rglob('*'):
        if path.is_file() and path.suffix in extensions and not any(
                p in {'data','__pycache__','node_modules'} for p in path.relative_to(base).parts):
            if folder == 'dem_tool' and path.parent != base:
                continue
            datas.append((str(path), str(path.parent.relative_to(root))))
hidden = collect_submodules('dem_bot') + ['keyring.backends.Windows', 'PIL.Image', 'PIL.ImageDraw']
hidden += collect_submodules('dem_tool')
# Stable-ABI native extensions (including cryptography) load Python's ABI
# forwarding DLL. PyInstaller may omit it on newer Python versions.
abi_dlls = [(str(p), '.') for p in Path(sys.base_prefix).glob('python3*.dll')]
abi_dlls += [(str(p), '.') for p in (Path(sys.base_prefix)/'abi3t-compat').glob('*.dll')]
a = Analysis(['app.py'], pathex=[str(root)], binaries=abi_dlls, datas=datas,
             hiddenimports=hidden, excludes=['pytest','unittest'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='DEM Workspace',
          console=False, icon=str(root/'assets'/'dem-workspace.ico'))
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='DEM Workspace')
