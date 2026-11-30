"""Alat pemeriksa pelacak pembicara: membuat video pratinjau yang menampilkan wajah terdeteksi, siapa yang dianggap
sedang bicara, dan bingkai crop 9:16 (kotak kuning) - tanpa merender klip sungguhan.

Contoh (dari folder viralcut-ai, dengan venv aktif):
    python tools/speaker_debug.py "D:\\video\\podcast.mp4" --start 120 --end 180 ^
        --transcript "Projects\\downloads\\transcripts\\podcast_transcript.json" --out debug.mp4

Legenda: kotak HIJAU = pembicara terpilih, kotak ABU = wajah lain (angka = skor gerak mulut),
         kotak KUNING = bingkai 9:16 yang akan dipakai, tulisan 'SUARA'/'hening' = status dari transkrip.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402

from app.core.speaker_tracker import analyze_clip, iter_analysis_frames  # noqa: E402
from app.core.video_inspector import VideoInspector  # noqa: E402


def mmss(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


def main():
    ap = argparse.ArgumentParser(description="Pratinjau pelacak pembicara ViralCut AI")
    ap.add_argument("video")
    ap.add_argument("--start", type=float, default=0.0, help="awal klip (detik)")
    ap.add_argument("--end", type=float, default=None, help="akhir klip (detik); default: 60 detik dari awal")
    ap.add_argument("--transcript", default=None, help="file *_transcript.json (disarankan)")
    ap.add_argument("--sensitivity", default="normal", choices=["rendah", "normal", "tinggi"])
    ap.add_argument("--hold", type=float, default=1.6, help="tahan minimal sebelum pindah (detik)")
    ap.add_argument("--style", default="smooth", choices=["smooth", "cut"])
    ap.add_argument("--out", default="speaker_debug.mp4")
    args = ap.parse_args()

    end = args.end if args.end is not None else args.start + 60.0
    settings = {"speaker_sensitivity": args.sensitivity, "speaker_min_hold": args.hold, "speaker_pan_style": args.style}
    print(f"Menganalisis {mmss(args.start)} - {mmss(end)} ...")
    plan = analyze_clip(args.video, args.start, end, args.transcript, settings,
                        progress=lambda m: print("\r  " + m + "   ", end=""), keep_debug=True)
    print()
    print("Ringkasan:", plan.summary())
    if plan.debug is None:
        print("Tidak ada data debug (mode:", plan.mode, "-", plan.note, ")")
        return
    d = plan.debug
    print(f"Ambang gerak mulut = {d['threshold']:.2f} (derau dasar {d['baseline']:.2f})")
    print("Garis waktu pembicara (posisi = titik tengah bingkai pada video sumber):")
    for seg in plan.segments:
        who = "-" if seg["track"] < 0 else f"wajah #{d['ids'][seg['track']]}"
        print(f"  {mmss(args.start + seg['start'])} - {mmss(args.start + seg['end'])}  {who:10s} x={seg['x'] + plan.crop_w / 2:.0f}")
    if plan.cuts:
        print("Pergantian kamera (cut) di:", ", ".join(mmss(args.start + c) for c in plan.cuts))

    fps, aw, ah, scale = d["fps"], d["aw"], d["ah"], d["scale"]
    writer = cv2.VideoWriter(args.out, cv2.VideoWriter_fourcc(*"mp4v"), fps, (aw, ah))
    for i, frame in enumerate(iter_analysis_frames(args.video, args.start, end - args.start, aw, ah, fps)):
        if i >= d["n"]:
            break
        img = frame.copy()
        t = i / fps
        chosen = d["chosen"][i]
        for k, tr in enumerate(d["tracks"]):
            pos = tr["pos"].get(i)
            if pos is None:
                continue
            cx, cy, fh, fw = pos
            x0, y0, x1, y1 = int(cx - fw / 2), int(cy - fh / 2), int(cx + fw / 2), int(cy + fh / 2)
            color, thick = ((0, 220, 0), 3) if k == chosen else ((170, 170, 170), 1)
            cv2.rectangle(img, (x0, y0), (x1, y1), color, thick)
            cv2.putText(img, f"#{tr['id']} {tr['act'][i]:.1f}", (x0, max(14, y0 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)
        cx0 = int(plan.x_at(t) / scale)
        cv2.rectangle(img, (cx0, 0), (cx0 + int(plan.crop_w / scale), ah - 1), (0, 255, 255), 2)
        cv2.putText(img, f"{mmss(args.start + t)}  {'SUARA' if d['speech'][i] else 'hening'}", (8, 22),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
        writer.write(img)
    writer.release()
    print(f"\nVideo pratinjau: {Path(args.out).resolve()}")


if __name__ == "__main__":
    main()
