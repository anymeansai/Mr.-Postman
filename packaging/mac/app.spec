# Built by packaging/mac/build.sh
import os
from postman import VERSION
ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
a = Analysis(
    [os.path.join(SPECPATH, "launch.py")], pathex=[ROOT],
    datas=[(os.path.join(ROOT, "postman", "ui"), "postman/ui"), (os.path.join(ROOT, "postman", "fonts"), "postman/fonts")],
    hiddenimports=["postman.publish.zernio", "postman.publish.youtube", "postman.publish.facebook", "keyring.backends.macOS"],
    excludes=["tkinter", "pytest", "PIL.ImageTk"],
)
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="Mr Postman", console=False)
coll = COLLECT(exe, a.binaries, a.datas, name="Mr Postman")
app = BUNDLE(
    coll, name="Mr Postman.app", icon=os.path.join(ROOT, "build", "icon.icns"), bundle_identifier="com.mrpostman.app", version=VERSION,
    info_plist={
        "LSMinimumSystemVersion": "12.0", "NSHighResolutionCapable": True, "NSRequiresAquaSystemAppearance": False,
        "NSDownloadsFolderUsageDescription": "To add the clips you downloaded.",
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    },
)
