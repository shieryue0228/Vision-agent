"""Vision-Agent backend package."""

import os
import sys
from pathlib import Path


def _load_windows_runtime() -> None:
    if sys.platform != "win32":
        return
    from ctypes import WinDLL

    from dotenv import dotenv_values

    name = "VISION_WINDOWS_MSVC_RUNTIME"
    env_file = Path(__file__).resolve().parents[1] / ".env"
    library = os.environ.get(name) or dotenv_values(env_file).get(name)
    if library:
        path = Path(library)
        if not path.is_absolute() or path.name.lower() != "msvcp140.dll" or not path.is_file():
            raise RuntimeError(f"{name} must name a trusted absolute msvcp140.dll path")
        WinDLL(str(path))


_load_windows_runtime()
