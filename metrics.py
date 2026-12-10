# -*- coding: utf-8 -*-
"""Метрики экологичности данных медиаархива, стоимость и энергопотребление хранения,
интегральный индекс, рекомендации и прогноз эффекта."""
from collections import Counter, defaultdict
from datetime import datetime

import inventory
from compression import chosen_experiment, encode_energy_kwh, setting
from models import MetricSnapshot, db

GIB = 1024 ** 3   # ГБ в тарифах облачных хранилищ: 1 ГБ = 2^30 байт
TB = 10 ** 12     # ТБ в паспортах дисков: 1 ТБ = 10^12 байт


def cost_rub_month(nbytes: float) -> float:
    """C = V_ГБ · k · c — стоимость хранения в месяц, руб."""
    return nbytes / GIB * setting("copies") * setting("cost_gb_month")


def energy_per_tb_year() -> float:
    """e = P_д · 8760 / 1000 / C_д — кВт·ч на 1 ТБ в год."""
    return setting("disk_power_w") * 8760 / 1000 / setting("disk_capacity_tb")


def energy_kwh_year(nbytes: float) -> float:
    """E = V_ТБ · k · e · PUE — энергопотребление хранения, кВт·ч в год."""
    return nbytes / TB * setting("copies") * energy_per_tb_year() * setting("pue")


def weights():
    return {"opt": setting("w_opt"), "red": setting("w_red"), "act": setting("w_act"), "qual": setting("w_qual")}


def index_value(s: dict, w: dict) -> float:
    """I = 100 · Σ w_j · s_j"""
    return 100 * sum(w[k] * s[k] for k in w)


def compute() -> dict:
    """Полный расчёт. Каждый файл относится только к одной группе «лишнего» объёма
    в порядке: дубликат → неактуальный («тёмный» или с истёкшим сроком) → неоптимально закодированный."""
    files = inventory.stored_files()
    n = len(files)
    V = sum(f.size_bytes for f in files)
    r = {"files_count": n, "total_bytes": V, "calculated_at": datetime.now()}

    # --- объёмные метрики ---
    agg = defaultdict(lambda: defaultdict(int))
    for f in files:
        agg["extension"][f.extension or "—"] += f.size_bytes
        agg["codec"][f.video_codec or "не определён"] += f.size_bytes
        agg["category"][f.category.name if f.category else "без категории"] += f.size_bytes
        agg["owner"][f.owner or "не указан"] += f.size_bytes
    r["distribution"] = {k: dict(sorted(v.items(), key=lambda x: -x[1])) for k, v in agg.items()}
    ages = [(datetime.now() - f.fs_modified_at).days for f in files if f.fs_modified_at]
    r["age_avg_days"] = sum(ages) / len(ages) if ages else 0
    r["age_max_days"] = max(ages) if ages else 0

    # --- избыточность ---
    dups = inventory.find_duplicates(files)
    dup_ids = {c.id for g in dups for c in g["copies"]}
    V_dup = sum(g["redundant_bytes"] for g in dups)
    versions = inventory.find_versions(files)
    V_ver = sum(g["older_bytes"] for g in versions)

    # --- актуальность ---
    dark = inventory.find_dark(int(setting("dark_days")), files)
    expired = inventory.find_expired(files)
    inact_ids = ({f.id for f in dark} | {f.id for f in expired}) - dup_ids
    by_id = {f.id: f for f in files}
    V_inact = sum(by_id[i].size_bytes for i in inact_ids)

    # --- качество ---
    issues = {f.id: inventory.quality_issues(f) for f in files}
    problem_ids = {i for i, lst in issues.items() if lst}
    issue_counter = Counter(x for lst in issues.values() for x in lst)

    # --- оптимальность кодирования (по протестированным файлам) ---
    opt_rows, V_save, tested = [], 0, 0
    for f in files:
        if f.recommendation:
            tested += 1
        e = chosen_experiment(f)
        if e and f.id not in dup_ids and f.id not in inact_ids:
            saved = max(f.size_bytes - e.output_size_bytes, 0)
            V_save += saved
            opt_rows.append((f, e, saved))
    compressible = [(f, e) for f, e, _ in opt_rows]
    K_comp = (sum(e.output_size_bytes for _, e in compressible) / sum(f.size_bytes for f, _ in compressible)
              if compressible else None)

    share = lambda x: x / V if V else 0.0
    s = {"opt": 1 - share(V_save), "red": 1 - share(V_dup), "act": 1 - share(V_inact),
         "qual": 1 - (len(problem_ids) / n if n else 0)}
    s = {k: max(0.0, min(1.0, v)) for k, v in s.items()}
    w = weights()
    I = index_value(s, w)
    I_equal = index_value(s, {k: 0.25 for k in s})

    r.update({
        "duplicates": dups, "duplicate_bytes": V_dup, "K_dup": share(V_dup),
        "versions": versions, "version_bytes": V_ver, "K_ver": share(V_ver),
        "dark": dark, "dark_bytes": sum(f.size_bytes for f in dark), "K_dark": share(sum(f.size_bytes for f in dark)),
        "expired": expired, "expired_bytes": sum(f.size_bytes for f in expired),
        "K_exp": share(sum(f.size_bytes for f in expired)),
        "inactive_bytes": V_inact,
        "issues": issues, "issue_counter": dict(issue_counter), "problem_count": len(problem_ids),
        "quality_issue_share": len(problem_ids) / n if n else 0,
        "share_empty": sum(1 for lst in issues.values() if any(x.startswith(("не указан", "нет описания")) for x in lst)) / n if n else 0,
        "share_invalid": sum(1 for f in files if not f.is_valid) / n if n else 0,
        "share_anomaly": sum(1 for lst in issues.values() if any(x in ("нулевой объём", "нет разрешения кадра") or x.startswith("битрейт") for x in lst)) / n if n else 0,
        "opt_rows": opt_rows, "potential_savings_bytes": V_save, "K_comp": K_comp, "tested_count": tested,
        "s": s, "weights": w, "eco_index": I, "eco_index_equal": I_equal,
        "cost_month": cost_rub_month(V), "energy_year": energy_kwh_year(V), "e_tb_year": energy_per_tb_year(),
    })
    waste = V_dup + V_inact + V_save
    r["waste_bytes"] = waste
    r["waste_share"] = share(waste)
    r["waste_cost_month"] = cost_rub_month(waste)
    r["waste_energy_year"] = energy_kwh_year(waste)
    r["recommendations"] = build_recommendations(r)
    r["forecast"] = forecast(r)
    return r


