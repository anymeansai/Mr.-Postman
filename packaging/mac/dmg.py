# Layout of the window that opens when the download is double-clicked (used by dmgbuild)
import os
app = defines["app"]
files = [app]
symlinks = {"Applications": "/Applications"}
icon_locations = {os.path.basename(app): (170, 190), "Applications": (470, 190)}
background = defines["background"]
window_rect = ((200, 200), (640, 448))  # the title bar takes 28 of it
icon_size = 112
text_size = 13
format = "UDZO"
