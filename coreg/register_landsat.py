from __future__ import annotations

import argparse
import csv
import logging
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
from scipy.ndimage import binary_erosion, gaussian_filter, sobel
from scipy.ndimage import shift as nd_shift
from skimage.registration import phase_cross_correlation

from .grid import GRID_PATH, PIXEL_SIZE, build_grid, select_reference_scenes
from .io_gcs import find_night_b10, find_qa, find_thermal_l2, list_scenes
from .warp import warp_to_grid

LOGGER = logging.getLogger(__name__)
COREG_DIR = Path(__file__).resolve().parent
SHIFTS_CSV = COREG_DIR / "shifts.csv"
# ZMIANA: maska obszarów zmiennych w czasie (lawa 2021-2025 + bufor 300 m, Svartsengi, Blue Lagoon, wały)
# pochodzi z repo: Reykjanes_data_inventory/ref/lava_outlines.gpkg, warstwa mask_coreg.
# Wcześniej kod szukał nieistniejącego masks/lava_2021_2025_buf300m.geojson i po cichu używał pustej maski.
LAVA_GPKG = COREG_DIR.parent / "Reykjanes_data_inventory" / "ref" / "lava_outlines.gpkg"
MASK_LAYER = "mask_coreg"
# ZMIANA: próg wiarygodności = korelacja gradientów po dopasowaniu (0-1); do skalibrowania na prawdziwych scenach.
MIN_RELIABILITY = 0.3
MAX_RESIDUAL_PX = 0.3
SHIFT_COLUMNS = [
    "product_id",
    "sensor",
    "dx_m",
    "dy_m",
    "reliability",
    "n_pikseli",
    "metoda",
    "status",
    "uwagi",
]
# ZMIANA: konwencja zapisana wprost: dx_m dodatnie = na wschód, dy_m dodatnie = na północ.
# To korekta, którą dodaje się do transformacji sceny (transform.c += dx_m, transform.f += dy_m),
# dokładnie tak, jak robi to warp_to_grid.


@lru_cache(maxsize=4)
def static_mask(grid_path: str = str(GRID_PATH)) -> np.ndarray:
    """Rasterize mask_coreg onto the common grid once (True = exclude from matching)."""
    # ZMIANA: jedna maska z gpkg zamiast dwóch geojsonów; liczona raz (cache), a brak pliku to błąd, nie pusta maska.
    if not LAVA_GPKG.exists():
        raise FileNotFoundError(f"Brak maski {LAVA_GPKG} (git pull na gałęzi Reykjanes_inventory)")
    import geopandas as gpd
    from rasterio.features import geometry_mask

    frame = gpd.read_file(LAVA_GPKG, layer=MASK_LAYER)
    with rasterio.open(grid_path) as grid:
        return geometry_mask(
            (g for g in frame.to_crs(grid.crs).geometry if g is not None),
            out_shape=(grid.height, grid.width),
            transform=grid.transform,
            invert=True,
        )


def qa_night_mask(qa: np.ndarray) -> np.ndarray:
    """Mask Landsat fill and visibly cloudy/snowy QA classes."""
    fill = (qa & (1 << 0)) != 0
    cloud = (qa & ((1 << 1) | (1 << 3) | (1 << 4) | (1 << 5))) != 0
    return fill | cloud


def gradient_features(image: np.ndarray, valid: np.ndarray, sigma: float = 1.0, margin: int = 3) -> np.ndarray:
    image = image.astype("float32")
    valid = valid & np.isfinite(image)
    # ZMIANA: wypełnienie medianą tylko ważnych pikseli (wcześniej mediana całego obrazu, razem z zerami nodata).
    fill = float(np.median(image[valid])) if valid.any() else 0.0
    image = np.where(valid, image, fill)
    image = gaussian_filter(image, sigma=sigma)
    magnitude = np.hypot(sobel(image, axis=1), sobel(image, axis=0))
    # ZMIANA: zerujemy też pas `margin` px przy granicy maski. Tam gradient pochodzi od sztucznego skoku
    # do wartości wypełnienia (brzeg pasa skanowania, maski lawy, chmur), a nie od terenu.
    core = binary_erosion(valid, iterations=margin)
    magnitude[~core] = 0
    return np.nan_to_num(magnitude)


