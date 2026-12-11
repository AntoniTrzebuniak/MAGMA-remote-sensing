from __future__ import annotations

import argparse
import csv
import logging
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np
import pandas as pd
import rasterio
from scipy.ndimage import binary_dilation, gaussian_filter
from scipy.ndimage import shift as nd_shift
from google.cloud import storage
from skimage.registration import phase_cross_correlation
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.warp import reproject

from .grid import GRID_PATH, PIXEL_SIZE, build_grid, select_reference_scenes
from .io_gcs import BUCKET, PROJECT, find_band, find_nir, list_objects, open_raster
# ZMIANA: dopasowanie i maska lawy z register_landsat - jedna, przetestowana implementacja dla obu sensorów
# (subpiksel, poprawny znak osi Y, sensowna reliability). Usunięta stąd lokalna funkcja phase_band.
from .register_landsat import MIN_RELIABILITY, phase_shift, static_mask
from .warp import warp_to_grid

LOGGER = logging.getLogger(__name__)
CSV_WRITE_LOCK = Lock()
COREG_DIR = Path(__file__).resolve().parent
INVENTORY = COREG_DIR.parent / "Reykjanes_data_inventory"
PREFIX = "satellites"
SHIFTS_CSV = COREG_DIR / "shifts.csv"
SHIFT_COLUMNS = [
    "product_id", "sensor", "dx_m", "dy_m", "reliability", "n_pikseli",
    "metoda", "status", "uwagi",
]
# ZMIANA: środek pasma Landsat SR_B5 (0,85-0,88 µm) to ok. 865 nm, a nie 850 nm.
NIR_NM = 865
SWIR_TARGETS = ((1600, "b6"), (2200, "b7"))
MIN_PIXELS = 1000
# ZMIANA: nocne pary jak w Reykjanes_data_inventory/pair_shift.py - korelacja tylko w oknie wokół gorących
# pikseli lawy. Na całej siatce nocny SWIR to sam szum i pik korelacji był przypadkowy (np. 368 px).
# Progi dobrane tak, żeby odtworzyć ręczną ocenę 20 par z out/pair_shifts.csv.
HOT_REL = 0.05
HOT_MIN_PIXELS = 20
HOT_MARGIN_PX = 40
HOT_UPSAMPLE = 20
NIGHT_MIN_R = 0.75
NIGHT_MIN_IOU = 0.3
NIGHT_MAX_SHIFT_PX = 20
LANDSAT_USABLE = ("ok", "systematyczna")
# ZMIANA: kafel uznajemy za zawierający lawę, gdy jego 10. najjaśniejszy piksel w strefie lawy jest
# co najmniej LAVA_TILE_SNR razy szumu (MAD) ponad tłem. Kafle bez lawy nie wchodzą do mozaiki.
LAVA_TILE_SNR = 10.0
METADATA_SUMMARY = COREG_DIR / "enmap_metadata_summary.csv"
LIGHT_CONTROLS = {
    "Svartsengi": (-22.4270, 63.8801),
    "Blue Lagoon": (-22.4490, 63.8804),
    "Grindavik": (-22.4338, 63.8424),
    "Vogar": (-22.3833, 63.9813),
}
LIGHT_SEARCH_RADIUS_M = 500.0
LIGHTS_NM = 700


def read_xml(path: str) -> bytes:
    # ZMIANA: odczyt XML przez google-cloud-storage (to samo ADC co reszta pakietu).
    # Wcześniej fsspec z gs://, co wymaga dodatkowego pakietu gcsfs, którego nie ma w środowisku.
    if path.startswith("gs://"):
        name = path.removeprefix(f"gs://{BUCKET}/")
        return storage.Client(project=PROJECT).bucket(BUCKET).blob(name).download_as_bytes()
    return Path(path).read_bytes()


@lru_cache(maxsize=256)
def metadata_xml(scene: str) -> str:
    prefix = scene.rstrip("/") + "/"
    level = scene.split("/enmap/", 1)[1].split("/", 1)[0]
    for obj in _enmap_objects(level):
        if obj.startswith(prefix) and obj.upper().endswith("METADATA.XML"):
            return obj
    raise FileNotFoundError(f"Brak METADATA.XML w {scene}")


