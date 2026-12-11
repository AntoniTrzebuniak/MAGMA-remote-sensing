import argparse
import re

import numpy as np
import pandas as pd
from affine import Affine
from matplotlib.figure import Figure
from rasterio.io import MemoryFile
from rasterio.warp import Resampling, reproject
from rasterio.windows import from_bounds
from scipy.ndimage import binary_dilation, uniform_filter
from scipy.stats import theilslopes

from common import OUT, ROOT
from download import gcs
from enmap_radiance import band_table
from pair_quicklooks import CRS, GRID, H, LEFT, RES, TOP, W, files, hot, key, lava_zone, mosaic, mtl, read

EDGES = {"L8": {"B6": (1566.50, 1651.22), "B7": (2107.40, 2294.06)},
         "L9": {"B6": (1566.50, 1651.22), "B7": (2105.38, 2294.86)}}
MIN_NM = 1000
MARGIN = 40
SAT_DN = 65535
DIR = OUT / "crosscal"
RING = (10, MARGIN)


def rsr(sat, wl):
    path = ROOT / "ref" / f"rsr_{sat}.csv"
    if path.exists():
        t = pd.read_csv(path)
        return {b: np.interp(wl, t.wavelength_nm, t[b], left=0, right=0) for b in ("B6", "B7")}, "RSR z pliku"
    return {b: ((wl >= lo) & (wl <= hi)).astype(float) for b, (lo, hi) in EDGES[sat].items()}, "prostokąt (krawędzie pasm)"


def landsat(m, ls_pass):
    rows = m[(m.pass_id == ls_pass) & (m.sensor != "EnMAP")]
    rad, sat = {"B6": [], "B7": []}, []
    for _, g in rows.groupby("product_id"):
        get = lambda s: g[g.dst.str.endswith(s)].dst.tolist()
        if not (get("_MTL.txt") and get("_B6.TIF") and get("_B7.TIF")):
            continue
        t = mtl(get("_MTL.txt")[0])
        s = np.zeros((H, W), bool)
        for b in ("B6", "B7"):
            dn = read(get(f"_{b}.TIF")[0])[0]
            s |= dn >= SAT_DN
            n = b[1]
            rad[b].append(dn * t[f"RADIANCE_MULT_BAND_{n}"] + t[f"RADIANCE_ADD_BAND_{n}"])
        sat.append(s)
    if not sat:
        return None
    return {b: mosaic(v) for b, v in rad.items()}, np.logical_or.reduce(sat)


def enmap(m, pass_id, dx, dy, zone):
    bands, sats, table, angles = [], [], None, {}
    for img in files(m, pass_id, "EnMAP", "L1C/.*SPECTRAL_IMAGE"):
        meta = [d for d in files(m, pass_id, "EnMAP", "METADATA") if d.startswith(img.rsplit("/", 1)[0])]
        if not meta:
            continue
        xml = gcs().blob(key(meta[0])).download_as_bytes(timeout=300)
        table = band_table(xml)[0]
        angles = {name: angle(xml.decode(errors="ignore"), tag)
                  for name, tag in (("enmap_across_deg", "acrossOffNadirAngle"), ("enmap_vza_deg", "viewingZenithAngle"))}
        use = table.index[table.wavelength_nm >= MIN_NM].tolist()
        with MemoryFile(gcs().blob(key(img)).download_as_bytes(timeout=900)) as mf, mf.open() as src:
            shifted = Affine.translation(dx, dy) * src.transform
            i2200 = int((table.wavelength_nm - 2200).abs().idxmin())
            r2200 = project(src.read(i2200 + 1).astype(np.float32), shifted, src.crs, table, i2200)
            seed = hot(r2200, zone)[0]
            l, b, r, t = window_bounds(seed if seed.any() else zone)
            win = from_bounds(l - dx - 600, b - dy - 600, r - dx + 600, t - dy + 600, src.transform).round_offsets().round_lengths()
            wtr = Affine.translation(dx, dy) * src.window_transform(win)
            cube, sat = [], np.zeros((H, W), bool)
            for i in use:
                dn = src.read(i + 1, window=win, boundless=True, fill_value=0).astype(np.float32)
                cube.append(project(dn, wtr, src.crs, table, i))
                sat |= project((dn >= SAT_DN).astype(np.float32), wtr, src.crs, None, i) > 0
        bands.append(np.stack(cube))
        sats.append(sat)
    if table is None:
        return None
    cube = bands[0]
    for c in bands[1:]:
        cube = np.where(np.isnan(cube), c, cube)
    tab = table.loc[use].reset_index(drop=True)
    return cube * 1000.0, np.logical_or.reduce(sats), tab, angles


