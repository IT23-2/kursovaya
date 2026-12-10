# -*- coding: utf-8 -*-
"""Генерация тестового набора видео для эксперимента.

Видео синтезируются тестовыми источниками FFmpeg (testsrc2, mandelbrot, smptehdbars и др.)
с добавлением шума, имитирующего зерно камеры. Набор покрывает ситуации, важные для
проверки системы: мастер-копии в «тяжёлых» форматах, уже сжатые файлы (H.264, H.265),
старую SD-оцифровку, дубликат, версию, «тёмные» данные и повреждённый файл.

Запуск:  python tools/make_test_videos.py <папка_архива>
"""
import os
import shutil
import subprocess
import sys
import time

OUT = sys.argv[1] if len(sys.argv) > 1 else "test_archive"
DUR = "10"  # длительность каждого ролика, с

AUDIO = ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={DUR}"]


def ff(args):
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"] + args
    print(" ".join(cmd[5:])[:150])
    subprocess.run(cmd, check=True)


def main():
    os.makedirs(OUT, exist_ok=True)
    p = lambda name: os.path.join(OUT, name)

    # 1. Мастер-копия эфирного выпуска: ProRes 422 HQ, 1280x720, умеренное движение + зерно
    ff(["-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=25:duration={DUR}", *AUDIO,
        "-vf", "noise=alls=6:allf=t", "-c:v", "prores_ks", "-profile:v", "3",
        "-c:a", "pcm_s16le", "-shortest", p("efir_novosti_2026-03-14_master.mov")])

    # 2. Заставка / титры: статичная таблица SMPTE, MPEG-2 CBR 50 Мбит/с (как XDCAM)
    ff(["-f", "lavfi", "-i", f"smptehdbars=size=1280x720:rate=25:duration={DUR}", *AUDIO,
        "-c:v", "mpeg2video", "-b:v", "50M", "-minrate", "50M", "-maxrate", "50M", "-bufsize", "17M", "-g", "12",
        "-pix_fmt", "yuv420p", "-c:a", "mp2", "-b:a", "256k", "-shortest", p("zastavka_titry.mpg")])

    # 3. Спортивный сюжет: сложная динамичная картинка, H.264 20 Мбит/с (камерный битрейт)
    ff(["-f", "lavfi", "-i", f"mandelbrot=size=1280x720:rate=25", *AUDIO, "-t", DUR,
        "-vf", "noise=alls=8:allf=t,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", "20M", "-maxrate", "20M", "-bufsize", "20M", "-c:a", "aac", "-b:a", "192k",
        "-shortest", p("sport_match_highlights.mp4")])

    # 4. Репортаж со смартфона: H.264 8 Мбит/с
    ff(["-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=25:duration={DUR}", *AUDIO,
        "-vf", "hue=h=90,noise=alls=4:allf=t,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", "8M", "-maxrate", "8M", "-bufsize", "8M", "-c:a", "aac", "-b:a", "128k",
        "-shortest", p("reportazh_smartfon.mp4")])

    # 5. Интервью, уже сжатое в H.265 (CRF 24)
    ff(["-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=25:duration={DUR}", *AUDIO,
        "-vf", "hue=h=300:s=0.6,noise=alls=5:allf=t,format=yuv420p", "-c:v", "libx265", "-preset", "fast", "-crf", "24",
        "-x265-params", "log-level=error", "-tag:v", "hvc1", "-c:a", "aac", "-b:a", "128k",
        "-shortest", p("intervyu_hevc.mp4")])

    # 6. Оцифровка архива 1998 г.: SD 720x576, MPEG-4 Part 2 (AVI), сильное зерно
    ff(["-f", "lavfi", "-i", f"testsrc=size=720x576:rate=25:duration={DUR}", *AUDIO,
        "-vf", "noise=alls=14:allf=t+u,format=yuv420p", "-c:v", "mpeg4", "-q:v", "3",
        "-c:a", "libmp3lame", "-b:a", "192k", "-shortest", p("arhiv_1998_ocifrovka.avi")])

    # 7. Точная копия файла 4 под другим именем — дубликат
    shutil.copy2(p("reportazh_smartfon.mp4"), p("reportazh_smartfon_kopiya.mp4"))

    # 8. Версия спортивного сюжета: укороченная до 8 с и перекодированная — «_v2»
    ff(["-i", p("sport_match_highlights.mp4"), "-t", "8", "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", "20M", "-maxrate", "20M", "-bufsize", "20M", "-c:a", "copy", p("sport_match_highlights_v2.mp4")])

    # 9. Промо-ролик 2019 г., к которому давно не обращались («тёмные» данные)
    ff(["-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=25:duration={DUR}", *AUDIO,
        "-vf", "hue=h=200:s=1.4,noise=alls=5:allf=t,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", "10M", "-maxrate", "10M", "-bufsize", "10M", "-c:a", "aac", "-b:a", "128k",
        "-shortest", p("promo_letnyaya_kampaniya_2019.mp4")])
    old = time.time() - 2 * 365 * 86400  # два года назад
    os.utime(p("promo_letnyaya_kampaniya_2019.mp4"), (old, old))

    # 10. Повреждённый файл: ролик, у которого затёрт заголовок (первые 64 КБ) и отрезан конец —
    #     имитация сбоя при копировании; FFprobe не может его прочитать
    ff(["-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=25:duration={DUR}", "-c:v", "libx264",
        "-preset", "veryfast", "-b:v", "6M", os.path.join(OUT, "_tmp_full.mp4")])
    data = bytearray(open(os.path.join(OUT, "_tmp_full.mp4"), "rb").read())
    data[:65536] = bytes(65536)
    open(p("povrezhdennyi_fail.mp4"), "wb").write(bytes(data[: int(len(data) * 0.6)]))
    os.remove(os.path.join(OUT, "_tmp_full.mp4"))

    for f in sorted(os.listdir(OUT)):
        print(f"{f:45s} {os.path.getsize(os.path.join(OUT, f)) / 1e6:8.2f} МБ")


if __name__ == "__main__":
    main()
