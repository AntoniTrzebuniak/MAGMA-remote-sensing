from __future__ import annotations

import argparse
import logging
from pathlib import Path

import pandas as pd
from PIL import Image, ImageDraw

COREG_DIR = Path(__file__).resolve().parent
SHIFTS_CSV = COREG_DIR / "shifts.csv"
PLOTS_DIR = COREG_DIR / "plots"
REPORT_MD = COREG_DIR / "report.md"
METADATA_CSV = COREG_DIR / "enmap_metadata_summary.csv"


def numeric_stats(frame: pd.DataFrame, column: str) -> dict[str, float]:
    values = pd.to_numeric(frame[column], errors="coerce").dropna()
    if values.empty:
        return {name: float("nan") for name in ("median", "mean", "std", "min", "max")}
    return {
        "median": float(values.median()),
        "mean": float(values.mean()),
        "std": float(values.std()),
        "min": float(values.min()),
        "max": float(values.max()),
    }


def pil_hist(values: pd.Series, title: str, output: Path) -> None:
    values = pd.to_numeric(values, errors="coerce").dropna()
    image = Image.new("RGB", (900, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.text((20, 10), title, fill="black")
    if values.empty:
        image.save(output)
        return
    minimum, maximum = float(values.min()), float(values.max())
    if maximum == minimum:
        maximum = minimum + 1.0
    counts, edges = __import__("numpy").histogram(values, bins=30, range=(minimum, maximum))
    left, top, right, bottom = 60, 40, 880, 350
    max_count = max(int(counts.max()), 1)
    draw.line((left, bottom, right, bottom), fill="black")
    draw.line((left, top, left, bottom), fill="black")
    bar_width = (right - left) / len(counts)
    for index, count in enumerate(counts):
        x0 = left + index * bar_width
        h = (count / max_count) * (bottom - top)
        draw.rectangle((x0, bottom - h, x0 + bar_width - 1, bottom), fill="#4C78A8")
    image.save(output)


def pil_scatter(frame: pd.DataFrame, output: Path) -> None:
    dx = pd.to_numeric(frame["dx_m"], errors="coerce").to_numpy()
    dy = pd.to_numeric(frame["dy_m"], errors="coerce").to_numpy()
    status = frame["status"].fillna("").to_numpy()
    image = Image.new("RGB", (700, 700), "white")
    draw = ImageDraw.Draw(image)
    draw.text((20, 10), "dx_m / dy_m", fill="black")
    finite = __import__("numpy").isfinite(dx) & __import__("numpy").isfinite(dy)
    dx, dy, status = dx[finite], dy[finite], status[finite]
    if dx.size:
        minimum = min(float(dx.min()), float(dy.min()), -30.0)
        maximum = max(float(dx.max()), float(dy.max()), 30.0)
        if maximum == minimum:
            maximum = minimum + 1.0
        def point(value_x: float, value_y: float) -> tuple[int, int]:
            px = int(60 + (value_x - minimum) / (maximum - minimum) * 580)
            py = int(620 - (value_y - minimum) / (maximum - minimum) * 580)
            return px, py
        cx, cy = point(0.0, 0.0)
        draw.line((60, cy, 640, cy), fill="#BBBBBB")
        draw.line((cx, 40, cx, 620), fill="#BBBBBB")
        for value_x, value_y, state in zip(dx, dy, status):
            px, py = point(float(value_x), float(value_y))
            color = "#54A24B" if state == "ok" else "#E45756"
            draw.ellipse((px - 4, py - 4, px + 4, py + 4), fill=color)
    image.save(output)


def pil_status(frame: pd.DataFrame, output: Path) -> None:
    status = frame["status"].fillna("nieznany").value_counts()
    image = Image.new("RGB", (700, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.text((20, 10), "Status koregistracji", fill="black")
    if status.empty:
        draw.text((80, 80), "Brak wyników", fill="black")
        image.save(output)
        return
    left, top, bottom = 80, 40, 330
    max_count = max(int(status.max()), 1)
    colors = ["#54A24B", "#E45756"]
    bar_width = 180
    for index, (label, count) in enumerate(status.items()):
        x = left + index * 220
        height = 250 * int(count) / max_count
        draw.rectangle((x, bottom - height, x + bar_width, bottom), fill=colors[index % len(colors)])
        draw.text((x, bottom + 10), f"{label}: {int(count)}", fill="black")
    image.save(output)


def generate_report(shifts_csv: Path = SHIFTS_CSV) -> Path:
    if not shifts_csv.exists():
        raise FileNotFoundError(f"Missing shifts table: {shifts_csv}")
    frame = pd.read_csv(shifts_csv)
    successful = frame[frame["status"] == "ok"].copy()
    PLOTS_DIR.mkdir(parents=True, exist_ok=True)

    pil_hist(successful["dx_m"], "Histogram dx_m [m] (status=ok)", PLOTS_DIR / "shift_dx_histogram.png")
    pil_hist(successful["dy_m"], "Histogram dy_m [m] (status=ok)", PLOTS_DIR / "shift_dy_histogram.png")
    pil_scatter(successful, PLOTS_DIR / "shift_scatter.png")
    pil_status(frame, PLOTS_DIR / "status_summary.png")

    dx = numeric_stats(successful, "dx_m")
    dy = numeric_stats(successful, "dy_m")
    failed = frame[frame["status"] == "porażka"]
    night_sensor = frame["sensor"] == "EnMAP-night"
    method = frame["metoda"].fillna("").astype(str)
    swir_method = method.str.contains(r"SWIR|1600\s*nm|2200\s*nm", case=False, regex=True)
    groups = [
        ("Landsat nocny", frame[frame["sensor"] == "Landsat-night"]),
        ("EnMAP dzienny", frame[frame["sensor"] == "EnMAP-day"]),
        ("EnMAP nocny SWIR", frame[night_sensor & swir_method]),
        ("EnMAP nocny VNIR", frame[
            night_sensor & method.str.contains("VNIR", case=False)
        ]),
    ]
    local_path = COREG_DIR / "local_check.csv"
    local_text = "Brak wykonanych testów lokalnych."
    if local_path.exists():
        local = pd.read_csv(local_path)
        spreads = pd.to_numeric(local["spread_px"], errors="coerce").dropna()
        if not spreads.empty:
            within_tolerance = int((spreads < 0.5).sum())
            local_text = (
                f"Wykonano test dla {len(local)} scen w {pd.to_numeric(local['n_windows'], errors='coerce').sum():.0f} oknach "
                f"(mediana rozstępu: {spreads.median():.3f} px, maks.: {spreads.max():.3f} px; "
                f"{within_tolerance}/{len(spreads)} scen poniżej 0.5 px)."
            )

    metadata_text = "Brak enmap_metadata_summary.csv."
    if METADATA_CSV.exists():
        metadata = pd.read_csv(METADATA_CSV)
        metadata_products = int(metadata["product_id"].nunique())
        errors = metadata["error"].astype("string").fillna("")
        fields = metadata["field"].astype("string").fillna("")
        metadata_errors = int(errors.ne("").sum())
        field_counts = metadata.loc[fields.ne(""), "field"].value_counts()
        accuracy_fields = [
            f"{row.field}={row.value}"
            for row in metadata[fields.str.contains("accuracy", case=False)]
            .drop_duplicates(["field", "value"])
            .itertuples()
        ]
        metadata_text = (
            f"Podsumowano XML dla {metadata_products} nocnych produktów L1C; "
            f"{metadata_errors} rekordów błędu/braku XML. "
            f"Pola geometryczne: {', '.join(f'{name} ({count})' for name, count in field_counts.items()) or 'brak'}."
        )
        if accuracy_fields:
            metadata_text += " Przykładowe deklaracje dokładności: " + "; ".join(accuracy_fields[:8]) + "."

    lines = [
        "# Raport koregistracji",
        "",
        "## Podsumowanie",
        "",
        f"- Liczba scen: **{len(frame)}**",
        f"- Sukcesy: **{int((frame['status'] == 'ok').sum())}**",
        f"- Porażki: **{len(failed)}**",
        # ZMIANA: sceny Landsata z korektą systematyczną (mediana udanych scen albo 0 m dla L1TP).
        f"- Korekta systematyczna: **{int((frame['status'] == 'systematyczna').sum())}**",
        "",
        "| Zbiór | Liczba | OK | Systematyczna | Porażka |",
        "|---|---:|---:|---:|---:|",
    ]
    for label, subset in groups:
        lines.append(
            f"| {label} | {len(subset)} | {int((subset['status'] == 'ok').sum())} "
            f"| {int((subset['status'] == 'systematyczna').sum())} "
            f"| {int((subset['status'] == 'porażka').sum())} |"
        )
    lines += [
        "",
        "## Rozkład przesunięć (wyłącznie status=ok)",
        "",
        "| Zbiór | n | mediana dx [m] | średnia dx [m] | std dx [m] | mediana dy [m] | średnia dy [m] | std dy [m] |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, subset in groups:
        valid = subset[subset["status"] == "ok"]
        group_dx = numeric_stats(valid, "dx_m")
        group_dy = numeric_stats(valid, "dy_m")
        lines.append(
            f"| {label} | {len(valid)} | {group_dx['median']:.3f} | {group_dx['mean']:.3f} "
            f"| {group_dx['std']:.3f} | {group_dy['median']:.3f} | {group_dy['mean']:.3f} "
            f"| {group_dy['std']:.3f} |"
        )
    lines += [
        "",
        "",
        "| Oś | mediana [m] | średnia [m] | std [m] | min [m] | max [m] |",
        "|---|---:|---:|---:|---:|---:|",
        f"| dx | {dx['median']:.3f} | {dx['mean']:.3f} | {dx['std']:.3f} | {dx['min']:.3f} | {dx['max']:.3f} |",
        f"| dy | {dy['median']:.3f} | {dy['mean']:.3f} | {dy['std']:.3f} | {dy['min']:.3f} | {dy['max']:.3f} |",
        "",
        "## Wyniki testu lokalnego",
        "",
        local_text,
        "",
        "## Porażki i przyczyny",
        "",
    ]
    if failed.empty:
        lines.append("Brak zarejestrowanych porażek.")
    else:
        for reason, count in failed["uwagi"].fillna("brak opisu").value_counts().head(20).items():
            lines.append(f"- {reason}: **{count}**")

    enmap = frame[frame["sensor"].fillna("").str.startswith("EnMAP")]
    enmap_day = frame[frame["sensor"] == "EnMAP-day"]
    enmap_night = frame[frame["sensor"] == "EnMAP-night"]
    night_failures = enmap_night[enmap_night["status"] == "porażka"]
    night_reasons = night_failures["uwagi"].fillna("brak opisu").value_counts()
    night_reason_text = "; ".join(
        f"{reason} ({count})" for reason, count in night_reasons.items()
    ) or "brak porażek"
    lines += [
        "",
        "## Metadane geometrii EnMAP",
        "",
        metadata_text,
        "",
        "## Testy EnMAP",
        "",
        f"- Wyniki EnMAP ogółem: **{len(enmap)}**.",
        "- Metoda nocna SWIR używa osobno pasm EnMAP ~1600 nm/Landsat B6 i ~2200 nm/Landsat B7.",
        "- Test VNIR używa pikseli jasnych w pobliżu czterech stałych lokalizacji; współrzędne są orientacyjne, "
        "więc wyniki należy traktować jako kontrolę eksperymentalną, nie geodezyjny ground truth.",
        "",
        "| Zbiór | OK | Porażka |",
        "|---|---:|---:|",
    ]
    for label, subset in groups[1:]:
        lines.append(
            f"| {label} | {int((subset['status'] == 'ok').sum())} "
            f"| {int((subset['status'] == 'porażka').sum())} |"
        )
    lines += [
        "",
        "## Wnioski dla EnMAP",
        "",
        f"- Nocny EnMAP: {int((enmap_night['status'] == 'ok').sum())}/{len(enmap_night)} "
        f"testów zakończyło się statusem ok; brak potwierdzonego przesunięcia. "
        f"Przyczyny porażek: {night_reason_text}.",
        f"- Dzienny EnMAP: {int((enmap_day['status'] == 'ok').sum())}/{len(enmap_day)} "
        "scen uzyskało status ok; odrzucane sceny wymagają osobnej kontroli i nie należy "
        "stosować dla nich przesunięcia jako zatwierdzonej korekty.",
        "- Metadane XML zawierają deklaracje geometrii i dokładności, ale same w sobie "
        "nie potwierdzają zgodności pikselowej; ocenę rejestracji oparto na wynikach testów "
        "SWIR/VNIR i statusach scen.",
    ]
    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return REPORT_MD


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate co-registration plots and Markdown report")
    parser.add_argument("--shifts", type=Path, default=SHIFTS_CSV)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    report = generate_report(args.shifts)
    print(report)


if __name__ == "__main__":
    main()