def build_recommendations(r: dict) -> list:
    """Перечень мер с высвобождаемым объёмом, экономией стоимости и энергии."""
    recs = []

    def add(title, nbytes, detail):
        if nbytes > 0:
            recs.append({"title": title, "bytes": nbytes, "detail": detail,
                         "cost": cost_rub_month(nbytes), "energy": energy_kwh_year(nbytes)})

    add("Удалить подтверждённые дубликаты", r["duplicate_bytes"],
        f"{sum(len(g['copies']) for g in r['duplicates'])} файл(ов)-копий в {len(r['duplicates'])} группах")
    add("Перекодировать файлы по рекомендациям H.264 / H.265", r["potential_savings_bytes"],
        f"{len(r['opt_rows'])} файл(ов); энергозатраты на перекодирование "
        f"{sum(encode_energy_kwh(e.encode_time_s) for _, e, _ in r['opt_rows']):.4f} кВт·ч")
    add("Перевести неактуальные данные в архив / холодное хранение", r["inactive_bytes"],
        f"«тёмных» файлов: {len(r['dark'])}, с истёкшим сроком хранения: {len(r['expired'])}")
    if r["problem_count"]:
        recs.append({"title": "Заполнить метаданные и исключить повреждённые файлы", "bytes": 0,
                     "detail": f"записей с проблемами качества: {r['problem_count']}", "cost": 0, "energy": 0})
    add("Удалить устаревшие версии (после проверки)", r["version_bytes"],
        f"групп версий: {len(r['versions'])}; в индекс не входит, показывается справочно")
    return recs


def forecast(r: dict) -> dict:
    """Прогноз после применения первых трёх мер: дубликаты удалены, файлы перекодированы,
    неактуальные данные выведены из оперативного хранилища; качество данных не меняется."""
    V_new = r["total_bytes"] - r["waste_bytes"]
    s_new = {"opt": 1.0, "red": 1.0, "act": 1.0, "qual": r["s"]["qual"]}
    return {"total_bytes": V_new, "s": s_new, "eco_index": index_value(s_new, r["weights"]),
            "cost_month": cost_rub_month(V_new), "energy_year": energy_kwh_year(V_new),
            "saved_pct": (r["waste_bytes"] / r["total_bytes"] * 100) if r["total_bytes"] else 0}


def save_snapshot(r: dict, user_id: int) -> MetricSnapshot:
    snap = MetricSnapshot(
        created_by=user_id, files_count=r["files_count"], total_bytes=r["total_bytes"],
        duplicate_bytes=r["duplicate_bytes"], dark_bytes=r["dark_bytes"], expired_bytes=r["expired_bytes"],
        potential_savings_bytes=r["potential_savings_bytes"], quality_issue_share=r["quality_issue_share"],
        s_opt=r["s"]["opt"], s_red=r["s"]["red"], s_act=r["s"]["act"], s_qual=r["s"]["qual"],
        eco_index=round(r["eco_index"], 2), cost_month_rub=round(r["cost_month"], 4),
        energy_kwh_year=round(r["energy_year"], 6))
    db.session.add(snap)
    db.session.commit()
    return snap


def experiment_table(files):
    """Строки для таблицы сравнения кодеков."""
    from compression import CODECS, latest_ok
    rows = []
    for f in files:
        runs = {c: latest_ok(f, c) for c in CODECS}
        if any(runs.values()):
            rows.append({"file": f, "runs": runs})
    return rows
