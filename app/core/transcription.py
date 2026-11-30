import json
import subprocess
import sys
import threading
import time
from pathlib import Path
import numpy as np
from PySide6.QtCore import QThread, Signal
from app.utils.logger import logger
from app.utils.path_manager import get_ffmpeg
from app.utils.settings_manager import SettingsManager
from app.core import whisper_info as wi


def decode_audio_ffmpeg(video_path: str, sr: int = 16000) -> np.ndarray:
    """Decode audio ke float32 mono 16 kHz via ffmpeg.

    Menggantikan decode_audio bawaan faster-whisper (memakai library `av`) yang
    error 'open() got an unexpected keyword argument metadata_errors' pada
    versi PyAV tertentu.
    """
    cmd = [get_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error",
           "-i", str(video_path), "-vn", "-ac", "1", "-ar", str(sr),
           "-f", "f32le", "-"]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(cmd, capture_output=True, creationflags=flags)
    except FileNotFoundError:
        raise RuntimeError("ffmpeg tidak ditemukan. Pasang: winget install --id=Gyan.FFmpeg -e "
                           "(lalu buka ulang VS Code/terminal).")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "ignore").strip()[-500:]
        raise RuntimeError(f"ffmpeg gagal membaca audio: {err}")
    audio = np.frombuffer(proc.stdout, dtype=np.float32)
    if audio.size == 0:
        raise RuntimeError("Video tidak memiliki audio / audio kosong.")
    return audio

class Cancelled(Exception):
    pass


