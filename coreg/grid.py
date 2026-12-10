from __future__ import annotations

import argparse
import logging
import re
from pathlib import Path

import rasterio
from rasterio.transform import from_origin

from .io_gcs import find_qa, find_thermal_l2, list_scenes, open_raster

from importlib import import_module

LOGGER = logging.getLogger(__name__)
COREG_DIR = Path(__file__).resolve().parent
GRID_PATH = COREG_DIR / "grid.tif"
PIXEL_SIZE = 30.0


def _roi_utm():
    common = import_module("Reykjanes_data_inventory.common")
    return common.ROI_UTM


def compute_grid(reference_scene: str | None = None) -> dict:
    roi = _roi_utm().buffer(2000)
    minx, miny, maxx, maxy = roi.bounds

    if reference_scene is None:
        scene = select_reference_scenes(limit=1)[0]
    else:
        scene = reference_scene

    thermal = find_thermal_l2(scene)
    with open_raster(thermal) as src:
        ref_transform = src.transform
    # Snap both corners to pixel multiples that start at the reference scene origin.
    origin_x = ref_transform.c + (minx - ref_transform.c) // PIXEL_SIZE * PIXEL_SIZE
    origin_y = ref_transform.f + ((maxy - ref_transform.f) + PIXEL_SIZE - 1) // PIXEL_SIZE * PIXEL_SIZE
    width = int((maxx - origin_x) / PIXEL_SIZE + 0.999999)
    height = int((origin_y - miny) / PIXEL_SIZE + 0.999999)
    origin_y = origin_y

    transform = from_origin(origin_x, origin_y, PIXEL_SIZE, PIXEL_SIZE)
    profile = {
        "driver": "GTiff",
        "dtype": "uint8",
        "count": 1,
        "width": width,
        "height": height,
        "crs": "EPSG:32627",
        "transform": transform,
        "compress": "DEFLATE",
        "nodata": 0,
    }
    return profile


def build_grid(reference_scene: str | None = None, output: str | Path = GRID_PATH) -> tuple[Path, dict]:
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    profile = compute_grid(reference_scene)
    import numpy as np
    with rasterio.open(output, "w", **profile) as dst:
        dst.write(np.zeros((1, profile["height"], profile["width"]), dtype="uint8"))
    LOGGER.info("Wrote %s (%dx%d)", output, profile["width"], profile["height"])
    return output, profile


def rank_reference_scenes() -> list[tuple[str, float]]:
    """Rank all winter Landsat L2 day scenes by their sampled QA bad-pixel fraction."""
    scenes = list_scenes("day", "landsat")
    candidates = []
    for scene in scenes:
        name = scene.rsplit("/", 1)[-1]
        match = re.search(r"_(20\d{2})(\d{2})\d{2}_", name)
        if not match:
            continue
        month_no = int(match.group(2))
        if month_no in (11, 12, 1, 2, 3):
            candidates.append((name, scene))
    measured = []
    bad_bits = sum(1 << bit for bit in range(6))
    for name, scene in candidates:
        try:
            qa = find_qa(scene)
            with open_raster(qa) as src:
                data = src.read(1, out_shape=(1, max(1, src.height // 8), max(1, src.width // 8)))
            cloud = float(((data & bad_bits) != 0).mean())
        except (OSError, rasterio.errors.RasterioError, FileNotFoundError) as exc:
            LOGGER.warning("Skipping reference candidate %s: %s", name, exc)
            continue
        measured.append((cloud, name, scene))
    measured.sort(key=lambda x: (x[0], x[1]))
    if not measured:
        raise RuntimeError("No daily Landsat L2 scenes found")
    return [(scene, cloud) for cloud, _, scene in measured]


def select_reference_scenes(limit: int = 2) -> list[str]:
    """Return the clearest winter Landsat L2 scenes, ordered by QA cloud burden."""
    return [scene for scene, _ in rank_reference_scenes()[:limit]]


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the shared 30 m Reykjanes grid")
    parser.add_argument("--reference", help="gs:// Landsat day scene")
    parser.add_argument("--output", default=str(GRID_PATH))
    parser.add_argument("--list-references", action="store_true", help="Rank all winter L2 scenes by QA")
    parser.add_argument("--limit", type=int, default=5, help="Number of ranked scenes to print")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.list_references:
        for scene, cloud in rank_reference_scenes()[:args.limit]:
            print(f"{cloud:.2%}\t{scene}")
    if not args.list_references or args.reference:
        build_grid(args.reference, args.output)


if __name__ == "__main__":
    main()
