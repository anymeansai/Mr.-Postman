# Built by packaging/mac/build.sh
import os
from PyInstaller.utils.hooks import collect_submodules
from postman import VERSION
ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
a = Analysis(
    [os.path.join(SPECPATH, "launch.py")], pathex=[ROOT],
    datas=[(os.path.join(ROOT, "postman", "ui"), "postman/ui"), (os.path.join(ROOT, "postman", "fonts"), "postman/fonts")],
    # The engine loads its parts by name when they are first needed, which PyInstaller cannot see: take them all.
    hiddenimports=[*collect_submodules("postman"), "keyring.backends.macOS"],
    excludes=["tkinter", "pytest", "PIL.ImageTk"],
)
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="Mr Postman", console=False)
coll = COLLECT(exe, a.binaries, a.datas, name="Mr Postman")
app = BUNDLE(
    coll, name="Mr Postman.app", icon=os.path.join(ROOT, "build", "icon.icns"), bundle_identifier="com.mrpostman.app", version=VERSION,
    info_plist={
        "LSMinimumSystemVersion": "13.0", "NSHighResolutionCapable": True, "NSRequiresAquaSystemAppearance": False,
        "NSDownloadsFolderUsageDescription": "To add the clips you downloaded.",
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    },
)
