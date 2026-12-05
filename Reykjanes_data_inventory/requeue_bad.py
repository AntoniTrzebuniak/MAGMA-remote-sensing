import argparse
import glob

import pandas as pd

from common import OUT, ROOT
from download import GCS, gcs

CORE = r"(DT\d+_\d{8}T\d{6}Z_\d{3})"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--extra", nargs="*", default=[])
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()

    failed = pd.concat([pd.read_csv(f) for f in glob.glob(str(OUT / "enmap_radiance_failed_*.csv"))], ignore_index=True)
    failed = failed[failed.error.str.contains("DN max", na=False)]
    cores = set(failed.product_id.str.extract(CORE)[0]) | set(a.extra)

    m = pd.read_csv(ROOT / "manifest" / "download_manifest.csv")
    m = m[(m.sensor == "EnMAP") & m.dst.str.contains("SPECTRAL_IMAGE")].copy()
    m["core"] = m.product_id.str.extract(CORE)[0]
    sel = m[m.core.isin(cores)]
    have = {b.name for b in gcs().list_blobs(prefix=f"{GCS['prefix']}/")}

    moves, deletes = [], []
    for r in sel.itertuples():
        key = f"{GCS['prefix']}/{r.dst}"
        if key in have:
            moves.append((key, f"{GCS['prefix']}/quarantine/{r.dst}"))
        if r.level == "L1C":
            rad = f"{GCS['prefix']}/derived/enmap_radiance/L1C/{r.product_id}_RADIANCE.TIF"
            if rad in have:
                deletes.append(rad)

    print(f"Uszkodzone produkty (rdzenie DT): {len(cores)}")
    print(pd.crosstab([sel.level, sel.day_night], sel.priority, margins=True, margins_name="razem").to_string())
    print(f"\nDo kwarantanny: {len(moves)} obrazów, do usunięcia: {len(deletes)} starych plików radiancji")
    if not a.apply:
        print("Próba na sucho. Żeby wykonać, dodaj --apply.")
        return
    b = gcs()
    for src, dst in moves:
        blob = b.blob(src)
        b.copy_blob(blob, b, dst)
        blob.delete()
    for key in deletes:
        b.blob(key).delete()
    print("Gotowe. Teraz: download.py (pobierze brakujące obrazy), potem enmap_radiance.py bez --overwrite.")


if __name__ == "__main__":
    main()