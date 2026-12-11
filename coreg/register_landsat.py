from __future__ import annotations

import argparse
import csv
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np
import pandas as pd
import rasterio
from rasterio.features import rasterize
from scipy.ndimage import binary_erosion, distance_transform_edt, gaussian_filter, sobel
from scipy.ndimage import shift as nd_shift
from skimage.registration import phase_cross_correlation

from .grid import GRID_PATH, PIXEL_SIZE, build_grid, select_reference_scenes
from .io_gcs import (
    find_night_b10,
    find_qa,
    find_thermal_l2,
    list_objects,
    list_scenes,
    open_raster,
)
from .warp import warp_to_grid

LOGGER = logging.getLogger(__name__)
CSV_WRITE_LOCK = Lock()
COREG_DIR = Path(__file__).resolve().parent
SHIFTS_CSV = COREG_DIR / "shifts.csv"
# ZMIANA: maska obszarów zmiennych w czasie (lawa 2021-2025 + bufor 300 m, Svartsengi, Blue Lagoon, wały)
# pochodzi z repo: Reykjanes_data_inventory/ref/lava_outlines.gpkg, warstwa mask_coreg.
# Wcześniej kod szukał nieistniejącego masks/lava_2021_2025_buf300m.geojson i po cichu używał pustej maski.
LAVA_MASK_PATH = COREG_DIR / "masks" / "lava_outlines_buffer.geojson"
COASTLINE_PATH = COREG_DIR / "masks" / "coastline.geojson"
COASTLINE_WATER_BUFFER_M = 1500.0
# A 3 km corridor limits matching to stable coast features instead of variable inland temperatures.
COASTAL_BAND_M = 3000.0
MAX_COARSE_SHIFT_PX = 5.0
# ZMIANA: zamiast optymalizacji Powella z interpolacją liniową korelacja liczona tylko dla przesunięć
# całopikselowych w oknie +-2 px wokół zgrubnego piku, a część subpikselowa z paraboli przez 3 punkty.
# Interpolacja liniowa wygładza obraz (najmocniej przy 0,5 px), więc przy szumie sztucznie podbijała
# korelację i ciągnęła wynik do 0,5 px (test syntetyczny przy reliability ~0,42: błąd 0,31 px -> 0,07 px).
INTEGER_SEARCH_PX = 2
SYSTEMATIC_MIN_SCENES = 10
# ZMIANA: poziomy, które bez wystarczającej liczby udanych scen dostają korektę 0 m. L1TP jest już
# poprawione punktami kontrolnymi USGS; 4 udane sceny L1TP dały medianę (-6 m, +0,4 m), czyli ok. 0.
ZERO_FALLBACK_LEVELS = ("L1TP",)
# Calibrated against five low-cold-tail scenes and three high-cold-tail controls.
MAX_COASTAL_COLD_FRACTION = 0.05
# ZMIANA: 0,32 -> 0,29. Nowa korelacja (bez wygładzania przez interpolację) wychodzi ok. 10% niższa
# niż stara przy tym samym obrazie (test syntetyczny: 0,38 zamiast 0,42), więc próg przeskalowany.
MIN_RELIABILITY = 0.29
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
    """Rasterize the lava polygon onto the grid (True = exclude from matching)."""
    if not LAVA_MASK_PATH.exists():
        raise FileNotFoundError(f"Missing lava mask: {LAVA_MASK_PATH}")
    import geopandas as gpd

    frame = gpd.read_file(LAVA_MASK_PATH)
    with rasterio.open(grid_path) as grid:
        if frame.crs is None:
            raise ValueError(f"Lava mask has no declared CRS: {LAVA_MASK_PATH}")
        frame = frame.to_crs(grid.crs)
        shapes = [(geom, 1) for geom in frame.geometry if geom is not None and not geom.is_empty]
        if not shapes:
            raise ValueError(f"Lava mask contains no geometries: {LAVA_MASK_PATH}")
        return rasterize(
            shapes,
            out_shape=(grid.height, grid.width),
            transform=grid.transform,
            fill=0,
            dtype="uint8",
        ).astype(bool)