def parse_enmap_metadata(scene_or_xml: str) -> dict[str, str]:
    """Parse geometry/georeferencing/GCP fields from an EnMAP metadata XML."""
    root = ET.fromstring(read_xml(scene_or_xml))
    keywords = ("accuracy", "orthorect", "geometric", "gcp", "ground_control",
                "coordinate", "projection")
    fields: dict[str, str] = {}
    for element in root.iter():
        name = element.tag.rsplit("}", 1)[-1]
        if any(key in name.lower() for key in keywords):
            text = " ".join((element.text or "").split())
            if text:
                fields[name] = text
    return fields


@lru_cache(maxsize=256)
def band_wavelengths(scene: str) -> np.ndarray:
    # ZMIANA: długości fal pasm z METADATA.XML (wavelengthCenterOfBand), zamiast założenia, że 224 pasma
    # leżą liniowo od 420 do 2450 nm. VNIR i SWIR mają różny krok i zachodzą na siebie, więc wzór liniowy
    # trafiał w zupełnie inne pasma niż zamierzone.
    root = ET.fromstring(read_xml(metadata_xml(scene)))
    values = []
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "bandID":
            continue
        for child in element:
            if child.tag.rsplit("}", 1)[-1] == "wavelengthCenterOfBand" and child.text:
                values.append(float(child.text))
    if not values:
        raise ValueError(f"Brak wavelengthCenterOfBand w METADATA sceny {scene}")
    return np.asarray(values)


def append_shift(row: dict) -> None:
    with CSV_WRITE_LOCK:
        SHIFTS_CSV.parent.mkdir(parents=True, exist_ok=True)
        exists = SHIFTS_CSV.exists()
        with SHIFTS_CSV.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=SHIFT_COLUMNS)
            if not exists:
                writer.writeheader()
            writer.writerow({column: row.get(column, "") for column in SHIFT_COLUMNS})


def drop_shift_rows(sensor: str) -> None:
    # ZMIANA: przed ponownym liczeniem usuń stare wiersze tego zbioru z shifts.csv (wcześniej były
    # dopisywane drugi raz i w raporcie liczyły się podwójnie). Wiersze Landsata zostają.
    if not SHIFTS_CSV.exists():
        return
    with CSV_WRITE_LOCK:
        frame = pd.read_csv(SHIFTS_CSV)
        kept = frame[frame["sensor"] != sensor]
        kept.to_csv(SHIFTS_CSV, index=False)
    LOGGER.info("Usunięto %d starych wierszy %s z %s", len(frame) - len(kept), sensor, SHIFTS_CSV.name)


@lru_cache(maxsize=256)
def enmap_spectral_url(scene: str) -> str:
    prefix = scene.rstrip("/") + "/"
    level = scene.split("/enmap/", 1)[1].split("/", 1)[0]
    for obj in _enmap_objects(level):
        if obj.startswith(prefix) and "SPECTRAL_IMAGE" in obj.upper():
            return obj
    raise FileNotFoundError(f"No EnMAP SPECTRAL_IMAGE in {scene}")


def read_enmap_band(scene: str, wavelength_nm: float, grid_path: Path) -> np.ndarray:
    # ZMIANA: numer pasma = najbliższa prawdziwa długość fali z METADATA (patrz band_wavelengths).
    band = int(np.argmin(np.abs(band_wavelengths(scene) - wavelength_nm))) + 1
    with open_raster(enmap_spectral_url(scene)) as src, rasterio.open(grid_path) as grid:
        out = np.zeros((grid.height, grid.width), dtype="float32")
        reproject(
            source=src.read(band).astype("float32"),
            destination=out,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=grid.transform,
            dst_crs=grid.crs,
            resampling=Resampling.bilinear,
            src_nodata=src.nodata,
            dst_nodata=0,
        )
    return out


