import argparse
import re
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd
import rasterio
from rasterio.io import MemoryFile

from common import ROOT
from download import GCS, gcs
from enmap_radiance import band_table


def key(dst):
    return f"{GCS['prefix']}/{dst}"


def stats(name, a, nodata):
    v = a.astype(np.float64)
    nd = (a == nodata) if nodata is not None else np.zeros(a.shape, bool)
    good = v[~nd]
    print(f"  {name}: nodata={nodata}, nodata%={100 * nd.mean():.1f}, zera%={100 * (a == 0).mean():.1f}, "
          f"unikalnych={np.unique(a).size}")
    if good.size:
        p = np.percentile(good, [0, 1, 50, 99, 99.9, 100])
        print("    DN min/p1/p50/p99/p99.9/max:", " / ".join(f"{x:.0f}" for x in p))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--match", default="DT0000002866")
    a = ap.parse_args()

    m = pd.read_csv(ROOT / "manifest" / "download_manifest.csv")
    g = m[(m.sensor == "EnMAP") & (m.level == "L1C") & m.dst.str.contains(a.match)]
    img = g[g.dst.str.contains("SPECTRAL_IMAGE")].dst.iloc[0]
    xml = g[g.dst.str.contains("METADATA")].dst.iloc[0]
    print("Obraz:", img.rsplit("/", 1)[-1])

    raw = gcs().blob(key(xml)).download_as_bytes(timeout=300)
    table, sun, unit = band_table(raw)
    print(f"\nMETADATA: {len(table)} pasm z GainOfBand, wysokość Słońca {sun}, jednostka wg skryptu: '{unit}'")
    for nm in (650, 1650, 2200):
        i = int((table.wavelength_nm - nm).abs().idxmin())
        r = table.iloc[i]
        print(f"  ~{nm} nm -> pasmo {i + 1}: {r.wavelength_nm:.1f} nm, gain={r.gain:.6g}, offset={r.offset:.6g}")
    print(f"  gain min/max: {table.gain.min():.6g} / {table.gain.max():.6g}, "
          f"offset min/max: {table.offset.min():.6g} / {table.offset.max():.6g}")

    text = raw.decode("utf-8", errors="replace")
    hits = sorted(set(re.findall(r"<([A-Za-z_:]*(?:[Uu]nit|[Rr]adiance|[Ss]cal)[A-Za-z_]*)[ >]", text)))
    print("  znaczniki z 'unit/radiance/scal' w nazwie:", hits[:30])
    for h in hits[:15]:
        mm = re.search(rf"<{h}[^>]*>([^<]{{0,80}})<", text)
        if mm:
            print(f"    <{h}> = {mm.group(1).strip()!r}")
    attrs = sorted(set(re.findall(r'unit="([^"]+)"', text)))
    print("  atrybuty unit=:", attrs[:20])
    root = ET.fromstring(raw)
    for el in root.iter():
        el.tag = el.tag.split("}")[-1]
    for t in ("processingLevel", "productType", "nativeFormat"):
        e = next(root.iter(t), None)
        if e is not None and e.text:
            print(f"  {t}: {e.text.strip()}")

    print("\nDN w wycinku z bucketa:")
    with MemoryFile(gcs().blob(key(img)).download_as_bytes(timeout=600)) as mf, mf.open() as src:
        print(f"  {src.count} pasm, {src.width}x{src.height}, {src.dtypes[0]}, nodata={src.nodata}")
        for nm in (650, 1650, 2200):
            i = int((table.wavelength_nm - nm).abs().idxmin())
            stats(f"~{nm} nm (pasmo {i + 1})", src.read(i + 1), src.nodata)


if __name__ == "__main__":
    main()