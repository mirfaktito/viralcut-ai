import cv2
import numpy as np

from app.utils.cv_support import load_cascade, warn_once_if_unavailable
from app.utils.logger import logger

# Center crop 9:16 yang aman untuk video landscape maupun portrait (sintaks FFmpeg, x/y otomatis di tengah)
DEFAULT_CENTER_CROP = "crop='min(iw,ih*9/16)':'min(ih,iw*16/9)'"


def _even(value: float) -> int:
    value = int(value)
    return value - (value % 2)


class FaceTracker:
    SAMPLE_FRAMES = 12   # jumlah frame yang diperiksa per klip (cukup cepat, tidak membaca seluruh video)

    @staticmethod
    def calculate_smart_crop_filter(video_path: str, target_aspect_ratio: float = 9 / 16,
                                    start_time: float = None, end_time: float = None) -> str:
        """Hitung filter crop 9:16 yang berpusat di wajah.

        Jika start_time/end_time diberikan, wajah hanya dicari di rentang klip tersebut
        (jauh lebih cepat dan lebih akurat dibanding memindai seluruh video sumber).
        """
        try:
            if not warn_once_if_unavailable():
                return DEFAULT_CENTER_CROP
            face_cascade = load_cascade("haarcascade_frontalface_default.xml")
            if face_cascade is None:
                return DEFAULT_CENTER_CROP

            cap = cv2.VideoCapture(str(video_path))
            if not cap.isOpened():
                return DEFAULT_CENTER_CROP

            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            if width <= 0 or height <= 0:
                cap.release()
                return DEFAULT_CENTER_CROP

            # Sumber lebih sempit dari 9:16 (mis. sudah vertikal): potong tinggi, bukan lebar
            if width / height <= target_aspect_ratio:
                cap.release()
                return DEFAULT_CENTER_CROP

            clip_start = max(0.0, start_time or 0.0)
            clip_end = end_time if end_time else (total_frames / fps if total_frames > 0 else clip_start + 10)
            span = max(0.5, clip_end - clip_start)

            x_centers = []
            for i in range(FaceTracker.SAMPLE_FRAMES):
                t = clip_start + span * (i + 0.5) / FaceTracker.SAMPLE_FRAMES
                cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue

                scale = 640.0 / frame.shape[1] if frame.shape[1] > 640 else 1.0
                small = cv2.resize(frame, None, fx=scale, fy=scale) if scale != 1.0 else frame
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                faces = face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5,
                                                      minSize=(max(24, int(40 * scale)), max(24, int(40 * scale))))
                if len(faces) > 0:
                    fx, fy, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                    x_centers.append((fx + fw / 2.0) / scale)
            cap.release()

            crop_w = _even(height * target_aspect_ratio)
            if x_centers:
                face_x = int(np.median(x_centers))
                crop_x = max(0, min(face_x - crop_w // 2, width - crop_w))
            else:
                crop_x = max(0, (width - crop_w) // 2)
            return f"crop={crop_w}:{_even(height)}:{crop_x}:0"

        except Exception as e:
            logger.warning(f"FaceTracker warning: {e}. Menggunakan center crop.")
            return DEFAULT_CENTER_CROP
