
from __future__ import annotations

import argparse
import csv
import logging
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
from google.cloud import storage
from rasterio.enums import Resampling
from rasterio.warp import reproject

from .grid import GRID_PATH, build_grid, select_reference_scenes
from .io_gcs import BUCKET, PROJECT, find_band, find_nir, gcs_env, gcs_url, list_objects
# ZMIANA: dopasowanie i maska lawy z register_landsat - jedna, przetestowana implementacja dla obu sensorów
# (subpiksel, poprawny znak osi Y, sensowna reliability). Usunięta stąd lokalna funkcja phase_band.
from .register_landsat import MIN_RELIABILITY, phase_shift, static_mask
from .warp import warp_to_grid

LOGGER = logging.getLogger(__name__)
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
SWIR_NM = 2200
MIN_PIXELS = 1000


def read_xml(path: str) -> bytes:
    # ZMIANA: odczyt XML przez google-cloud-storage (to samo ADC co reszta pakietu).
    # Wcześniej fsspec z gs://, co wymaga dodatkowego pakietu gcsfs, którego nie ma w środowisku.
    if path.startswith("gs://"):
        name = path.removeprefix(f"gs://{BUCKET}/")
        return storage.Client(project=PROJECT).bucket(BUCKET).blob(name).download_as_bytes()
    return Path(path).read_bytes()


def metadata_xml(scene: str) -> str:
    # ZMIANA: szukamy dokładnie pliku METADATA.XML. find_metadata brał pierwszy lepszy .xml w folderze.
    for obj in list_objects(scene):
        if obj.upper().endswith("METADATA.XML"):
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
    SHIFTS_CSV.parent.mkdir(parents=True, exist_ok=True)
    exists = SHIFTS_CSV.exists()
    with SHIFTS_CSV.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=SHIFT_COLUMNS)
        if not exists:
            writer.writeheader()
        writer.writerow({column: row.get(column, "") for column in SHIFT_COLUMNS})


def enmap_spectral_url(scene: str) -> str:
    for obj in list_objects(scene):
        if "SPECTRAL_IMAGE" in obj.upper():
            return obj
    raise FileNotFoundError(f"No EnMAP SPECTRAL_IMAGE in {scene}")


def read_enmap_band(scene: str, wavelength_nm: float, grid_path: Path) -> np.ndarray:
    # ZMIANA: numer pasma = najbliższa prawdziwa długość fali z METADATA (patrz band_wavelengths).
    band = int(np.argmin(np.abs(band_wavelengths(scene) - wavelength_nm))) + 1
    with rasterio.Env(**gcs_env()), rasterio.open(gcs_url(enmap_spectral_url(scene))) as src, \
            rasterio.open(grid_path) as grid:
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
    objects = list_objects(f"{PREFIX}/roi/enmap/{level}/")
    return sorted({obj.rsplit("/", 1)[0] for obj in objects})


def night_products() -> set[str]:
    # ZMIANA: lista nocnych produktów EnMAP z manifestu. W buckecie dzień i noc leżą w tym samym folderze
    # roi/enmap/<poziom>/, a nocna scena w NIR to sam szum - nie ma sensu jej rejestrować trybem dziennym.
    manifest = pd.read_csv(INVENTORY / "manifest" / "download_manifest.csv")
    night = manifest[(manifest["sensor"] == "EnMAP") & (manifest["day_night"] == "night")]
    return set(night["product_id"])


def landsat_shift(product_id: str) -> tuple[float, float] | None:
    # ZMIANA: korekta sparowanego Landsata z shifts.csv (tylko status "ok").
    if not SHIFTS_CSV.exists():
        return None
    frame = pd.read_csv(SHIFTS_CSV)
    hit = frame[(frame["product_id"] == product_id) & (frame["status"] == "ok")]
    return None if hit.empty else (float(hit.iloc[-1]["dx_m"]), float(hit.iloc[-1]["dy_m"]))


def find_pair_scenes(limit: int | None = None) -> pd.DataFrame:
    frame = pd.read_csv(INVENTORY / "out" / "pairs_hsi_landsat.csv")
    # ZMIANA: tylko pary EnMAP noc x Landsat noc z |Δt| <= 6 h - te same 37 par co w przeglądzie
    # (wcześniej wszystkie nocne wiersze, także PRISMA i pary odległe o kilka dni).
    frame = frame[(frame["sensor"] == "EnMAP") & (frame["day_night"] == "night")
                  & (frame["night_dt_h"].abs() <= 6)].copy()
    if limit:
        frame = frame.head(limit)
    return frame