def result(product_id: str, sensor: str, method: str, uwagi: str, **values) -> dict:
    # ZMIANA: jedna funkcja zapisująca wiersz do shifts.csv zamiast kilku powtórzonych słowników.
    row = dict(product_id=product_id, sensor=sensor, dx_m=0.0, dy_m=0.0, reliability=0.0,
               n_pikseli=0, metoda=method, status="porażka", uwagi=uwagi)
    row.update(values)
    append_shift(row)
    return row


def match(product_id: str, sensor: str, method: str, reference: np.ndarray, moving: np.ndarray,
          ref_mask: np.ndarray, mov_mask: np.ndarray) -> dict:
    # ZMIANA: n_pikseli = piksele ważne w OBU obrazach (z uwzględnieniem masek), a próg reliability
    # wspólny z Landsatem (MIN_RELIABILITY), bo reliability liczona jest teraz tak samo.
    n_common = int((ref_mask & mov_mask).sum())
    (dx_m, dy_m), reliability = phase_shift(reference, moving, ref_mask, mov_mask)
    ok = reliability >= MIN_RELIABILITY and n_common >= MIN_PIXELS
    return result(product_id, sensor, method, "" if ok else "niska reliability lub za mało wspólnych pikseli",
                  dx_m=dx_m, dy_m=dy_m, reliability=reliability, n_pikseli=n_common,
                  status="ok" if ok else "porażka")


def register_day_scene(scene: str, reference_nir: np.ndarray, reference_mask: np.ndarray,
                       grid_path: Path = GRID_PATH) -> dict:
    product_id = scene.rsplit("/", 1)[-1]
    method = f"phase_cross_correlation NIR {NIR_NM} nm vs Landsat SR_B5"
    try:
        moving = read_enmap_band(scene, NIR_NM, grid_path)
        # ZMIANA: maska obrazu ruchomego = poza nodata i poza lawą/Svartsengi (wcześniej jedna wspólna maska
        # przekazywana do skimage, a lawa w ogóle nie była maskowana).
        mov_mask = (moving != 0) & np.isfinite(moving) & ~static_mask(str(grid_path))
        return match(product_id, "EnMAP-day", method, reference_nir, moving, reference_mask, mov_mask)
    except Exception as exc:
        return result(product_id, "EnMAP-day", method, f"brak zbieżności: {exc}")


def list_enmap_scenes(level: str = "L1C") -> list[str]:
    return _list_enmap_scenes(level)


@lru_cache(maxsize=2)
def _enmap_objects(level: str) -> list[str]:
    return list_objects(f"{PREFIX}/roi/enmap/{level}/")


@lru_cache(maxsize=2)
def _list_enmap_scenes(level: str) -> list[str]:
    objects = _enmap_objects(level)
    return sorted({obj.rsplit("/", 1)[0] for obj in objects})


def night_products() -> set[str]:
    # ZMIANA: lista nocnych produktów EnMAP z manifestu. W buckecie dzień i noc leżą w tym samym folderze
    # roi/enmap/<poziom>/, a nocna scena w NIR to sam szum - nie ma sensu jej rejestrować trybem dziennym.
    manifest = pd.read_csv(INVENTORY / "manifest" / "download_manifest.csv")
    night = manifest[(manifest["sensor"] == "EnMAP") & (manifest["day_night"] == "night")]
    return set(night["product_id"])


def day_products() -> set[str]:
    manifest = pd.read_csv(INVENTORY / "manifest" / "download_manifest.csv")
    day = manifest[(manifest["sensor"] == "EnMAP") & (manifest["day_night"] == "day")]
    return set(day["product_id"])