def phase_shift(
    reference: np.ndarray,
    moving: np.ndarray,
    reference_mask: np.ndarray,
    moving_mask: np.ndarray,
    upsample_factor: int = 10,
) -> tuple[tuple[float, float], float]:
    """Return ((dx_m east, dy_m north), reliability) that align `moving` to `reference`."""
    ref = gradient_features(reference, reference_mask)
    mov = gradient_features(moving, moving_mask)
    # ZMIANA: wywołanie BEZ reference_mask/moving_mask. Z maskami skimage liczy tylko przesunięcie
    # całkowitopikselowe (upsample_factor jest ignorowany) i zwraca error=NaN, przez co reliability
    # zawsze wynosiła 0 i każda scena dostawała status "porażka". Maskowanie zapewniają wyzerowane gradienty.
    shift, _, _ = phase_cross_correlation(ref, mov, upsample_factor=upsample_factor, normalization="phase")
    # ZMIANA: wiarygodność = korelacja gradientów referencji i przesuniętego obrazu na wspólnym obszarze.
    # Zwracany przez skimage `error` przy normalization="phase" wynosi zawsze ~1, więc nic nie mówi.
    moved = nd_shift(mov, shift, order=1)
    common = (ref > 0) & (moved > 0)
    reliability = float(np.corrcoef(ref[common], moved[common])[0, 1]) if common.sum() > 100 else 0.0
    # ZMIANA: poprawny znak osi Y. shift = (wiersze, kolumny); wiersze rosną na południe, a Y na północ,
    # więc dy_m = -wiersze * piksel. Wcześniej dy_m = +wiersze * piksel i korekta szła w złą stronę.
    dx_m = float(shift[1]) * PIXEL_SIZE
    dy_m = -float(shift[0]) * PIXEL_SIZE
    return (dx_m, dy_m), max(0.0, reliability)


def add_cold_spot_mask(
    data: np.ndarray,
    valid: np.ndarray,
    percentile: float = 8.0,
) -> np.ndarray:
    """Mask unusually cold outlier land pixels that are likely clouds or snow."""
    values = data[valid & np.isfinite(data)]
    if values.size < 100:
        return valid
    threshold = np.percentile(values, percentile)
    cold = np.isfinite(data) & (data < threshold)
    return valid & ~cold


def read_nightly_on_grid(scene: str, grid_path: Path, dx_m: float = 0.0, dy_m: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    # ZMIANA: opcjonalne przesunięcie, żeby po korekcie przeliczyć także QA (do testu reszty).
    b10_data, _ = warp_to_grid(str(find_night_b10(scene)), dx_m, dy_m, grid_path=grid_path)
    qa_data, _ = warp_to_grid(str(find_qa(scene)), dx_m, dy_m, grid_path=grid_path, is_qa=True)
    qa_bad = qa_night_mask(qa_data.astype(np.uint32))
    return b10_data, qa_bad


def moving_valid(moving: np.ndarray, qa_bad: np.ndarray, lava: np.ndarray, cold_percentile: float) -> np.ndarray:
    # ZMIANA: wspólna definicja ważnych pikseli obrazu nocnego:
    # bez nodata (0 poza pasem skanowania - wcześniej liczone jako dane), bez QA, bez maski lawy.
    valid = (moving != 0) & ~qa_bad & ~lava
    return add_cold_spot_mask(moving, valid, cold_percentile)


def local_check(
    reference: np.ndarray,
    moving: np.ndarray,
    reference_mask: np.ndarray,
    moving_mask: np.ndarray,
    window_size: int = 450,
) -> dict:
    shifts = []
    height, width = reference.shape
    for y in range(0, height, window_size):
        for x in range(0, width, window_size):
            y1, x1 = min(y + window_size, height), min(x + window_size, width)
            if y1 - y < window_size // 2 or x1 - x < window_size // 2:
                continue
            rm, mm = reference_mask[y:y1, x:x1], moving_mask[y:y1, x:x1]
            if rm.sum() < 300 or mm.sum() < 300:
                continue
            try:
                (dx, dy), reliability = phase_shift(reference[y:y1, x:x1], moving[y:y1, x:x1], rm, mm)
                if reliability >= MIN_RELIABILITY:
                    shifts.append((dx, dy))
            except Exception as exc:
                LOGGER.debug("Local window failed: %s", exc)
    if not shifts:
        return {"n_windows": 0, "spread_m": float("nan"), "median_dx_m": float("nan"),
                "median_dy_m": float("nan")}
    arr = np.asarray(shifts)
    # ZMIANA: phase_shift zwraca metry, więc raport też w metrach.
    spread = float(np.sqrt(np.median((arr[:, 0] - np.median(arr[:, 0])) ** 2)
                           + np.median((arr[:, 1] - np.median(arr[:, 1])) ** 2)))
    return {
        "n_windows": len(shifts),
        "spread_m": spread,
        "median_dx_m": float(np.median(arr[:, 0])),
        "median_dy_m": float(np.median(arr[:, 1])),
    }


def append_shift(row: dict, csv_path: Path = SHIFTS_CSV) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    exists = csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=SHIFT_COLUMNS)
        if not exists:
            writer.writeheader()
        writer.writerow({column: row.get(column, "") for column in SHIFT_COLUMNS})