@lru_cache(maxsize=4)
def coastline_distance(grid_path: str = str(GRID_PATH)) -> np.ndarray:
    """Return each common-grid pixel's distance to the coastline, in metres."""
    if not COASTLINE_PATH.exists():
        raise FileNotFoundError(f"Missing coastline: {COASTLINE_PATH}")
    import geopandas as gpd

    frame = gpd.read_file(COASTLINE_PATH)
    if frame.crs is None:
        raise ValueError(f"Coastline has no declared CRS: {COASTLINE_PATH}")
    with rasterio.open(grid_path) as grid:
        frame = frame.to_crs(grid.crs)
        lines = []
        for geom in frame.geometry:
            if geom is None or geom.is_empty:
                continue
            if geom.geom_type in ("Polygon", "MultiPolygon"):
                geom = geom.boundary
            lines.append((geom, 1))
        if not lines:
            raise ValueError(f"Coastline contains no geometries: {COASTLINE_PATH}")
        shoreline = rasterize(
            lines,
            out_shape=(grid.height, grid.width),
            transform=grid.transform,
            fill=0,
            dtype="uint8",
        )
        return distance_transform_edt(shoreline == 0) * abs(grid.transform.a)


def open_sea_mask(
    reference_qa: np.ndarray,
    grid_path: str = str(GRID_PATH),
    buffer_m: float = COASTLINE_WATER_BUFFER_M,
) -> np.ndarray:
    """Mask QA-classified water farther than buffer_m from the shoreline."""
    distance = coastline_distance(grid_path)
    if reference_qa.shape != distance.shape:
        raise ValueError("Reference QA shape does not match the common grid")
    water = (reference_qa.astype(np.uint32) & (1 << 7)) != 0
    if not water.any():
        raise ValueError("Reference QA contains no water pixels in bit 7")
    return water & (distance > buffer_m)


def qa_night_mask(qa: np.ndarray) -> np.ndarray:
    """Mask Landsat fill and visibly cloudy/snowy QA classes."""
    fill = (qa & (1 << 0)) != 0
    cloud = (qa & ((1 << 1) | (1 << 2) | (1 << 3) | (1 << 4) | (1 << 5))) != 0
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


def masked_correlation(
    ref: np.ndarray,
    mov: np.ndarray,
    ref_support: np.ndarray,
    moving_support: np.ndarray,
    shift_rc: np.ndarray,
) -> float:
    # ZMIANA: order=0 przy całkowitym przesunięciu = dokładne przesunięcie pikseli, bez wygładzania.
    moved = nd_shift(mov, shift_rc, order=0, mode="constant", cval=0)
    moved_support = nd_shift(moving_support.astype(np.uint8), shift_rc, order=0, mode="constant", cval=0) > 0
    common = ref_support & moved_support
    if int(common.sum()) < 1000:
        return -1.0
    ref_values, moving_values = ref[common], moved[common]
    if np.std(ref_values) == 0 or np.std(moving_values) == 0:
        return -1.0
    correlation = float(np.corrcoef(ref_values, moving_values)[0, 1])
    return correlation if np.isfinite(correlation) else -1.0


def parabola_offset(minus: float, centre: float, plus: float) -> float:
    # ZMIANA: wierzchołek paraboli przez trzy sąsiednie wartości korelacji (w pikselach, -0,5..0,5).
    curvature = minus - 2.0 * centre + plus
    if not np.isfinite(curvature) or curvature >= 0:
        return 0.0
    return float(np.clip(0.5 * (minus - plus) / curvature, -0.5, 0.5))


