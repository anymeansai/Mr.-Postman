"""Prints a picture into the log of the workflow, small, between two lines that can be found again."""
import base64
import io
import sys
from pathlib import Path

from PIL import Image

for name in sys.argv[1:]:
    seen = Image.open(name).convert("RGB")
    seen.thumbnail((1000, 1000))
    small = io.BytesIO()
    seen.save(small, "JPEG", quality=55)
    text = base64.b64encode(small.getvalue()).decode()
    print(f"PICTURE-START {Path(name).stem}", *(text[i:i + 400] for i in range(0, len(text), 400)), "PICTURE-END", sep="\n", flush=True)
