import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd
from scipy.ndimage import binary_dilation
from scipy.ndimage import shift as nd_shift
from skimage.registration import phase_cross_correlation

from common import OUT, ROOT
from pair_quicklooks import RES, enmap_pass, hot, landsat_pass, lava_zone

MARGIN = 40
UPSAMPLE = 20


def norm(a, mask):
    b = np.nan_to_num(a, nan=np.nanmedian(a)) - np.nanmedian(a)
    top = np.percentile(b[mask], 99) if mask.any() else 1.0
    return np.clip(b / (top if top > 0 else 1.0), 0, 1)


def window(mask, margin=MARGIN):
    rows, cols = np.nonzero(binary_dilation(mask, iterations=margin))
    return slice(rows.min(), rows.max() + 1), slice(cols.min(), cols.max() + 1)


def iou(a, b):
    u = (a | b).sum()
    return float((a & b).sum() / u) if u else np.nan


def estimate(ls, en, zone):
    l_hot, e_hot = hot(ls, zone)[0], hot(en, zone)[0]
    if l_hot.sum() < 20 or e_hot.sum() < 20:
        return dict(status="za mało gorących pikseli")
    win = window(l_hot | e_hot)
    both = np.isfinite(ls[win]) & np.isfinite(en[win])
    ref, mov = norm(ls[win], l_hot[win]), norm(en[win], e_hot[win])
    shift, _, _ = phase_cross_correlation(ref, mov, upsample_factor=UPSAMPLE, normalization=None)
    moved = nd_shift(mov, shift, order=1, cval=0)
    hot_moved = nd_shift(e_hot[win].astype(float), shift, order=1) > 0.5
    r_before = np.corrcoef(ref[both], mov[both])[0, 1]
    r_after = np.corrcoef(ref[both], moved[both])[0, 1]
    return dict(status="ok", dx_m=round(float(shift[1]) * RES, 1), dy_m=round(-float(shift[0]) * RES, 1),
                shift_px=round(float(np.hypot(*shift)), 2), r_before=round(float(r_before), 3), r_after=round(float(r_after), 3),
                iou_before=round(iou(l_hot[win], e_hot[win]), 3), iou_after=round(iou(l_hot[win], hot_moved), 3),
                win_px=int(both.sum()))


def run(p, m, zone):
    en, ls = enmap_pass(m, p.pass_id), landsat_pass(m, p.ls_pass)
    if en is None or ls is None:
        return dict(pair=p.pair, status="brak plików")
    return dict(pair=p.pair, **estimate(ls["b7"], en["r2200"], zone))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", nargs="*", help="np. 05_20220823 14_20230810 (domyślnie wszystkie użyteczne z pairs_review.csv)")
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args()

    m = pd.read_csv(ROOT / "manifest" / "download_manifest.csv")
    auto = pd.read_csv(OUT / "pairs_auto.csv")
    review = pd.read_csv(OUT / "pairs_review.csv", dtype=str)
    useful = set(review[~review.usable_for.fillna("nie").isin(["nie", "kontrola fałszywych alarmów"])].pair)
    todo = auto[auto.pair.isin(a.pairs if a.pairs else useful)]
    zone = lava_zone()

    res = []
    with ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(run, p, m, zone): p.pair for p in todo.itertuples()}
        for f in as_completed(futs):
            try:
                r = f.result()
            except Exception as e:
                r = dict(pair=futs[f], status=f"błąd: {str(e)[:150]}")
            res.append(r)
            print(f"{r['pair']}: " + (f"dx {r['dx_m']} m, dy {r['dy_m']} m, r {r['r_before']}→{r['r_after']}, "
                                      f"IoU {r['iou_before']}→{r['iou_after']}" if r["status"] == "ok" else r["status"]))

    out = pd.DataFrame(res).sort_values("pair")
    out = out.merge(review[["pair", "usable_for"]], on="pair", how="left")
    out.to_csv(OUT / "pair_shifts.csv", index=False)
    ok = out[out.status == "ok"]
    print(f"\nZapisano {OUT / 'pair_shifts.csv'} ({len(ok)} z {len(out)} ok)")
    if len(ok):
        print(f"mediana: dx {ok.dx_m.median():.0f} m, dy {ok.dy_m.median():.0f} m, |przesunięcie| {ok.shift_px.median():.2f} px")


if __name__ == "__main__":
    main()