def phase_shift(
    reference: np.ndarray,
    moving: np.ndarray,
    reference_mask: np.ndarray,
    moving_mask: np.ndarray,
) -> tuple[tuple[float, float], float]:
    """Return ((dx_m east, dy_m north), reliability) that align `moving` to `reference`."""
    if reference.shape != moving.shape or reference_mask.shape != reference.shape or moving_mask.shape != moving.shape:
        raise ValueError("Images and validity masks must have matching shapes")
    if min(int(reference_mask.sum()), int(moving_mask.sum())) < 1000:
        raise ValueError("Insufficient valid pixels for phase correlation")
    ref = gradient_features(reference, reference_mask)
    mov = gradient_features(moving, moving_mask)
    ref_support = binary_erosion(reference_mask, iterations=4)
    moving_support = binary_erosion(moving_mask, iterations=4)

    masked_shift, _, _ = phase_cross_correlation(
        ref,
        mov,
        reference_mask=ref_support,
        moving_mask=moving_support,
        overlap_ratio=0.3,
    )
    coarse_shift = np.asarray(masked_shift, dtype=np.float64)
    if not np.isfinite(coarse_shift).all() or np.max(np.abs(coarse_shift)) > MAX_COARSE_SHIFT_PX:
        coarse_shift, _, _ = phase_cross_correlation(
            ref, mov, upsample_factor=1, normalization="phase"
        )
        coarse_shift = np.asarray(coarse_shift, dtype=np.float64)
        if not np.isfinite(coarse_shift).all() or np.max(np.abs(coarse_shift)) > MAX_COARSE_SHIFT_PX:
            raise ValueError(f"coarse shift outside plausible range: {coarse_shift.tolist()}")
        LOGGER.debug("Masked phase peak was implausible; using unmasked coarse shift %s", coarse_shift)

    # ZMIANA: powierzchnia korelacji na siatce całopikselowej (5 x 5) i parabola wokół maksimum.
    base = np.round(coarse_shift)
    offsets = np.arange(-INTEGER_SEARCH_PX, INTEGER_SEARCH_PX + 1)
    surface = np.array([
        [masked_correlation(ref, mov, ref_support, moving_support, base + (i, j)) for j in offsets]
        for i in offsets
    ])
    row, col = np.unravel_index(int(np.argmax(surface)), surface.shape)
    peak = float(surface[row, col])
    if peak <= -1.0:
        raise ValueError("correlation surface has no valid overlap")
    last = len(offsets) - 1
    sub_row = parabola_offset(surface[row - 1, col], peak, surface[row + 1, col]) if 0 < row < last else 0.0
    sub_col = parabola_offset(surface[row, col - 1], peak, surface[row, col + 1]) if 0 < col < last else 0.0
    shift = base + (offsets[row] + sub_row, offsets[col] + sub_col)
    reliability = max(0.0, peak)
    # ZMIANA: poprawny znak osi Y. shift = (wiersze, kolumny); wiersze rosną na południe, a Y na północ,
    # więc dy_m = -wiersze * piksel. Wcześniej dy_m = +wiersze * piksel i korekta szła w złą stronę.
    dx_m = float(shift[1]) * PIXEL_SIZE
    dy_m = -float(shift[0]) * PIXEL_SIZE
    return (dx_m, dy_m), reliability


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


def coastal_cold_fraction(
    data: np.ndarray,
    valid: np.ndarray,
    land_mask: np.ndarray,
) -> float:
    """Fraction of valid coastal land pixels in the robust cold outlier tail."""
    values = data[valid & land_mask & np.isfinite(data)]
    if values.size < 100:
        return 1.0
    median = float(np.median(values))
    mad = float(np.median(np.abs(values - median)))
    cutoff = median - 3.0 * max(1.4826 * mad, 1.0)
    return float((values < cutoff).mean())