def summarize_night_metadata() -> Path:
    """Write all geometry-related XML fields for night L1C products to a normalized CSV."""
    scenes = list_enmap_scenes("L1C")
    products = sorted(night_products())

    def summarize_product(product_id: str) -> list[dict[str, str]]:
        scene = next(
            (candidate for candidate in scenes if candidate.rsplit("/", 1)[-1] == product_id),
            None,
        )
        if scene is None:
            return [{"product_id": product_id, "scene_id": "", "field": "", "value": "",
                     "error": "no L1C scene found"}]
        try:
            fields = parse_enmap_metadata(metadata_xml(scene))
            if fields:
                return [
                    {"product_id": product_id, "scene_id": scene.rsplit("/", 1)[-1],
                     "field": key, "value": value, "error": ""}
                    for key, value in fields.items()
                ]
            return [{"product_id": product_id, "scene_id": scene.rsplit("/", 1)[-1],
                     "field": "", "value": "", "error": "no geometry metadata fields found"}]
        except Exception as exc:
            return [{"product_id": product_id, "scene_id": scene.rsplit("/", 1)[-1],
                     "field": "", "value": "", "error": str(exc)}]

    rows = []
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {executor.submit(summarize_product, product): product for product in products}
        for index, future in enumerate(as_completed(futures), start=1):
            rows.extend(future.result())
            if index == 1 or index % 25 == 0 or index == len(products):
                LOGGER.info("EnMAP XML summary %d/%d", index, len(products))
    METADATA_SUMMARY.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        rows, columns=["product_id", "scene_id", "field", "value", "error"]
    ).sort_values(["product_id", "field"]).to_csv(METADATA_SUMMARY, index=False)
    return METADATA_SUMMARY


def landsat_shift(product_id: str) -> tuple[float, float] | None:
    # ZMIANA: korekta sparowanego Landsata z shifts.csv (tylko status "ok").
    if not SHIFTS_CSV.exists():
        return None
    frame = pd.read_csv(SHIFTS_CSV)
    # ZMIANA: także korekta systematyczna (mediana udanych scen).
    hit = frame[(frame["product_id"] == product_id) & (frame["status"].isin(LANDSAT_USABLE))]
    return None if hit.empty else (float(hit.iloc[-1]["dx_m"]), float(hit.iloc[-1]["dy_m"]))


@lru_cache(maxsize=1)
def night_landsat_scenes() -> list[str]:
    return sorted(
        {obj.rsplit("/", 1)[0] for obj in list_objects(f"{PREFIX}/roi/landsat/night/")}
    )


def find_pair_scenes(limit: int | None = None) -> pd.DataFrame:
    frame = pd.read_csv(INVENTORY / "out" / "pairs_hsi_landsat.csv")
    # ZMIANA: tylko pary EnMAP noc x Landsat noc z |Δt| <= 6 h - te same 37 par co w przeglądzie
    # (wcześniej wszystkie nocne wiersze, także PRISMA i pary odległe o kilka dni).
    frame = frame[(frame["sensor"] == "EnMAP") & (frame["day_night"] == "night")
                  & (frame["night_dt_h"].abs() <= 6)].copy()
    if limit:
        frame = frame.head(limit)
    return frame


def resolve_l1c_pair_scene(row: pd.Series, scenes: list[str] | None = None) -> str | None:
    """Resolve a paired L2A product to its same-pass L1C counterpart when available."""
    scenes = scenes if scenes is not None else list_enmap_scenes("L1C")
    product_id = str(row["product_id"])
    l1c_product_id = product_id.replace("_L2A-", "_L1C-", 1)
    exact = next(
        (scene for scene in scenes if scene.rsplit("/", 1)[-1] == l1c_product_id),
        None,
    )
    if exact:
        return exact
    pass_id = str(row.get("pass_id", "")).replace("EnMAP_", "")
    matches = [scene for scene in scenes if pass_id and pass_id in scene]
    return matches[0] if matches else None


def pass_l1c_scenes(row: pd.Series, scenes: list[str] | None = None) -> list[str]:
    # ZMIANA: wszystkie kafle L1C tego samego przelotu (np. _002 i _003). Lawa może leżeć na innym kaflu
    # niż ten wskazany w pairs_hsi_landsat.csv - tak było w parze 30 (DT0000068890).
    scenes = scenes if scenes is not None else list_enmap_scenes("L1C")
    pass_id = str(row.get("pass_id", "")).replace("EnMAP_", "")
    return sorted(scene for scene in scenes if pass_id and pass_id in scene.rsplit("/", 1)[-1])


def lava_snr(band: np.ndarray, lava: np.ndarray) -> float:
    # ZMIANA: (10. najjaśniejszy - mediana) / szum w strefie lawy. Sam szum daje ok. 4-5, aktywna lawa setki.
    values = band[lava & (band != 0) & np.isfinite(band)]
    if values.size < 100:
        return 0.0
    background = float(np.median(values))
    noise = 1.4826 * float(np.median(np.abs(values - background))) or 1e-9
    return (float(np.sort(values)[-10]) - background) / noise