class TranscriptionWorkerThread(QThread):
    progress_signal = Signal(str)          # baris status singkat (label utama)
    detail_signal = Signal(str)            # blok info detail di bawah bilah loading
    finished_signal = Signal(bool, str)

    STAGES = 3                             # 1 siapkan model, 2 baca audio, 3 transkripsi

    def __init__(self, video_path: str, model_size: str, language: str, output_json_path: str):
        super().__init__()
        self.video_path = video_path
        self.model_size = model_size
        self.language = language
        self.output_json_path = output_json_path
        self._cancel = False
        self._detail_fn = lambda: ""

    def request_cancel(self):
        self._cancel = True

    @staticmethod
    def _endpoints():
        custom = str(SettingsManager.get("whisper_hf_endpoint", "") or "").strip().rstrip("/")
        from app.core.model_download import DEFAULT_ENDPOINTS
        return ([custom] if custom else []) + [e for e in DEFAULT_ENDPOINTS if e != custom]

    def _check(self):
        if self._cancel:
            raise Cancelled()

    # ------------------------------------------------------------------ tampilan detail (diperbarui tiap detik)
    def _heartbeat(self, stop: threading.Event):
        while not stop.wait(1.0):
            try:
                self.detail_signal.emit(self._detail_fn())
            except Exception:
                pass

    def _prepare_model(self, device: dict):
        """Pakai model lokal / cache HuggingFace bila ada; kalau belum, unduh dengan pengunduh sendiri (progres nyata)."""
        from faster_whisper import WhisperModel
        from app.core import model_download as md
        size = self.model_size
        path_or_size = size
        if wi.has_local_model(size):
            path_or_size = str(wi.local_model_dir(size))
        elif not wi.is_cached(size):
            dest = wi.local_model_dir(size)
            repo = wi.repo_id(size)
            need_guess = wi.MODEL_MB.get(size, wi.MODEL_MB.get(wi.family(size), 500)) * 1024 * 1024
            t_start = time.monotonic()
            st = {"got": 0, "need": need_guess, "speed": 0.0, "endpoint": "", "file": "", "note": "", "t": time.monotonic(),
                  "got_t": time.monotonic(), "last_got": 0}

            def on_progress(d: dict):
                if d["got"] > st["last_got"]:
                    st["got_t"] = time.monotonic()
                    st["last_got"] = d["got"]
                st.update({k: d[k] for k in ("got", "speed", "endpoint", "file", "note")})
                if d["need"]:
                    st["need"] = d["need"]

            def detail():
                idle = time.monotonic() - st["got_t"]
                note = st["note"] or f"Berkas: {st['file'] or '-'}  •  Sumber: {st['endpoint'] or '-'}"
                note += f"\nBerjalan: {wi.format_hms(time.monotonic() - t_start)}. Folder tujuan: {dest}"
                if idle > 20 and not st["note"]:
                    note += f"\n⚠️ Tidak ada data masuk selama {wi.format_hms(idle)}; akan diulang otomatis dari byte terakhir."
                return wi.build_detail(1, self.STAGES, "Mengunduh model (hanya sekali)", size, device["label"],
                                       download={"got": st["got"], "need": st["need"], "speed": st["speed"]}, note=note)
            self._detail_fn = detail
            self.progress_signal.emit(f"Mengunduh model Whisper '{size}' (sekali saja)...")
            try:
                md.download_repo(repo, dest, on_progress, lambda: self._cancel,
                                 endpoints=self._endpoints())
            except md.Cancelled:
                raise Cancelled()
            except md.DownloadError as e:
                raise RuntimeError(
                    f"Gagal mengunduh model '{size}'.\n{e}\n\nCara manual: unduh semua berkas dari "
                    f"https://huggingface.co/{repo}/tree/main lalu taruh di folder:\n{dest}\n(minimal model.bin, config.json, "
                    "tokenizer.json, vocabulary.*), kemudian jalankan transkripsi lagi.")
            path_or_size = str(dest)

        self._detail_fn = lambda: wi.build_detail(1, self.STAGES, "Memuat model ke memori", size, device["label"],
                                                  note="Model besar bisa butuh 10-60 detik untuk dimuat.")
        self.progress_signal.emit(f"Memuat model Whisper '{size}' ({device['label']})...")
        kwargs = {"device": device["device"], "compute_type": device["compute_type"]}
        if device["device"] == "cpu":
            kwargs["cpu_threads"] = device.get("threads", 4)
        return WhisperModel(path_or_size, **kwargs)

    def _transcribe(self, model, audio, device: dict, settings: dict):
        total = len(audio) / 16000.0
        tracker = wi.SpeedTracker(total)
        fam = wi.family(self.model_size)
        beam = int(settings.get("whisper_beam_size", 1 if (device["device"] == "cpu" and fam in wi.HEAVY_CPU) else 5))
        use_vad = bool(settings.get("whisper_vad", True))
        threads = device.get("threads", 8)
        est = wi.estimate_seconds(self.model_size, device["device"], total, threads)
        note = wi.advice(self.model_size, device["device"], total, threads)
        mode = f"beam={beam}" + (", VAD aktif (hening dilewati)" if use_vad else "")
        self._detail_fn = lambda: wi.build_detail(3, self.STAGES, "Mentranskripsi audio", self.model_size, device["label"],
                                                  total, tracker, est, (note + "\n" if note else "") + f"Pengaturan: {mode}")
        self.progress_signal.emit("Mentranskripsi audio...")
        # word_timestamps=True -> waktu tiap kata, dibutuhkan untuk subtitle dinamis per kata
        segments, info = model.transcribe(
            audio,
            language=None if self.language == "auto" else self.language,
            word_timestamps=True,
            beam_size=beam,
            vad_filter=use_vad,
            vad_parameters={"min_silence_duration_ms": 500} if use_vad else None,
            condition_on_previous_text=False,       # mencegah Whisper terjebak mengulang kalimat yang sama berjam-jam
        )
        result = []
        for seg in segments:
            self._check()
            words_list = [{"word": w.word, "start": w.start, "end": w.end} for w in (getattr(seg, "words", None) or [])]
            tracker.update(seg.end, len(words_list))
            self.progress_signal.emit(f"Mentranskripsi audio... {tracker.percent:.0f}%")
            result.append({"id": seg.id, "start": seg.start, "end": seg.end, "text": seg.text.strip(), "words": words_list})
        return result, info

    def run(self):
        stop = threading.Event()
        hb = threading.Thread(target=self._heartbeat, args=(stop,), daemon=True)
        hb.start()
        try:
            settings = SettingsManager.load_settings()
            self.progress_signal.emit("Memeriksa perangkat (CPU/GPU)...")
            device = wi.choose_device(self.model_size, str(settings.get("whisper_device", "auto")))
            self._detail_fn = lambda: wi.build_detail(1, self.STAGES, "Menyiapkan", self.model_size, device["label"])
            logger.info(f"Whisper: model={self.model_size} perangkat={device['label']}")

            model = self._prepare_model(device)
            self._check()

            self._detail_fn = lambda: wi.build_detail(2, self.STAGES, "Membaca audio dari video (FFmpeg)", self.model_size,
                                                      device["label"])
            self.progress_signal.emit("Membaca audio dari video...")
            audio = decode_audio_ffmpeg(self.video_path)
            self._check()

            try:
                result_segments, info = self._transcribe(model, audio, device, settings)
            except Cancelled:
                raise
            except Exception as e:
                if device["device"] != "cuda":
                    raise
                # GPU gagal (umumnya DLL CUDA belum terpasang): ulangi di CPU dengan pesan yang jelas
                logger.warning(f"Whisper GPU gagal ({e}); mengulang di CPU.")
                device = wi.choose_device(self.model_size, "cpu")
                self.progress_signal.emit("GPU tidak bisa dipakai, beralih ke CPU...")
                model = self._prepare_model(device)
                result_segments, info = self._transcribe(model, audio, device, settings)

            data_to_save = {"language": info.language, "word_timestamps": True, "segments": result_segments}
            Path(self.output_json_path).parent.mkdir(parents=True, exist_ok=True)
            with open(self.output_json_path, "w", encoding="utf-8") as f:
                json.dump(data_to_save, f, ensure_ascii=False, indent=2)
            self.finished_signal.emit(True, self.output_json_path)
        except Cancelled:
            self.finished_signal.emit(False, "Dibatalkan oleh pengguna.")
        except Exception as e:
            logger.error(f"Transcription Worker Error: {e}")
            self.finished_signal.emit(False, str(e))
        finally:
            stop.set()