def read_nightly_on_grid(scene: str, grid_path: Path, dx_m: float = 0.0, dy_m: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    # ZMIANA: opcjonalne przesunięcie, żeby po korekcie przeliczyć także QA (do testu reszty).
    b10_data, _ = warp_to_grid(str(find_night_b10(scene)), dx_m, dy_m, grid_path=grid_path)
    qa_data, _ = warp_to_grid(str(find_qa(scene)), dx_m, dy_m, grid_path=grid_path, is_qa=True)
    qa_bad = qa_night_mask(qa_data.astype(np.uint32))
    return b10_data, qa_bad


def moving_observation_valid(
    moving: np.ndarray,
    qa_bad: np.ndarray,
    lava: np.ndarray,
    open_sea: np.ndarray,
    land_mask: np.ndarray,
    cold_percentile: float,
) -> np.ndarray:
    """Return observation-dependent validity before applying target-grid masks."""
    valid = (moving != 0) & ~qa_bad & ~lava & ~open_sea
    cold_filtered_land = add_cold_spot_mask(moving, valid & land_mask, cold_percentile)
    cold_land = (valid & land_mask) & ~cold_filtered_land
    observed = (moving != 0) & ~qa_bad
    return observed & ~cold_land


def moving_valid(
    moving: np.ndarray,
    qa_bad: np.ndarray,
    lava: np.ndarray,
    open_sea: np.ndarray,
    land_mask: np.ndarray,
    cold_percentile: float,
) -> np.ndarray:
    return moving_observation_valid(
        moving, qa_bad, lava, open_sea, land_mask, cold_percentile
    ) & ~lava & ~open_sea


def local_check(
    reference: np.ndarray,
    moving: np.ndarray,
    reference_mask: np.ndarray,
    moving_mask: np.ndarray,
    window_size: int = 256,
) -> dict:
    shifts = []
    height, width = reference.shape
    stride = window_size * 3 // 4
    for y in range(0, height - window_size + 1, stride):
        for x in range(0, width - window_size + 1, stride):
            y1, x1 = min(y + window_size, height), min(x + window_size, width)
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
        return {"n_windows": 0, "spread_m": float("nan"), "spread_px": float("nan"),
                "uniformity_ok": False, "median_dx_m": float("nan"), "median_dy_m": float("nan")}
    arr = np.asarray(shifts)
    # ZMIANA: phase_shift zwraca metry, więc raport też w metrach.
    spread = float(np.sqrt(np.median((arr[:, 0] - np.median(arr[:, 0])) ** 2)
                           + np.median((arr[:, 1] - np.median(arr[:, 1])) ** 2)))
    enough_windows = len(shifts) >= 3
    return {
        "n_windows": len(shifts),
        "spread_m": spread,
        "spread_px": spread / PIXEL_SIZE,
        "uniformity_ok": enough_windows and spread / PIXEL_SIZE < 0.5,
        "median_dx_m": float(np.median(arr[:, 0])),
        "median_dy_m": float(np.median(arr[:, 1])),
    }


@dataclass(frozen=True)
class NightSceneScore:
    scene: str
    score: float
    contrast_dn: float
    cold_fraction: float
    land_pixels: int
    water_pixels: int


def rank_night_scenes(
    scenes: list[str] | None = None,
    scan_count: int = 50,
    water_mask: np.ndarray | None = None,
    open_sea: np.ndarray | None = None,
    lava: np.ndarray | None = None,
) -> list[NightSceneScore]:
    """Scan evenly spaced night scenes and rank valid coastal land/water contrast."""
    if water_mask is None or open_sea is None or lava is None:
        raise ValueError("Reference water, open-sea and lava masks are required")
    scene_objects = list_objects("satellites/roi/landsat/night/")
    b10_by_scene = {
        obj.rsplit("/", 1)[0]: obj
        for obj in scene_objects
        if obj.upper().endswith("_B10.TIF")
    }
    all_scenes = scenes if scenes is not None else sorted(b10_by_scene)
    if not all_scenes:
        raise RuntimeError("No nightly Landsat scenes are available")
    count = min(max(scan_count, 1), len(all_scenes))
    positions = np.linspace(0, len(all_scenes) - 1, count, dtype=int)
    candidates = {all_scenes[index] for index in positions}
    for day in ("20250518", "20250520", "20250706"):
        candidates.update(scene for scene in all_scenes if day in scene)

    coast_band = coastline_distance() <= 3000.0
    coastal_land = coast_band & ~water_mask & ~open_sea & ~lava
    coastal_water = coast_band & water_mask & ~open_sea
    ranked = []
    for scene in sorted(candidates):
        b10_path = b10_by_scene.get(scene)
        if b10_path is None:
            LOGGER.warning("No B10 found for %s", scene.rsplit("/", 1)[-1])
            continue
        try:
            data, _ = warp_to_grid(b10_path, 0.0, 0.0, GRID_PATH)
            land_values = data[coastal_land & (data > 0)].astype(np.float32)
            water_values = data[coastal_water & (data > 0)].astype(np.float32)
            if min(land_values.size, water_values.size) < 300:
                LOGGER.info("Skip %s: insufficient coastal B10 coverage", scene.rsplit("/", 1)[-1])
                continue
            land_median = float(np.median(land_values))
            water_median = float(np.median(water_values))
            contrast = abs(land_median - water_median)
            mad = float(np.median(np.abs(land_values - land_median)))
            cold_cutoff = land_median - 3.0 * max(1.4826 * mad, 1.0)
            cold_fraction = float((land_values < cold_cutoff).mean())
            score = contrast * max(0.0, 1.0 - 5.0 * cold_fraction)
            ranked.append(
                NightSceneScore(
                    scene=scene,
                    score=score,
                    contrast_dn=contrast,
                    cold_fraction=cold_fraction,
                    land_pixels=int(land_values.size),
                    water_pixels=int(water_values.size),
                )
            )
        except (OSError, rasterio.errors.RasterioError) as exc:
            LOGGER.warning("Skipping B10 scene %s: %s", scene, exc)
    return sorted(ranked, key=lambda item: (-item.score, item.cold_fraction, item.scene))


def append_shift(row: dict, csv_path: Path = SHIFTS_CSV) -> None:
    with CSV_WRITE_LOCK:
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
    open_sea: np.ndarray,
    reference_water: np.ndarray,
    grid_path: Path = GRID_PATH,
    cold_percentile: float = 8.0,
) -> dict:
    product_id = scene.rsplit("/", 1)[-1]
    lava = static_mask(str(grid_path))
    moving, qa_bad = read_nightly_on_grid(scene, grid_path)
    coastal = coastline_distance(str(grid_path)) <= COASTAL_BAND_M
    valid_ref = reference_mask & ~lava & ~open_sea & coastal
    observation_valid = moving_observation_valid(
        moving, qa_bad, lava, open_sea, ~reference_water, cold_percentile
    )
    valid_moving = observation_valid & ~lava & ~open_sea & coastal
    coastal_observed = (moving > 0) & ~qa_bad & ~lava & ~open_sea & coastal
    cold_fraction = coastal_cold_fraction(
        moving, coastal_observed, ~reference_water
    )

    n_common = int((valid_ref & valid_moving).sum())
    row = dict(product_id=product_id, sensor="Landsat-night", dx_m=0.0, dy_m=0.0, reliability=0.0,
               n_pikseli=n_common, metoda="masked_phase+subpixel_coastal_pearson",
               status="porażka", uwagi="")
    if n_common < 1000:
        row["uwagi"] = "za mało ważnych pikseli po maskowaniu"
        append_shift(row)
        return row

    try:
        (dx_m, dy_m), reliability = phase_shift(
            reference_thermal, moving, valid_ref, valid_moving
        )
        best_dx_m, best_dy_m = dx_m, dy_m
        best_residual = float("inf")
        best_residual_dx = best_residual_dy = 0.0
        total_dx_m, total_dy_m = dx_m, dy_m
        for iteration in range(3):
            moved, _ = read_nightly_on_grid(
                scene, grid_path, total_dx_m, total_dy_m
            )
            # Observation masks move with the raster; lava/shore masks stay fixed
            # in the destination grid. Recomputing cold outliers after each warp
            # changes the support and can create a false residual shift.
            array_shift = (-total_dy_m / PIXEL_SIZE, total_dx_m / PIXEL_SIZE)
            moved_observation_valid = nd_shift(
                observation_valid.astype(np.uint8),
                array_shift,
                order=0,
                mode="constant",
                cval=0,
            ) > 0
            valid_moved = (
                moved_observation_valid & ~lava & ~open_sea & coastal
            )
            (rdx, rdy), _ = phase_shift(
                reference_thermal, moved, valid_ref, valid_moved
            )
            residual_px = float(np.hypot(rdx, rdy) / PIXEL_SIZE)
            improved = residual_px < best_residual
            if improved:
                best_dx_m, best_dy_m = total_dx_m, total_dy_m
                best_residual = residual_px
                best_residual_dx, best_residual_dy = rdx, rdy
            if residual_px < MAX_RESIDUAL_PX:
                break
            if iteration == 2 or not improved:
                break
            total_dx_m += rdx
            total_dy_m += rdy

        residual_px = best_residual
        row.update(dx_m=best_dx_m, dy_m=best_dy_m, reliability=reliability)
        issues = []
        if residual_px >= MAX_RESIDUAL_PX:
            issues.append(
                f"reszta dx={best_residual_dx:+.2f} m, "
                f"dy={best_residual_dy:+.2f} m ({residual_px:.2f} px)"
            )
        if reliability < MIN_RELIABILITY:
            issues.append(f"niska korelacja przybrzeżna ({reliability:.3f})")
        if cold_fraction > MAX_COASTAL_COLD_FRACTION:
            issues.append(f"zimne anomalie w pasie przybrzeżnym ({cold_fraction:.1%})")
        row["uwagi"] = (
            "; ".join(issues)
            if issues
            else (
                f"reszta dx={best_residual_dx:+.2f} m, "
                f"dy={best_residual_dy:+.2f} m ({residual_px:.2f} px); "
                f"zimne anomalie {cold_fraction:.1%}"
            )
        )
        if not issues:
            row["status"] = "ok"
    except Exception as exc:
        row["uwagi"] = f"brak zbieżności korelacji: {exc}"

    append_shift(row)
    return row