def read_enmap_pass_band(
    tiles: list[str], wavelength_nm: float, grid_path: Path
) -> tuple[np.ndarray, list[str]]:
    # ZMIANA: mozaika tylko z kafli, na których widać lawę. W parze 14 kafel bez lawy (_002) wnosił do okna
    # pas podniesionego szumu i korelacja spadała z ok. 0,9 do 0,54 mimo poprawnego przesunięcia.
    bands = [read_enmap_band(tile, wavelength_nm, grid_path) for tile in tiles]
    lava = static_mask(str(grid_path))
    snr = [lava_snr(band, lava) for band in bands]
    keep = [i for i, value in enumerate(snr) if value >= LAVA_TILE_SNR] or [int(np.argmax(snr))]
    mosaic = bands[keep[0]].copy()
    for i in keep[1:]:
        mosaic = np.where(mosaic != 0, mosaic, bands[i])
    return mosaic, [tiles[i] for i in keep]


def hot_pixels(image: np.ndarray, zone: np.ndarray) -> np.ndarray:
    # ZMIANA: gorące piksele = powyżej tła o HOT_REL zakresu (tło = mediana strefy, szczyt = 10. najjaśniejszy).
    values = image[zone & np.isfinite(image) & (image != 0)]
    if values.size < 100:
        return np.zeros_like(zone)
    background = float(np.median(values))
    top = float(np.sort(values)[-10])
    return zone & (image > background + HOT_REL * (top - background))


def unit_scale(image: np.ndarray, hot: np.ndarray) -> np.ndarray:
    # ZMIANA: 0 = tło, 1 = 99. percentyl gorących pikseli, żeby oba sensory miały tę samą skalę.
    background = float(np.median(image))
    top = float(np.percentile(image[hot], 99)) - background if hot.any() else 1.0
    return np.clip((image - background) / (top if top > 0 else 1.0), 0, 1)


def overlap(a: np.ndarray, b: np.ndarray) -> float:
    union = int((a | b).sum())
    return float((a & b).sum() / union) if union else 0.0


def hot_window_shift(reference: np.ndarray, moving: np.ndarray, zone: np.ndarray) -> dict:
    # ZMIANA: przesunięcie EnMAP -> Landsat z okna wokół lawy; reliability = korelacja po przesunięciu.
    ref_hot, mov_hot = hot_pixels(reference, zone), hot_pixels(moving, zone)
    if ref_hot.sum() < HOT_MIN_PIXELS or mov_hot.sum() < HOT_MIN_PIXELS:
        return dict(uwagi=f"za mało gorących pikseli ({int(ref_hot.sum())}/{int(mov_hot.sum())})")
    rows, cols = np.nonzero(binary_dilation(ref_hot | mov_hot, iterations=HOT_MARGIN_PX))
    win = slice(rows.min(), rows.max() + 1), slice(cols.min(), cols.max() + 1)
    ref, mov = unit_scale(reference[win], ref_hot[win]), unit_scale(moving[win], mov_hot[win])
    shift, _, _ = phase_cross_correlation(ref, mov, upsample_factor=HOT_UPSAMPLE, normalization=None)
    moved = nd_shift(mov, shift, order=1, cval=0)
    moved_hot = nd_shift(mov_hot[win].astype(float), shift, order=1) > 0.5
    # ZMIANA: korelacja tylko tam, gdzie oba obrazy mają dane (bez pustych obszarów poza kaflem).
    moved_valid = nd_shift((moving[win] != 0).astype(float), shift, order=0) > 0.5
    common = (reference[win] != 0) & moved_valid
    r_after = float(np.corrcoef(ref[common], moved[common])[0, 1]) if common.sum() > 100 else 0.0
    iou_before, iou_after = overlap(ref_hot[win], mov_hot[win]), overlap(ref_hot[win], moved_hot)
    shift_px = float(np.hypot(*shift))
    problems = []
    if r_after < NIGHT_MIN_R:
        problems.append(f"korelacja {r_after:.2f}")
    if iou_after < NIGHT_MIN_IOU or iou_after < iou_before - 0.02:
        problems.append(f"IoU {iou_before:.2f}->{iou_after:.2f}")
    if shift_px > NIGHT_MAX_SHIFT_PX:
        problems.append(f"przesunięcie {shift_px:.1f} px")
    return dict(
        dx_m=float(shift[1]) * PIXEL_SIZE,
        dy_m=-float(shift[0]) * PIXEL_SIZE,
        reliability=r_after,
        n_pikseli=int(ref.size),
        status="porażka" if problems else "ok",
        uwagi="; ".join(problems) if problems else f"IoU {iou_before:.2f}->{iou_after:.2f}, {shift_px:.2f} px",
    )


