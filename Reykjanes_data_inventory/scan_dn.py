import argparse
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import rasterio
from rasterio.io import MemoryFile

from common import OUT, ROOT
from download import GCS, gcs

CHECK = ("_B10.TIF", "_B11.TIF", "_B6.TIF", "_B7.TIF", "_SR_B4.TIF", "_SR_B5.TIF", "_SR_B7.TIF", "_ST_B10.TIF")


def dn_max(key):
    with MemoryFile(gcs().blob(key).download_as_bytes(timeout=300)) as mf, mf.open() as src:
        a = src.read(1)
        v = a[a != src.nodata] if src.nodata is not None else a.ravel()
        return int(v.max()) if v.size else -1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()

    m = pd.read_csv(ROOT / "manifest" / "download_manifest.csv")
    m = m[m.sensor != "EnMAP"].copy()
    m["key"] = GCS["prefix"] + "/" + m.dst
    have = {b.name for b in gcs().list_blobs(prefix=f"{GCS['prefix']}/roi/landsat/")}
    m = m[m.key.isin(have)]
    qa = m[m.dst.str.upper().str.endswith("QA_PIXEL.TIF")]
    m = m[m.dst.str.upper().str.endswith(CHECK)].copy()
    print(f"Sprawdzam {len(m)} plików Landsat (pełny odczyt, małe pliki)...")

    with ThreadPoolExecutor(a.workers) as ex:
        m["dn_max"] = list(ex.map(dn_max, m.key))
    m["zly"] = m.dn_max.between(0, 255)
    m["pasmo"] = m.dst.str.extract(r"_((?:SR_|ST_)?B\d+)\.TIF$", expand=False)
    OUT.mkdir(exist_ok=True)
    m.to_csv(OUT / "dn_scan_landsat.csv", index=False)

    print(pd.crosstab([m.day_night, m.pasmo], m.zly.map({True: "zły", False: "ok"})).to_string())
    print("\nZłe pliki wg priorytetu:")
    print(m[m.zly].groupby(["day_night", "priority"]).size().to_string())
    bad = m[m.zly]
    moves = list(bad.key) + list(qa[qa.product_id.isin(set(bad.product_id))].key)
    print(f"\nRazem złych: {len(bad)} z {len(m)}, produktów: {bad.product_id.nunique()}. Tabela: {OUT / 'dn_scan_landsat.csv'}")
    print(f"Do kwarantanny: {len(moves)} plików (złe pasma + QA_PIXEL tych samych produktów)")
    if not a.apply:
        print("Próba na sucho. Żeby przenieść złe pliki do kwarantanny, dodaj --apply.")
        return
    b = gcs()
    for key in moves:
        blob = b.blob(key)
        b.copy_blob(blob, b, key.replace(f"{GCS['prefix']}/", f"{GCS['prefix']}/quarantine/", 1))
        blob.delete()
    print("Przeniesione. Teraz download.py --sensor landsat (pobierze brakujące przez M2M).")


if __name__ == "__main__":
    main()