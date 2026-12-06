from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import rasterio

from check_bucket import gcs_env, gcs_url
from common import OUT
from download import GCS, gcs

KNOWN = {"DT0000002866": "zły", "DT0000036659": "zły", "DT0000068895": "dobry"}


def head(b, env):
    with rasterio.Env(**env), rasterio.open(gcs_url(f"{GCS['bucket']}/{b.name}")) as s:
        return dict(name=b.name, size=b.size, updated=b.updated, w=s.width, h=s.height, n=s.count, dtype=s.dtypes[0])


def main():
    blobs = [b for b in gcs().list_blobs(prefix=f"{GCS['prefix']}/roi/enmap/") if "SPECTRAL_IMAGE" in b.name]
    print(f"Obrazy spektralne EnMAP w buckecie: {len(blobs)}, czytam same nagłówki...")
    env = gcs_env()
    with ThreadPoolExecutor(8) as ex:
        d = pd.DataFrame(list(ex.map(lambda b: head(b, env), blobs)))
    d["bajty_na_px"] = d["size"] / (d.w * d.h * d.n)
    d["level"] = d.name.str.extract(r"/(L1C|L2A)/")[0]
    d["dzien_uploadu"] = pd.to_datetime(d.updated, utc=True).dt.tz_convert("Europe/Warsaw").dt.date
    OUT.mkdir(exist_ok=True)
    d.sort_values("updated").to_csv(OUT / "enmap_bucket_scan.csv", index=False)

    t = d.groupby(["level", "dzien_uploadu"]).agg(plikow=("name", "size"), bpp_min=("bajty_na_px", "min"),
                                                  bpp_mediana=("bajty_na_px", "median"), bpp_max=("bajty_na_px", "max"))
    print(t.round(3).to_string())
    print("\nZnane przypadki:")
    for k, v in KNOWN.items():
        row = d[d.name.str.contains(k)]
        for r in row.itertuples():
            print(f"  {v:5s} {k}: upload {r.dzien_uploadu}, bajty/px {r.bajty_na_px:.3f}, {r.dtype}")
    print(f"\nTabela: {OUT / 'enmap_bucket_scan.csv'}")


if __name__ == "__main__":
    main()