import argparse

import numpy as np
import pandas as pd
import rasterio
from rasterio.warp import transform_geom
from rasterio.windows import Window, from_bounds
from shapely.geometry import shape

from common import ROOT
from download import AOI, BASE_ENV, env_for


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--match", required=True)
    ap.add_argument("--size", type=int, default=200)
    a = ap.parse_args()

    m = pd.read_csv(ROOT / "manifest" / "download_manifest.csv")
    g = m[(m.sensor == "EnMAP") & m.dst.str.contains(a.match) & m.dst.str.contains("SPECTRAL_IMAGE")]
    href = g.href.iloc[0]
    print("Oryginał DLR:", href.rsplit("/", 1)[-1])
    with rasterio.Env(**BASE_ENV, **env_for(href)), rasterio.open(href) as src:
        print(f"  {src.count} pasm, {src.width}x{src.height}, {src.dtypes[0]}, nodata={src.nodata}, "
              f"bloki {src.block_shapes[0]}, {src.tags(ns='IMAGE_STRUCTURE')}")
        win = from_bounds(*shape(transform_geom("EPSG:32627", src.crs, AOI)).bounds, transform=src.transform)
        win = win.round_offsets().round_lengths().intersection(Window(0, 0, src.width, src.height))
        c = Window(win.col_off + win.width // 2 - a.size // 2, win.row_off + win.height // 2 - a.size // 2, a.size, a.size)
        c = c.intersection(Window(0, 0, src.width, src.height))
        for b in (45, 154, 193):
            d = src.read(b, window=c)
            v = d[d != src.nodata] if src.nodata is not None else d.ravel()
            p = np.percentile(v, [0, 50, 99.9, 100]) if v.size else [np.nan] * 4
            print(f"  pasmo {b}: unikalnych={np.unique(d).size}, DN min/p50/p99.9/max = "
                  + " / ".join(f"{x:.0f}" for x in p))


if __name__ == "__main__":
    main()