def angle(text, tag):
    hit = re.search(rf"<{tag}>.*?<center[^>]*>([-\d.]+)</center>", text, re.S)
    return round(float(hit.group(1)), 2) if hit else np.nan


def project(dn, transform, crs, table, i):
    a = dn if table is None else np.where(dn > 0, dn * table.gain[i] + table.offset[i], np.nan).astype(np.float32)
    out = np.full((H, W), np.nan, np.float32)
    reproject(a, out, src_transform=transform, src_crs=crs, src_nodata=np.nan, dst_transform=GRID, dst_crs=CRS,
              dst_nodata=np.nan, resampling=Resampling.bilinear if table is not None else Resampling.nearest)
    return out


def window_bounds(mask):
    rows, cols = np.nonzero(binary_dilation(mask, iterations=MARGIN))
    return (LEFT + cols.min() * RES, TOP - (rows.max() + 1) * RES, LEFT + (cols.max() + 1) * RES, TOP - rows.min() * RES)


def plateau(a, zone):
    z = a[np.isfinite(a) & zone]
    if z.size < 10:
        return np.zeros(a.shape, bool)
    top = np.partition(z, -10)[-10]
    return (a >= 0.98 * top) & zone if (z >= 0.98 * top).sum() >= 30 else np.zeros(a.shape, bool)


def ring_stats(a, ring):
    if ring.sum() <= 100:
        return 0.0, np.nan
    v = a[ring]
    med = float(np.median(v))
    return med, float(1.4826 * np.median(np.abs(v - med)))


def stats(x, y, band, scale):
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    if x.size < 20:
        return dict(band=band, scale=scale, n=int(x.size))
    slope, inter, _, _ = theilslopes(y, x)
    strong = (x > np.percentile(x, 50)) & (x > 0)
    return dict(band=band, scale=scale, n=int(x.size), theil_slope=round(float(slope), 3), theil_intercept=round(float(inter), 3),
                r=round(float(np.corrcoef(x, y)[0, 1]), 3), median_ratio=round(float(np.median(y[strong] / x[strong])), 3),
                ratio_mad=round(float(1.4826 * np.median(np.abs(y[strong] / x[strong] - np.median(y[strong] / x[strong])))), 3),
                rel_rmsd=round(float(np.sqrt(np.mean((y - x) ** 2)) / np.mean(x)), 3),
                sum_ratio=round(float(y.sum() / x.sum()), 3),
                rma_slope=round(float(np.sign(np.corrcoef(x, y)[0, 1]) * y.std() / x.std()), 3),
                **halves(x, y))


def halves(x, y):
    key_ = (x + y) / 2
    hi = key_ >= np.median(key_)
    return dict(sum_ratio_bright=round(float(y[hi].sum() / x[hi].sum()), 3),
                sum_ratio_dim=round(float(y[~hi].sum() / x[~hi].sum()), 3))


def dump(pair, sat_id, pix, cube, sel, ring, tab, noise):
    med = np.nanmedian(cube[:, ring], axis=1)
    sigma = 1.4826 * np.nanmedian(np.abs(cube[:, ring] - med[:, None]), axis=1)
    spectra = cube[:, sel] - med[:, None]
    cols = {f"en_{i:03d}": spectra[i] for i in range(len(tab))}
    pd.DataFrame({**pix, **cols}).to_csv(DIR / f"{pair}_pixels.csv", index=False, float_format="%.6g")
    bands = pd.DataFrame(dict(name=[f"en_{i:03d}" for i in range(len(tab))], wavelength_nm=tab.wavelength_nm,
                              fwhm_nm=tab.fwhm_nm, background=med, sigma=sigma))
    extra_rows = pd.DataFrame(dict(name=list(noise), wavelength_nm=np.nan, fwhm_nm=np.nan, background=np.nan,
                                   sigma=list(noise.values())))
    pd.concat([bands, extra_rows]).assign(satellite=sat_id).to_csv(DIR / f"{pair}_bands.csv", index=False)