def systematic_fallback(csv_path: Path = SHIFTS_CSV) -> None:
    # ZMIANA: sceny, które nie przeszły rejestracji, dostają medianę przesunięcia udanych scen tego samego
    # poziomu (L1GT / L1TP), o ile jest ich co najmniej SYSTEMATIC_MIN_SCENES. Udane sceny mają bardzo
    # podobne przesunięcie, więc to błąd systematyczny produktu, a nie zależny od chmur w danej scenie.
    if not csv_path.exists():
        return
    frame = pd.read_csv(csv_path)
    landsat = frame["sensor"] == "Landsat-night"
    level = frame["product_id"].str[5:9]
    for name in sorted(level[landsat].unique()):
        same = landsat & (level == name)
        good = frame[same & (frame["status"] == "ok")]
        todo = same & (frame["status"] != "ok")
        if len(good) >= SYSTEMATIC_MIN_SCENES:
            dx_m, dy_m = float(good["dx_m"].median()), float(good["dy_m"].median())
            label = f"mediana {name} z {len(good)} scen"
        elif name in ZERO_FALLBACK_LEVELS:
            # ZMIANA: za mało udanych scen na medianę, ale produkt ma korektę GCP - przyjmujemy 0 m.
            dx_m, dy_m = 0.0, 0.0
            label = f"{name} bez korekty (GCP USGS; tylko {len(good)} udanych scen)"
        else:
            LOGGER.info("%s: %d udanych scen, za mało na korektę systematyczną", name, len(good))
            continue
        # ZMIANA: przy ponownym wywołaniu nie doklejamy etykiety drugi raz - zostaje pierwotna przyczyna porażki.
        before = frame.loc[todo, "uwagi"].fillna("").astype(str).str.replace(r"^.*?wcześniej: ", "", regex=True)
        frame.loc[todo, "uwagi"] = label + "; wcześniej: " + before
        frame.loc[todo, ["dx_m", "dy_m"]] = [dx_m, dy_m]
        frame.loc[todo, "status"] = "systematyczna"
        LOGGER.info("%s: korekta systematyczna dx=%.1f m, dy=%.1f m dla %d scen", name, dx_m, dy_m, int(todo.sum()))
    frame.to_csv(csv_path, index=False)


