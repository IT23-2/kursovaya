# -*- coding: utf-8 -*-
"""Экспериментальное сжатие видео кодеками H.264 и H.265, измерение показателей
и рекомендация способа архивного хранения."""
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import nosql
from config import FFMPEG, FFMPEG_TIMEOUT, OUTPUT_DIR
from models import Experiment, MediaFile, Setting, db

CODECS = {
    "h264": {"name": "H.264 (libx264)", "args": ["-c:v", "libx264"]},
    "h265": {"name": "H.265 (libx265)", "args": ["-c:v", "libx265", "-tag:v", "hvc1", "-x265-params", "log-level=error"]},
}


def ffmpeg_available() -> bool:
    return shutil.which(FFMPEG) is not None or Path(FFMPEG).is_file()


def setting(key, cast=float):
    row = db.session.get(Setting, key)
    return cast(row.value) if row else None


def _run(cmd):
    """Запуск FFmpeg: список аргументов без shell=True исключает внедрение команд."""
    return subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT,
                          encoding="utf-8", errors="replace")


def measure_quality(compressed: Path, original: Path):
    """Средние PSNR (дБ) и SSIM сжатого видео относительно исходного.
    Оба потока приводятся к 8-битному yuv420p и общей шкале времени."""
    graph = ("[0:v]format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS,split=2[a0][a1];"
             "[1:v]format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS,split=2[b0][b1];"
             "[a0][b0]psnr;[a1][b1]ssim")
    r = _run([FFMPEG, "-hide_banner", "-nostats", "-i", str(compressed), "-i", str(original),
              "-lavfi", graph, "-f", "null", "-"])
    psnr = re.search(r"PSNR .*?average:([0-9.]+|inf)", r.stderr)
    ssim = re.search(r"SSIM .*?All:([0-9.]+)", r.stderr)
    psnr_val = None
    if psnr:
        psnr_val = 100.0 if psnr.group(1) == "inf" else float(psnr.group(1))  # inf — кадры идентичны
    return psnr_val, (float(ssim.group(1)) if ssim else None), r.stderr[-600:]


def compress(media: MediaFile, codec: str, user_id: int) -> Experiment:
    """Сжимает файл одним кодеком и сохраняет измеренные показатели."""
    crf = int(setting(f"crf_{codec}"))
    preset = setting("preset", str)
    src = Path(media.file_path)
    out = OUTPUT_DIR / f"{media.id}_{src.stem}_{codec}_crf{crf}.mp4"
    cmd = [FFMPEG, "-hide_banner", "-y", "-i", str(src), *CODECS[codec]["args"], "-preset", preset,
           "-crf", str(crf), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
           "-movflags", "+faststart", str(out)]
    exp = Experiment(media_id=media.id, codec=codec, crf=crf, preset=preset, run_by=user_id, status="error")
    st = src.stat() if src.exists() else None
    try:
        t0 = time.perf_counter()
        r = _run(cmd)
        exp.encode_time_s = round(time.perf_counter() - t0, 2)
        if r.returncode != 0 or not out.exists():
            exp.error_message = (r.stderr.strip().splitlines() or ["FFmpeg завершился с ошибкой"])[-1][:500]
            stderr_tail = r.stderr[-1500:]
        else:
            exp.output_path = str(out)
            exp.output_size_bytes = out.stat().st_size
            exp.savings_pct = round((media.size_bytes - exp.output_size_bytes) / media.size_bytes * 100, 2)
            exp.psnr_db, exp.ssim, quality_log = measure_quality(out, src)
            exp.status = "ok"
            stderr_tail = r.stderr[-800:] + "\n--- quality ---\n" + quality_log
    except FileNotFoundError:
        exp.error_message = "FFmpeg не найден. Установите FFmpeg и добавьте его в PATH."
        stderr_tail = ""
    except subprocess.TimeoutExpired:
        exp.error_message = f"Превышено время ожидания ({FFMPEG_TIMEOUT} с)"
        stderr_tail = ""
    finally:
        if st:  # эксперимент не должен менять дату последнего обращения к исходному файлу
            try:
                os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns))
            except OSError:
                pass
    db.session.add(exp)
    db.session.commit()
    nosql.insert("encode_logs", {"experiment_id": exp.id, "media_id": media.id, "codec": codec,
                                 "command": cmd, "stderr_tail": stderr_tail})
    return exp


def latest_ok(media: MediaFile, codec: str):
    runs = [e for e in media.experiments if e.codec == codec and e.status == "ok"]
    return runs[-1] if runs else None


def recommend(media: MediaFile):
    """Правила выбора способа хранения (раздел 5.3 плана):
    1) вариант допустим, если сжатие без ошибок, PSNR >= Q_min и экономия >= Э_min;
    2) допустимых нет — оставить исходный файл;
    3) допустим один — он;
    4) допустимы оба — H.265, если он экономит больше H.264 на ΔЭ и более п. п., иначе H.264."""
    q_min, s_min, gap = setting("psnr_min"), setting("savings_min"), setting("savings_gap")
    runs = {c: latest_ok(media, c) for c in CODECS}
    if not any(runs.values()):
        return None, "Нет успешных прогонов сжатия"
    reasons, ok = [], {}
    for c, e in runs.items():
        name = CODECS[c]["name"].split()[0]
        if e is None:
            reasons.append(f"{name}: сжатие не выполнено")
        elif e.psnr_db is None or e.psnr_db < q_min:
            reasons.append(f"{name}: качество {e.psnr_db or 0:.1f} дБ < {q_min:g} дБ")
        elif e.savings_pct < s_min:
            reasons.append(f"{name}: экономия {e.savings_pct:.1f} % < {s_min:g} %")
        else:
            ok[c] = e
    if not ok:
        return "keep", "Правило 2 — оставить исходный файл: " + "; ".join(reasons)
    if len(ok) == 1:
        c = next(iter(ok))
        return c, f"Правило 3 — допустим только {CODECS[c]['name'].split()[0]}" + (f" ({'; '.join(reasons)})" if reasons else "")
    diff = round(ok["h265"].savings_pct - ok["h264"].savings_pct, 1) + 0.0  # + 0.0 убирает «-0.0»
    if diff >= gap:
        return "h265", f"Правило 4 — H.265 экономит на {diff:.1f} п. п. больше H.264 (порог {gap:g} п. п.)"
    return "h264", (f"Правило 4 — разница в экономии {diff:.1f} п. п. меньше порога {gap:g} п. п.: "
                    f"H.264 быстрее и совместимее")


def apply_recommendation(media: MediaFile):
    media.recommendation, media.recommendation_note = recommend(media)
    db.session.commit()
    return media.recommendation


def encode_energy_kwh(seconds: float) -> float:
    """Энергозатраты на кодирование: P_ЦП · t / 3 600 000, кВт·ч."""
    return setting("cpu_power_w") * seconds / 3_600_000


def chosen_experiment(media: MediaFile):
    """Прогон, соответствующий рекомендации (для расчёта высвобождаемого объёма)."""
    if media.recommendation in CODECS:
        return latest_ok(media, media.recommendation)
    return None