def register_scene(
    scene: str,
    reference_thermal: np.ndarray,
    reference_mask: np.ndarray,
    grid_path: Path = GRID_PATH,
    cold_percentile: float = 8.0,
) -> dict:
    product_id = scene.rsplit("/", 1)[-1]
    lava = static_mask(str(grid_path))
    moving, qa_bad = read_nightly_on_grid(scene, grid_path)
    # ZMIANA: maska lawy wyłączona także z referencji; usunięta maska linii brzegowej -
    # brzeg to najlepszy stały element do dopasowania (poza tym plik nazywał się costline, a kod szukał coastline).
    valid_ref = reference_mask & ~lava
    valid_moving = moving_valid(moving, qa_bad, lava, cold_percentile)

    # ZMIANA: liczymy piksele wspólne dla obu obrazów, a nie sumę z obu.
    n_common = int((valid_ref & valid_moving).sum())
    row = dict(product_id=product_id, sensor="Landsat-night", dx_m=0.0, dy_m=0.0, reliability=0.0,
               n_pikseli=n_common, metoda="phase_cross_correlation", status="porażka", uwagi="")
    if n_common < 1000:
        row["uwagi"] = "za mało ważnych pikseli po maskowaniu"
        append_shift(row)
        return row

    try:
        (dx_m, dy_m), reliability = phase_shift(reference_thermal, moving, valid_ref, valid_moving)
        # ZMIANA: test reszty na obrazie i QA przesuniętych o wyznaczoną korektę, z tą samą definicją masek.
        moved, qa_moved = read_nightly_on_grid(scene, grid_path, dx_m, dy_m)
        valid_moved = moving_valid(moved, qa_moved, lava, cold_percentile)
        (rdx, rdy), _ = phase_shift(reference_thermal, moved, valid_ref, valid_moved)
        residual_px = float(np.hypot(rdx, rdy) / PIXEL_SIZE)
        row.update(dx_m=dx_m, dy_m=dy_m, reliability=reliability)
        if residual_px < MAX_RESIDUAL_PX and reliability >= MIN_RELIABILITY:
            row.update(status="ok", uwagi=f"resztkowo {residual_px:.2f} px")
        elif residual_px >= MAX_RESIDUAL_PX:
            row["uwagi"] = f"niewystarczająca zbieżność; resztkowo {residual_px:.2f} px"
        else:
            row["uwagi"] = "niska reliability korelacji"
    except Exception as exc:
        row["uwagi"] = f"brak zbieżności korelacji: {exc}"

    append_shift(row)
    return row


def export_scene(scene: str, dx_m: float, dy_m: float, grid_path: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    product = scene.rsplit("/", 1)[-1]
    b10 = find_night_b10(scene)
    warp_to_grid(b10, 0.0, 0.0, grid_path, False, out_dir / f"{product}_before.tif")
    warp_to_grid(b10, dx_m, dy_m, grid_path, False, out_dir / f"{product}_after.tif")


def main() -> None:
    parser = argparse.ArgumentParser(description="Co-register nightly Landsat scenes")
    parser.add_argument("--limit", type=int, help="Process only the first N scenes")
    parser.add_argument("--local-check", action="store_true")
    parser.add_argument("--reference", help="gs:// Landsat L2 day scene")
    parser.add_argument("--cold-percentile", type=float, default=8.0)
    parser.add_argument("--export-dir", type=Path)
    # ZMIANA: domyślnie shifts.csv jest czyszczony na starcie (wcześniej każde uruchomienie dopisywało duplikaty).
    parser.add_argument("--append", action="store_true", help="Dopisz do istniejącego shifts.csv")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if not args.append:
        SHIFTS_CSV.unlink(missing_ok=True)
    if not GRID_PATH.exists():
        build_grid(args.reference)
    # ZMIANA: wybór referencji tylko wtedy, gdy nie podano jej w --reference.
    reference_scene = args.reference or select_reference_scenes(limit=1)[0]
    thermal = find_night_b10(reference_scene) if "/night/" in reference_scene else find_thermal_l2(reference_scene)
    ref_data, _ = warp_to_grid(str(thermal), 0.0, 0.0, GRID_PATH)
    ref_qa, _ = warp_to_grid(str(find_qa(reference_scene)), 0.0, 0.0, GRID_PATH, is_qa=True)
    # ZMIANA: maska referencji = poza nodata (0) i poza chmurami/śniegiem z QA. Wcześniej np.isfinite(),
    # które dla liczb całkowitych jest zawsze prawdą, więc brzeg sceny wchodził do dopasowania.
    ref_mask = (ref_data != 0) & np.isfinite(ref_data) & ~qa_night_mask(ref_qa.astype(np.uint32))
    scenes = list_scenes("night", "landsat")
    if args.limit:
        scenes = scenes[: args.limit]

    lava = static_mask(str(GRID_PATH))
    local_reports = []
    for scene in scenes:
        LOGGER.info("Registering %s", scene.rsplit("/", 1)[-1])
        row = register_scene(scene, ref_data, ref_mask, GRID_PATH, args.cold_percentile)
        if args.export_dir and row["status"] == "ok":
            export_scene(scene, row["dx_m"], row["dy_m"], GRID_PATH, args.export_dir)
        if args.local_check:
            moving, qa_bad = read_nightly_on_grid(scene, GRID_PATH)
            # ZMIANA: test lokalny z tymi samymi maskami co globalny (wcześniej bez maski lawy i nodata).
            report = local_check(ref_data, moving, ref_mask & ~lava,
                                 moving_valid(moving, qa_bad, lava, args.cold_percentile))
            report["product_id"] = scene.rsplit("/", 1)[-1]
            local_reports.append(report)

    if args.local_check:
        pd.DataFrame(local_reports).to_csv(COREG_DIR / "local_check.csv", index=False)


if __name__ == "__main__":
    main()