import json
import subprocess
from app.utils.path_manager import get_ffprobe
from app.utils.logger import logger

class VideoInspector:
    @staticmethod
    def inspect(file_path: str) -> dict:
        ffprobe = get_ffprobe()
        cmd = [
            ffprobe, "-v", "quiet",
            "-print_format", "json",
            "-show_format", "-show_streams",
            file_path
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            logger.error(f"FFprobe error: {res.stderr}")
            raise RuntimeError(f"Gagal memeriksa video: {res.stderr}")
        
        data = json.loads(res.stdout)
        duration = float(data.get("format", {}).get("duration", 0))
        width = 0
        height = 0
        
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video":
                width = int(stream.get("width", 0))
                height = int(stream.get("height", 0))
                break
                
        return {"duration": duration, "width": width, "height": height}
