# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["kokoro-onnx>=0.4", "soundfile>=0.12"]
# ///
"""Read clips aloud with the local Kokoro voice: {name: text} on stdin, <folder>/<name>.mp3 out."""
import json
import os
import sys
from pathlib import Path

import soundfile
from kokoro_onnx import Kokoro

models = Path(os.environ.get("KOKORO_DIR", Path.home() / ".cache/hyperframes/tts"))
kokoro = Kokoro(str(models / "models/kokoro-v1.0.onnx"), str(models / "voices/voices-v1.0.bin"))
folder = Path(sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
for name, text in json.load(sys.stdin).items():
    samples, rate = kokoro.create(text, voice=os.environ.get("KOKORO_VOICE", "af_heart"), lang="en-us")
    soundfile.write(folder / f"{name}.mp3", samples, rate)