def block(a, k=3):
    v = uniform_filter(np.nan_to_num(a), k)[k // 2::k, k // 2::k]
    bad = uniform_filter(np.isnan(a).astype(float), k)[k // 2::k, k // 2::k] > 0
    return np.where(bad, np.nan, v)


def run(p, m, shift, zone):
    sat_id = p.ls_pass[:2]
    ls = landsat(m, p.ls_pass)
    en = enmap(m, p.pass_id, shift[0], shift[1], zone)
    if ls is None or en is None:
        return [dict(pair=p.pair, status="brak plików")], None
    (lrad, lsat), (cube, esat, tab, angles) = ls, en
    wl = tab.wavelength_nm.to_numpy()
    resp, rsr_src = rsr(sat_id, wl)
    w = {b: resp[b] * tab.fwhm_nm.to_numpy() for b in resp}
    sim = {b: np.tensordot(w[b], np.nan_to_num(cube), axes=1) / w[b].sum() for b in w}
    i2200 = int(np.abs(wl - 2200).argmin())
    e_hot, l_hot = hot(cube[i2200], zone)[0], hot(lrad["B7"], zone)[0]
    hot_any = e_hot | l_hot
    win = binary_dilation(hot_any, iterations=MARGIN)
    bad = binary_dilation(lsat | esat | plateau(cube[i2200], zone) | plateau(lrad["B7"], zone), iterations=1)
    valid = np.isfinite(cube).all(axis=0) & np.isfinite(lrad["B6"]) & np.isfinite(lrad["B7"])
    bad |= ~valid
    if (hot_any & ~bad).sum() < 20:
        return [dict(pair=p.pair, status="za mało gorących, nienasyconych pikseli")], None
    rows, extra, noise = [], {}, {}
    ring = valid & binary_dilation(hot_any, iterations=RING[1]) & ~binary_dilation(hot_any, iterations=RING[0])
    sel = hot_any & ~bad
    pix = dict(row=np.nonzero(sel)[0], col=np.nonzero(sel)[1], e_hot=e_hot[sel], l_hot=l_hot[sel])
    for b in ("B6", "B7"):
        (lb, ls_sigma), (eb, en_sigma) = ring_stats(lrad[b], ring), ring_stats(sim[b], ring)
        x, y = lrad[b] - lb, sim[b] - eb
        pix[f"ls_{b}"], pix[f"en_{b}"] = x[sel], y[sel]
        noise[f"ls_{b}"], noise[f"en_{b}"] = ls_sigma, en_sigma
        area = win & ~bad
        total = round(float(y[area].sum() / x[area].sum()), 3)
        rows.append(dict(stats(x[sel], y[sel], b, "30 m"), total_ratio=total))
        xb, yb = block(np.where(area, x, np.nan)), block(np.where(area, y, np.nan))
        hb = block(hot_any.astype(float)) > 0
        rows.append(dict(stats(xb[hb], yb[hb], b, "90 m (3x3)"), total_ratio=total))
        extra[b] = (x[sel], y[sel])
    dump(p.pair, sat_id, pix, cube, sel, ring, tab, noise)
    for r in rows:
        r.update(pair=p.pair, satellite=sat_id, dx_m=shift[0], dy_m=shift[1], rsr=rsr_src, status="ok",
                 n_saturated=int((bad & hot_any).sum()), dt_h=p.night_dt_h, **angles)
    top = hot_any & ~bad & (cube[i2200] >= np.nanpercentile(cube[i2200][hot_any & ~bad], 90))
    spec = dict(wl=wl, en=np.nanmedian(cube[:, top], axis=1),
                ls={b: float(np.nanmedian(lrad[b][top])) for b in ("B6", "B7")}, edges=EDGES[sat_id])
    return rows, (extra, spec)


def plot(pair, extra, spec):
    fig = Figure(figsize=(15, 4.6))
    ax = fig.subplots(1, 3)
    for j, b in enumerate(("B6", "B7")):
        x, y = extra[b]
        ax[j].scatter(x, y, s=4, alpha=0.4)
        lim = [0, max(np.nanpercentile(x, 99.5), np.nanpercentile(y, 99.5)) * 1.05]
        ax[j].plot(lim, lim, "k--", lw=0.8)
        ax[j].set_xlim(lim)
        ax[j].set_ylim(lim)
        ax[j].set_xlabel(f"Landsat {b} [W m⁻² sr⁻¹ µm⁻¹]")
        ax[j].set_ylabel(f"EnMAP jako {b} [W m⁻² sr⁻¹ µm⁻¹]")
        ax[j].set_title(f"{pair}: {b}, piksele gorące (tło odjęte)", fontsize=9)
    ax[2].plot(spec["wl"], spec["en"], lw=1, label="EnMAP (mediana 10% najgorętszych)")
    for b, (lo, hi) in spec["edges"].items():
        ax[2].errorbar((lo + hi) / 2, spec["ls"][b], xerr=(hi - lo) / 2, fmt="o", color="C3", capsize=3)
    ax[2].axvspan(1340, 1460, color="0.9")
    ax[2].axvspan(1790, 1960, color="0.9")
    ax[2].set_xlabel("długość fali [nm]")
    ax[2].set_ylabel("radiancja [W m⁻² sr⁻¹ µm⁻¹]")
    ax[2].set_title("widmo EnMAP i Landsat B6/B7 (czerwone)", fontsize=9)
    ax[2].legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(DIR / f"{pair}.png", dpi=120)


def main():
    global DIR, RING
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", nargs="*", help="np. 05_20220823 (domyślnie pary 'radiometria' z pairs_review.csv)")
    ap.add_argument("--ring", nargs=2, type=int, default=list(RING), metavar=("OD", "DO"),
                    help=f"pierścień tła w pikselach od gorących pikseli (domyślnie 10 40, maks. {MARGIN})")
    ap.add_argument("--suffix", default="", help="dopisek do folderu wyników, np. _ring20 -> out/crosscal_ring20")
    a = ap.parse_args()
    if not 0 <= a.ring[0] < a.ring[1] <= MARGIN:
        ap.error(f"--ring: potrzebne 0 <= OD < DO <= {MARGIN}")
    RING, DIR = tuple(a.ring), OUT / f"crosscal{a.suffix}"
    DIR.mkdir(parents=True, exist_ok=True)

    m = pd.read_csv(ROOT / "manifest" / "download_manifest.csv")
    auto = pd.read_csv(OUT / "pairs_auto.csv")
    review = pd.read_csv(OUT / "pairs_review.csv", dtype=str)
    shifts = pd.read_csv(OUT / "pair_shifts.csv").set_index("pair")
    chosen = a.pairs or review[review.usable_for.fillna("").str.startswith("radiometria")].pair.tolist()
    zone = lava_zone()

    rows = []
    for p in auto[auto.pair.isin(chosen)].itertuples():
        ok = p.pair in shifts.index and shifts.loc[p.pair, "status"] == "ok"
        shift = (float(shifts.loc[p.pair, "dx_m"]), float(shifts.loc[p.pair, "dy_m"])) if ok else (0.0, 0.0)
        try:
            res, fig = run(p, m, shift, zone)
        except Exception as e:
            res, fig = [dict(pair=p.pair, status=f"błąd: {str(e)[:150]}")], None
        rows += res
        if fig:
            plot(p.pair, *fig)
        for r in res:
            print(f"{p.pair} {r.get('band', '')} {r.get('scale', '')}: " +
                  (f"n {r['n']}, r {r.get('r')}, suma EnMAP/LS {r.get('sum_ratio')}, RMA {r.get('rma_slope')}, "
                   f"całe okno {r.get('total_ratio')}, kąt EnMAP {r.get('enmap_across_deg')}°"
                   if r["status"] == "ok" else r["status"]) + ("" if ok else " (BEZ korekty przesunięcia)"))

    out = pd.DataFrame(rows)
    out.to_csv(DIR / "summary.csv", index=False)
    print(f"\nZapisano {DIR / 'summary.csv'} i wykresy w {DIR}")


if __name__ == "__main__":
    main()