def register_night_pair(
    row: pd.Series,
    grid_path: Path = GRID_PATH,
    corrected_shift: tuple[float, float] | None = None,
) -> list[dict]:
    """Match both EnMAP SWIR bands to their co-registered Landsat counterparts."""
    pair_product_id = str(row["product_id"])
    enmap_scene = resolve_l1c_pair_scene(row)
    product_id = (
        enmap_scene.rsplit("/", 1)[-1] if enmap_scene else pair_product_id
    )
    if enmap_scene is None:
        return [
            result(product_id, "EnMAP-night", f"SWIR {wavelength} nm vs Landsat {band.upper()}",
                   "nie znaleziono sceny L1C EnMAP w buckecie")
            for wavelength, band in SWIR_TARGETS
        ]

    landsat_id = str(row["night_id"])
    landsat_scenes = [
        scene for scene in night_landsat_scenes()
        if scene.rsplit("/", 1)[-1] == landsat_id
    ]
    if not landsat_scenes:
        return [
            result(product_id, "EnMAP-night", f"SWIR {wavelength} nm vs Landsat {band.upper()}",
                   "nie znaleziono sparowanego nocnego Landsata")
            for wavelength, band in SWIR_TARGETS
        ]
    # ZMIANA: EnMAP dopasowujemy do Landsata JUŻ SKORYGOWANEGO. Nocny Landsat (L1GT) sam ma błąd położenia,
    # więc dopasowanie do surowego B7 przeniosłoby ten błąd na EnMAP. Bez udanej rejestracji Landsata - stop.
    shift = corrected_shift if corrected_shift is not None else landsat_shift(landsat_id)
    if shift is None:
        return [
            result(product_id, "EnMAP-night", f"SWIR {wavelength} nm vs Landsat {band.upper()}",
                   "brak udanej rejestracji sparowanego Landsata")
            for wavelength, band in SWIR_TARGETS
        ]
    try:
        rows = []
        for wavelength, landsat_band in SWIR_TARGETS:
            method = f"okno lawy EnMAP {wavelength} nm vs Landsat {landsat_band.upper()} (po korekcie)"
            n_common = 0
            try:
                landsat_swir, _ = warp_to_grid(
                    find_band(landsat_scenes[0], (landsat_band,)), shift[0], shift[1], grid_path
                )
                tiles = pass_l1c_scenes(row) or [enmap_scene]
                enmap_swir, used = read_enmap_pass_band(tiles, wavelength, grid_path)
                zone = (static_mask(str(grid_path)) & (landsat_swir != 0) & (enmap_swir != 0)
                        & np.isfinite(landsat_swir) & np.isfinite(enmap_swir))
                found = hot_window_shift(landsat_swir, enmap_swir, zone)
                # ZMIANA: przesunięcie dotyczy całego przelotu, więc zapisujemy je dla każdego kafla.
                found["uwagi"] = f"{found['uwagi']}; kafle z lawą: {len(used)}/{len(tiles)}"
                rows.extend(
                    result(tile.rsplit("/", 1)[-1], "EnMAP-night", method, **found) for tile in tiles
                )
            except Exception as exc:
                rows.append(
                    result(product_id, "EnMAP-night", method,
                           f"brak zbieżności SWIR: {exc}", n_pikseli=n_common)
                )
        return rows
    except Exception as exc:
        return [
            result(product_id, "EnMAP-night", f"SWIR {wavelength} nm vs Landsat {band.upper()}",
                   f"brak zbieżności SWIR: {exc}")
            for wavelength, band in SWIR_TARGETS
        ]


