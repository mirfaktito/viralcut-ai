import shutil
from pathlib import Path

def get_ffmpeg():
    path = shutil.which("ffmpeg")
    if path:
        return path
    local_bin = Path(__file__).resolve().parent.parent.parent / "bin" / "ffmpeg.exe"
    if local_bin.exists():
        return str(local_bin)
    return "ffmpeg"

def get_ffprobe():
    path = shutil.which("ffprobe")
    if path:
        return path
    local_bin = Path(__file__).resolve().parent.parent.parent / "bin" / "ffprobe.exe"
    if local_bin.exists():
        return str(local_bin)
    return "ffprobe"

def get_ffmpeg_path():
    return get_ffmpeg()

def get_ffprobe_path():
    return get_ffprobe()
