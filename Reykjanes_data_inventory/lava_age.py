import argparse
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.ops import unary_union

from common import ROI_UTM, ROOT

REF = ROOT / "ref"
GPKG = REF / "lava_outlines.gpkg"
COREG_GRID = ROOT.parent / "coreg" / "grid.tif"


def grid_profile(path, from_roi):
    if path.exists() and not from_roi:
        with rasterio.open(path) as g:
            return dict(crs=g.crs, transform=g.transform, width=g.width, height=g.height), str(path)
    if not from_roi:
        raise SystemExit(f"Brak siatki {path}. Zbuduj ją: (w głównym folderze repo) python -m coreg.grid "
                         "albo uruchom ten skrypt z --from-roi (siatka tymczasowa).")
    l, b, r, t = ROI_UTM.buffer(2000).bounds
    left, top = np.floor(l / 30) * 30, np.ceil(t / 30) * 30
    w, h = int(np.ceil((r - left) / 30)), int(np.ceil((top - b) / 30))
    return dict(crs="EPSG:32627", transform=from_origin(left, top, 30, 30), width=w, height=h), "ROI+2 km (tymczasowa)"


def load_outlines(crs):
    lava = gpd.read_file(GPKG, layer="outlines").to_crs(crs)
    lava["start_date"] = pd.to_datetime(lava.start_date)
    lava["end_date"] = pd.to_datetime(lava.end_date)
    lava = lava.sort_values("start_date").reset_index(drop=True)
    lava["id"] = np.arange(1, len(lava) + 1)
    return lava


def age_map(lava, g, until=None):
    sel = lava if until is None else lava[lava.start_date <= pd.Timestamp(until)]
    shape = (g["height"], g["width"])
    if sel.empty:
        return np.zeros(shape, np.uint8)
    return rasterize(((geom, i) for geom, i in zip(sel.geometry, sel.id)), out_shape=shape,
                     transform=g["transform"], fill=0, dtype="uint8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--grid", default=str(COREG_GRID))
    ap.add_argument("--from-roi", action="store_true")
    ap.add_argument("--bg-inner", type=float, default=300)
    ap.add_argument("--bg-outer", type=float, default=1000)
    a = ap.parse_args()

    g, grid_name = grid_profile(Path(a.grid), a.from_roi)
    shape = (g["height"], g["width"])
    lava = load_outlines(g["crs"])
    age = age_map(lava, g)
    count = np.zeros(shape, np.uint8)
    for geom in lava.geometry:
        count += rasterize([(geom, 1)], out_shape=shape, transform=g["transform"], fill=0, dtype="uint8")

    mask = gpd.read_file(GPKG, layer="mask_coreg").to_crs(g["crs"])
    union = unary_union(lava.geometry)
    ring = union.buffer(a.bg_outer).difference(union.buffer(a.bg_inner)).difference(unary_union(mask.geometry))
    background = rasterize([(ring, 1)], out_shape=shape, transform=g["transform"], fill=0, dtype="uint8") \
        if not ring.is_empty else np.zeros(shape, np.uint8)

    out = REF / "lava_age.tif"
    prof = dict(driver="GTiff", dtype="uint8", count=3, nodata=None, compress="DEFLATE", **g)
    with rasterio.open(out, "w", **prof) as o:
        o.write(np.stack([age, count, background]))
        for i, d in enumerate(["event_id (ostatnia erupcja nad pikselem, 0 = brak lawy)",
                               "n_eruptions (ile erupcji przykryło piksel)",
                               f"background ({a.bg_inner:.0f}-{a.bg_outer:.0f} m od lawy, poza mask_coreg)"], 1):
            o.set_band_description(i, d)
        o.update_tags(GRID=grid_name, SOURCE="ref/lava_outlines.gpkg (outlines, mask_coreg)",
                      LEGEND="ref/lava_age_legend.csv")

    lava["px_visible"] = [int((age == i).sum()) for i in lava.id]
    lava["km2_visible"] = (lava.px_visible * abs(g["transform"].a * g["transform"].e) / 1e6).round(2)
    lava["km2_full"] = (lava.geometry.area / 1e6).round(2)
    lava["thickness_m"] = (lava.km3 / lava.km2 * 1000).round(1)
    leg = lava[["id", "event", "start_date", "end_date", "km2", "km2_full", "km2_visible", "km3", "thickness_m"]]
    leg.assign(start_date=leg.start_date.dt.date, end_date=leg.end_date.dt.date).to_csv(REF / "lava_age_legend.csv", index=False)

    print(f"Siatka: {grid_name}, {g['width']}x{g['height']} px")
    print(leg.to_string(index=False))
    print(f"\nPiksele lawy: {(age > 0).sum()}, tła: {background.sum()}, nakładające się (>1 erupcja): {(count > 1).sum()}")
    print(f"Zapisano: {out} i {REF / 'lava_age_legend.csv'}")


if __name__ == "__main__":
    main()