def register_night_pair(row: pd.Series, grid_path: Path = GRID_PATH) -> dict:
    """Match an EnMAP night product to the co-registered paired Landsat using SWIR hot features."""
    product_id = str(row["product_id"])
    method = f"phase_cross_correlation SWIR {SWIR_NM} nm vs Landsat B7 (po korekcie)"
    enmap_scenes = [scene for scene in list_enmap_scenes("L1C") if product_id in scene]
    if not enmap_scenes:
        enmap_scenes = [scene for scene in list_enmap_scenes("L2A") if product_id in scene]
    if not enmap_scenes:
        return result(product_id, "EnMAP-night", method, "nie znaleziono sceny EnMAP w buckecie")

    landsat_id = str(row["night_id"])
    landsat_scenes = sorted({obj.rsplit("/", 1)[0] for obj in list_objects(f"{PREFIX}/roi/landsat/night/")
                             if landsat_id in obj})
    if not landsat_scenes:
        return result(product_id, "EnMAP-night", method, "nie znaleziono sparowanego nocnego Landsata")
    # ZMIANA: EnMAP dopasowujemy do Landsata JUŻ SKORYGOWANEGO. Nocny Landsat (L1GT) sam ma błąd położenia,
    # więc dopasowanie do surowego B7 przeniosłoby ten błąd na EnMAP. Bez udanej rejestracji Landsata - stop.
    shift = landsat_shift(landsat_id)
    if shift is None:
        return result(product_id, "EnMAP-night", method,
                      "brak udanej rejestracji sparowanego Landsata (najpierw register_landsat)")
    try:
        # ZMIANA: B7 przesunięty o korektę Landsata (wcześniej 0, 0).
        landsat_swir, _ = warp_to_grid(find_band(landsat_scenes[0], ("b7",)), shift[0], shift[1], grid_path)
        enmap_swir = read_enmap_band(enmap_scenes[0], SWIR_NM, grid_path)
        # ZMIANA: bez maski lawy - w nocy to właśnie gorąca lawa jest jedynym wspólnym elementem obu obrazów.
        ref_mask = (landsat_swir != 0) & np.isfinite(landsat_swir)
        mov_mask = (enmap_swir != 0) & np.isfinite(enmap_swir)
        return match(product_id, "EnMAP-night", method, landsat_swir, enmap_swir, ref_mask, mov_mask)
    except Exception as exc:
        return result(product_id, "EnMAP-night", method, f"brak zbieżności SWIR: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Register EnMAP scenes (run after register_landsat)")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--day", action="store_true", help="Register daytime EnMAP scenes")
    parser.add_argument("--night-pairs", action="store_true", help="Register paired night EnMAP scenes")
    # ZMIANA: możliwość podania tej samej referencji co w register_landsat.
    parser.add_argument("--reference", help="gs:// Landsat L2 day scene (domyślnie select_reference_scenes)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if not GRID_PATH.exists():
        build_grid(args.reference)
    if args.night_pairs:
        for _, row in find_pair_scenes(args.limit).iterrows():
            register_night_pair(row)

    if args.day:
        # ZMIANA: referencja = ta sama, najlepsza dzienna scena co w register_landsat (wcześniej pierwsza
        # alfabetycznie scena dzienna, bez względu na chmury) oraz maska nodata i lawy dla referencji.
        reference = args.reference or select_reference_scenes(limit=1)[0]
        nir, _ = warp_to_grid(find_nir(reference), 0.0, 0.0, GRID_PATH)
        ref_mask = (nir != 0) & np.isfinite(nir) & ~static_mask(str(GRID_PATH))
        night = night_products()
        enmap_scenes = [scene for scene in list_enmap_scenes("L1C") + list_enmap_scenes("L2A")
                        if scene.rsplit("/", 1)[-1] not in night]
        if args.limit:
            enmap_scenes = enmap_scenes[: args.limit]
        for scene in enmap_scenes:
            register_day_scene(scene, nir, ref_mask)


if __name__ == "__main__":
    main()