def export_scene(scene: str, dx_m: float, dy_m: float, grid_path: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    product = scene.rsplit("/", 1)[-1]
    b10 = find_night_b10(scene)
    warp_to_grid(b10, 0.0, 0.0, grid_path, False, out_dir / f"{product}_before.tif")
    warp_to_grid(b10, dx_m, dy_m, grid_path, False, out_dir / f"{product}_after.tif")


def main() -> None:
    parser = argparse.ArgumentParser(description="Co-register nightly Landsat scenes")
    parser.add_argument("--limit", type=int, help="Register the N highest-ranked scenes in the scan")
    parser.add_argument("--scan-count", type=int, default=50, help="Night scenes to scan for coastal contrast")
    parser.add_argument("--scene", action="append", default=[], help="Exact scene ID to register (repeatable)")
    parser.add_argument("--local-check", action="store_true")
    parser.add_argument("--reference", help="gs:// Landsat L2 day scene")
    parser.add_argument("--cold-percentile", type=float, default=8.0)
    parser.add_argument("--coastline-buffer-m", type=float, default=COASTLINE_WATER_BUFFER_M)
    parser.add_argument("--export-dir", type=Path)
    parser.add_argument("--workers", type=int, default=4, help="Concurrent scene workers")
    # ZMIANA: domyślnie shifts.csv jest czyszczony na starcie (wcześniej każde uruchomienie dopisywało duplikaty).
    parser.add_argument("--append", action="store_true", help="Dopisz do istniejącego shifts.csv")
    # ZMIANA: korekta systematyczna osobno, na istniejącym shifts.csv, bez ponownej rejestracji.
    parser.add_argument("--systematic-only", action="store_true", help="Tylko korekta systematyczna w shifts.csv")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("coreg.io_gcs").setLevel(logging.WARNING)
    logging.getLogger("gcsfs").setLevel(logging.WARNING)
    logging.getLogger("fsspec").setLevel(logging.WARNING)
    if args.systematic_only:
        systematic_fallback()
        return
    if args.limit is not None and args.scene:
        parser.error("--limit and --scene cannot be combined")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    if args.workers < 1:
        parser.error("--workers must be at least 1")

    if not args.append:
        with SHIFTS_CSV.open("w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerow(SHIFT_COLUMNS)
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
    water_mask = (ref_qa.astype(np.uint32) & (1 << 7)) != 0
    sea_mask = open_sea_mask(ref_qa, str(GRID_PATH), args.coastline_buffer_m)
    scenes = list_scenes("night", "landsat")
    lava = static_mask(str(GRID_PATH))
    if args.scene:
        by_product = {scene.rsplit("/", 1)[-1]: scene for scene in scenes}
        missing = [product for product in args.scene if product not in by_product]
        if missing:
            parser.error(f"unknown Landsat scene ID(s): {', '.join(missing)}")
        if len(set(args.scene)) != len(args.scene):
            parser.error("--scene values must be unique")
        scenes = [by_product[product] for product in args.scene]
    elif args.limit is not None:
        ranked = rank_night_scenes(
            scenes,
            scan_count=args.scan_count,
            water_mask=water_mask,
            open_sea=sea_mask,
            lava=lava,
        )
        selected = ranked[: args.limit]
        scenes = [item.scene for item in selected]
        for item in selected:
            LOGGER.info(
                "Selected %s (coastal contrast %.1f DN, cold outliers %.2f%%, land/water n=%d/%d)",
                item.scene.rsplit("/", 1)[-1],
                item.contrast_dn,
                item.cold_fraction * 100,
                item.land_pixels,
                item.water_pixels,
            )

    local_reports = []
    coastal = coastline_distance(str(GRID_PATH)) <= COASTAL_BAND_M
    total_scenes = len(scenes)
    successful = failed = 0

    def process_scene(index: int, scene: str) -> tuple[dict, dict | None]:
        row = register_scene(
            scene, ref_data, ref_mask, sea_mask, water_mask, GRID_PATH, args.cold_percentile
        )
        if args.export_dir and index < 3:
            export_scene(scene, row["dx_m"], row["dy_m"], GRID_PATH, args.export_dir)
            if row["status"] != "ok":
                LOGGER.warning("Exported provisional shift for failed scene %s", row["product_id"])
        report = None
        if args.local_check:
            moving, qa_bad = read_nightly_on_grid(scene, GRID_PATH)
            report = local_check(
                ref_data,
                moving,
                ref_mask & ~lava & ~sea_mask & coastal,
                moving_valid(
                    moving, qa_bad, lava, sea_mask, ~water_mask, args.cold_percentile
                ) & coastal,
            )
            report["product_id"] = scene.rsplit("/", 1)[-1]
        return row, report

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {
            executor.submit(process_scene, index, scene): (index, scene)
            for index, scene in enumerate(scenes)
        }
        for completed, future in enumerate(as_completed(futures), start=1):
            index, scene = futures[future]
            row, report = future.result()
            successful += row["status"] == "ok"
            failed += row["status"] != "ok"
            if report is not None:
                local_reports.append(report)
            if completed == 1 or completed % 25 == 0 or completed == total_scenes:
                LOGGER.info(
                    "Registration progress %d/%d (%s)",
                    completed,
                    total_scenes,
                    scene.rsplit("/", 1)[-1],
                )

    if args.local_check:
        pd.DataFrame(local_reports).to_csv(COREG_DIR / "local_check.csv", index=False)
    LOGGER.info(
        "Completed Landsat registration: %d scenes, %d ok, %d failed",
        total_scenes,
        successful,
        failed,
    )
    # ZMIANA: na koniec korekta systematyczna dla scen bez udanej rejestracji.
    systematic_fallback()


if __name__ == "__main__":
    main()