def register_night_lights(scene: str, grid_path: Path = GRID_PATH) -> dict:
    """Estimate a shift from bright VNIR pixels near fixed, approximate site coordinates."""
    product_id = scene.rsplit("/", 1)[-1]
    method = f"VNIR {LIGHTS_NM} nm fixed-light controls"
    try:
        image = read_enmap_band(scene, LIGHTS_NM, grid_path)
        offsets = []
        strengths = []
        valid_pixel_count = 0
        detected_controls = []
        radius = max(1, int(round(LIGHT_SEARCH_RADIUS_M / 30.0)))
        with rasterio.open(grid_path) as grid:
            transformer = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True)
            x_coords, y_coords = transformer.transform(
                [coord[0] for coord in LIGHT_CONTROLS.values()],
                [coord[1] for coord in LIGHT_CONTROLS.values()],
            )
            transform = grid.transform
            smoothed = gaussian_filter(np.nan_to_num(image), sigma=1.0)
            for (name, _), x, y in zip(LIGHT_CONTROLS.items(), x_coords, y_coords):
                col = int(np.floor((x - transform.c) / transform.a))
                row = int(np.floor((y - transform.f) / transform.e))
                if not (0 <= row < grid.height and 0 <= col < grid.width):
                    continue
                row0, row1 = max(0, row - radius), min(grid.height, row + radius + 1)
                col0, col1 = max(0, col - radius), min(grid.width, col + radius + 1)
                patch = smoothed[row0:row1, col0:col1]
                valid = np.isfinite(image[row0:row1, col0:col1]) & (image[row0:row1, col0:col1] != 0)
                if int(valid.sum()) < 9:
                    continue
                valid_pixel_count += int(valid.sum())
                masked = np.where(valid, patch, -np.inf)
                peak_row, peak_col = np.unravel_index(int(np.argmax(masked)), masked.shape)
                peak_value = float(masked[peak_row, peak_col])
                observed_x = transform.c + (col0 + peak_col + 0.5) * transform.a
                observed_y = transform.f + (row0 + peak_row + 0.5) * transform.e
                offsets.append((float(x - observed_x), float(y - observed_y)))
                strengths.append(peak_value - float(np.median(patch[valid])))
                detected_controls.append(name)
        if len(offsets) < 3:
            return result(product_id, "EnMAP-night", method,
                          f"za mało wykrytych świateł ({len(offsets)}/4); brak wiarygodnego przesunięcia",
                          n_pikseli=valid_pixel_count)
        offset_array = np.asarray(offsets, dtype="float64")
        dx_m, dy_m = np.median(offset_array, axis=0)
        spread_px = float(
            np.median(np.hypot(*(offset_array - np.median(offset_array, axis=0)).T)) / 30.0
        )
        reliability = max(0.0, 1.0 - spread_px / 2.0)
        ok = spread_px < 1.0 and reliability >= MIN_RELIABILITY
        details = f"{len(offsets)}/4 controls; spread={spread_px:.2f} px"
        if strengths:
            details += f"; median local contrast={float(np.median(strengths)):.4g}"
        details += "; controls=" + ", ".join(detected_controls)
        return result(product_id, "EnMAP-night", method, details,
                      dx_m=float(dx_m), dy_m=float(dy_m), reliability=reliability,
                      n_pikseli=valid_pixel_count, status="ok" if ok else "porażka")
    except Exception as exc:
        return result(product_id, "EnMAP-night", method, f"brak zbieżności VNIR: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Register EnMAP scenes (run after register_landsat)")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--day", action="store_true", help="Register daytime EnMAP scenes")
    parser.add_argument("--night-pairs", action="store_true", help="Register paired night EnMAP scenes")
    parser.add_argument("--metadata-summary", action="store_true", help="Summarize geometry fields from night L1C XML")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent EnMAP scene workers")
    # ZMIANA: możliwość podania tej samej referencji co w register_landsat.
    parser.add_argument("--reference", help="gs:// Landsat L2 day scene (domyślnie select_reference_scenes)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("gcsfs").setLevel(logging.WARNING)
    logging.getLogger("fsspec").setLevel(logging.WARNING)
    if args.workers < 1:
        parser.error("--workers must be at least 1")

    if not GRID_PATH.exists():
        build_grid(args.reference)
    if args.metadata_summary:
        LOGGER.info("Wrote EnMAP metadata summary: %s", summarize_night_metadata())
    if args.night_pairs:
        drop_shift_rows("EnMAP-night")
        candidates = find_pair_scenes()
        if SHIFTS_CSV.exists():
            shift_frame = pd.read_csv(SHIFTS_CSV)
            successful_landsat = shift_frame[
                (shift_frame["sensor"] == "Landsat-night") & (shift_frame["status"].isin(LANDSAT_USABLE))
            ]
            landsat_shifts = {
                str(row.product_id): (float(row.dx_m), float(row.dy_m))
                for row in successful_landsat.itertuples()
            }
        else:
            landsat_shifts = {}
        candidates = candidates[candidates["night_id"].isin(landsat_shifts)]
        if args.limit:
            candidates = candidates.head(args.limit)
        LOGGER.info("EnMAP night pairs with successful Landsat registration: %d", len(candidates))
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = {
                executor.submit(
                    register_night_pair,
                    row,
                    GRID_PATH,
                    landsat_shifts[str(row["night_id"])],
                ): row
                for _, row in candidates.iterrows()
            }
            for index, future in enumerate(as_completed(futures), start=1):
                row = futures[future]
                future.result()
                if index == 1 or index % 10 == 0 or index == len(candidates):
                    LOGGER.info("EnMAP night registration %d/%d", index, len(candidates))
        l1c_scenes = list_enmap_scenes("L1C")
        paired_products = {
            resolved.rsplit("/", 1)[-1]
            for _, row in candidates.iterrows()
            if (resolved := resolve_l1c_pair_scene(row, l1c_scenes)) is not None
        }
        night_scenes = [
            scene for scene in l1c_scenes
            if scene.rsplit("/", 1)[-1] in paired_products
        ]
        if args.limit:
            night_scenes = night_scenes[:args.limit]
        LOGGER.info("EnMAP VNIR fixed-light checks: %d scenes", len(night_scenes))
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = {executor.submit(register_night_lights, scene): scene for scene in night_scenes}
            for index, future in enumerate(as_completed(futures), start=1):
                future.result()
                if index == 1 or index % 25 == 0 or index == len(night_scenes):
                    LOGGER.info("EnMAP VNIR progress %d/%d", index, len(night_scenes))

    if args.day:
        # ZMIANA: referencja = ta sama, najlepsza dzienna scena co w register_landsat (wcześniej pierwsza
        # alfabetycznie scena dzienna, bez względu na chmury) oraz maska nodata i lawy dla referencji.
        drop_shift_rows("EnMAP-day")
        reference = args.reference or select_reference_scenes(limit=1)[0]
        nir, _ = warp_to_grid(find_nir(reference), 0.0, 0.0, GRID_PATH)
        ref_mask = (nir != 0) & np.isfinite(nir) & ~static_mask(str(GRID_PATH))
        night = night_products()
        products = day_products()
        enmap_scenes = [scene for scene in list_enmap_scenes("L1C") + list_enmap_scenes("L2A")
                        if scene.rsplit("/", 1)[-1] in products and
                        scene.rsplit("/", 1)[-1] not in night]
        if args.limit:
            enmap_scenes = enmap_scenes[: args.limit]
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = {
                executor.submit(register_day_scene, scene, nir, ref_mask): scene
                for scene in enmap_scenes
            }
            for index, future in enumerate(as_completed(futures), start=1):
                future.result()
                if index == 1 or index % 25 == 0 or index == len(enmap_scenes):
                    LOGGER.info("EnMAP day registration %d/%d", index, len(enmap_scenes))


if __name__ == "__main__":
    main()