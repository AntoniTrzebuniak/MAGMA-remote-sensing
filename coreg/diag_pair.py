"""Diagnostyka jednej nocnej pary EnMAP x Landsat: kafle, szew mozaiki i korelacja po przesunięciu."""
from __future__ import annotations

import argparse
import logging

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.ndimage import binary_dilation
from scipy.ndimage import shift as nd_shift
from skimage.registration import phase_cross_correlation

from .grid import GRID_PATH
from .io_gcs import find_band
from .register_enmap import (
    COREG_DIR, HOT_MARGIN_PX, HOT_UPSAMPLE, band_wavelengths, find_pair_scenes, hot_pixels,
    hot_window_shift, landsat_shift, lava_snr, night_landsat_scenes, pass_l1c_scenes, read_enmap_band,
    read_enmap_pass_band, static_mask, unit_scale,
)
from .warp import warp_to_grid

OUT_DIR = COREG_DIR / "diag"


def window_of(reference, moving, zone):
    hot = hot_pixels(reference, zone) | hot_pixels(moving, zone)
    rows, cols = np.nonzero(binary_dilation(hot, iterations=HOT_MARGIN_PX))
    return slice(rows.min(), rows.max() + 1), slice(cols.min(), cols.max() + 1)


def correlate(reference, moving, zone, win):
    ref = unit_scale(reference[win], hot_pixels(reference, zone)[win])
    mov = unit_scale(moving[win], hot_pixels(moving, zone)[win])
    shift, _, _ = phase_cross_correlation(ref, mov, upsample_factor=HOT_UPSAMPLE, normalization=None)
    moved = nd_shift(mov, shift, order=1, cval=0)
    return shift, float(np.corrcoef(ref.ravel(), moved.ravel())[0, 1]), ref, moved


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pass-id", required=True, help="np. DT0000033797")
    parser.add_argument("--wavelength", type=float, default=2200)
    parser.add_argument("--band", default="b7")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    pairs = find_pair_scenes()
    row = pairs[pairs["pass_id"].astype(str).str.contains(args.pass_id)].iloc[0]
    night_id = str(row["night_id"])
    dx, dy = landsat_shift(night_id) or (0.0, 0.0)
    scene = next(s for s in night_landsat_scenes() if s.rsplit("/", 1)[-1] == night_id)
    landsat, _ = warp_to_grid(find_band(scene, (args.band,)), dx, dy, GRID_PATH)
    landsat = landsat.astype("float32")
    tiles = pass_l1c_scenes(row)
    bands = [read_enmap_band(tile, args.wavelength, GRID_PATH) for tile in tiles]
    mosaic = bands[0].copy()
    for band in bands[1:]:
        mosaic = np.where(mosaic != 0, mosaic, band)

    lava = static_mask(str(GRID_PATH))
    zone = lava & (landsat != 0) & (mosaic != 0)
    win = window_of(landsat, mosaic, zone)
    print(f"Landsat {night_id}, korekta dx={dx:.1f} m dy={dy:.1f} m")
    print(f"okno {win[0].stop - win[0].start} x {win[1].stop - win[1].start} px")

    shift, r, ref, moved = correlate(landsat, mosaic, zone, win)
    print(f"mozaika: przesunięcie {shift.round(2)} px, korelacja {r:.3f}")
    for tile, band in zip(tiles, bands):
        name = tile.rsplit("/", 1)[-1]
        wl = band_wavelengths(tile)[int(np.argmin(np.abs(band_wavelengths(tile) - args.wavelength)))]
        covered = band[win] != 0
        hot_here = hot_pixels(mosaic, zone)[win] & covered
        print(f"kafel {name[-45:]}: pasmo {wl:.1f} nm, pokrycie okna {covered.mean():.0%}, "
              f"gorące piksele na kaflu {int(hot_here.sum())}, SNR lawy {lava_snr(band, lava):.1f}")
        tile_zone = zone & (band != 0)
        if hot_pixels(band, tile_zone).sum() >= 20:
            t_shift, t_r, _, _ = correlate(landsat, np.where(band != 0, band, 0), tile_zone, win)
            print(f"   sam kafel: przesunięcie {t_shift.round(2)} px, korelacja {t_r:.3f}")
    if len(bands) > 1:
        both = (bands[0] != 0) & (bands[1] != 0)
        hot = hot_pixels(mosaic, zone)
        common = both & hot
        print(f"pas nakładania kafli: {int(both[win].sum())} px w oknie, w tym gorących {int(common.sum())}")
        if common.sum() >= 5:
            ratio = bands[1][common] / bands[0][common]
            print(f"   kafel2/kafel1 na gorących pikselach: mediana {np.median(ratio):.3f}, "
                  f"rozrzut (IQR) {np.subtract(*np.percentile(ratio, [75, 25])):.3f}")

    chosen, used = read_enmap_pass_band(tiles, args.wavelength, GRID_PATH)
    fixed = hot_window_shift(landsat, chosen, lava & (landsat != 0) & (chosen != 0))
    print(f"jak w register_enmap: kafle {[u.rsplit('/', 1)[-1][-48:-26] for u in used]}, "
          f"status {fixed.get('status', 'porażka')}, korelacja {fixed.get('reliability', 0):.3f}, "
          f"dx={fixed.get('dx_m', 0):.1f} m dy={fixed.get('dy_m', 0):.1f} m ({fixed['uwagi']})")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(2, 3, figsize=(15, 9))
    show = dict(cmap="inferno", vmin=0, vmax=1)
    axes[0, 0].imshow(ref, **show)
    axes[0, 0].set_title(f"Landsat {args.band.upper()} (po korekcie)")
    axes[0, 1].imshow(moved, **show)
    for band, colour in zip(bands, ("cyan", "lime", "white")):
        axes[0, 1].contour(band[win] != 0, levels=[0.5], colors=colour, linewidths=1)
    axes[0, 1].set_title(f"EnMAP mozaika po przesunięciu, r={r:.2f}\n(kontury = zasięg kafli)")
    diff = axes[0, 2].imshow(moved - ref, cmap="RdBu_r", vmin=-0.5, vmax=0.5)
    axes[0, 2].set_title("EnMAP − Landsat (skala 0–1)")
    fig.colorbar(diff, ax=axes[0, 2], shrink=0.7)
    for ax, band, tile in zip(axes[1, :2], bands, tiles):
        ax.imshow(np.where(band[win] != 0, band[win], np.nan), cmap="inferno")
        ax.set_title(f"kafel {tile.rsplit('/', 1)[-1][-48:-26]}")
    axes[1, 2].hexbin(ref.ravel(), moved.ravel(), gridsize=60, bins="log", cmap="viridis")
    axes[1, 2].plot([0, 1], [0, 1], "w--", lw=1)
    axes[1, 2].set_xlabel("Landsat")
    axes[1, 2].set_ylabel("EnMAP")
    axes[1, 2].set_title("piksele okna po przesunięciu")
    for ax in axes.ravel()[:5]:
        ax.set_xticks([])
        ax.set_yticks([])
    fig.tight_layout()
    path = OUT_DIR / f"{args.pass_id}_{args.band}.png"
    fig.savefig(path, dpi=110)
    print(f"zapisano {path}")


if __name__ == "__main__":
    main()