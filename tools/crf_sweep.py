# -*- coding: utf-8 -*-
"""Дополнительный эксперимент: зависимость «экономия объёма — качество» от параметра CRF.

Для нескольких файлов архива выполняется сжатие H.264 (CRF 20, 23, 26) и H.265 (CRF 22, 25, 28),
измеряются экономия, время, PSNR и SSIM. База данных приложения не изменяется.

Запуск:  python tools/crf_sweep.py <каталог_архива>"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from compression import CODECS, measure_quality, _run  # noqa: E402
from config import FFMPEG  # noqa: E402

FILES = ["efir_novosti_2026-03-14_master.mov", "arhiv_1998_ocifrovka.avi",
         "sport_match_highlights.mp4", "reportazh_smartfon.mp4"]
GRID = {"h264": [20, 23, 26], "h265": [22, 25, 28]}


def main(root):
    out, tmp = [], Path(tempfile.mkdtemp())
    for name in FILES:
        src = Path(root) / name
        size = src.stat().st_size
        for codec, crfs in GRID.items():
            for crf in crfs:
                dst = tmp / f"{src.stem}_{codec}_{crf}.mp4"
                cmd = [FFMPEG, "-hide_banner", "-y", "-i", str(src), *CODECS[codec]["args"], "-preset", "medium",
                       "-crf", str(crf), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", str(dst)]
                t0 = time.perf_counter()
                _run(cmd)
                t = time.perf_counter() - t0
                psnr, ssim, _ = measure_quality(dst, src)
                row = {"file": name, "codec": codec, "crf": crf, "src_bytes": size, "out_bytes": dst.stat().st_size,
                       "savings_pct": round((size - dst.stat().st_size) / size * 100, 2), "time_s": round(t, 2),
                       "psnr": psnr, "ssim": ssim}
                out.append(row)
                print(row, flush=True)
                dst.unlink()
    res = Path(__file__).resolve().parent.parent / "results" / "crf_sweep.json"
    res.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "test_archive")
