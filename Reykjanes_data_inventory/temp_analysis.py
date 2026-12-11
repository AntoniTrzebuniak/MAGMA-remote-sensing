import argparse

import numpy as np
import pandas as pd
from matplotlib.figure import Figure
from scipy.stats import linregress

from common import OUT, ROOT
from hot_fit import DIR, SIGMA_SB, PIX_AREA, T_GRID, WINDOWS, band_planck, full_fit, planck, two_band

N_BOOT = 500
ALT_WINDOWS = {"czyste": WINDOWS["czyste"], "wąskie": [(1560, 1750), (2100, 2300)],
               "szersze": [(1500, 1780), (2080, 2360)]}
METHODS = ("full", "en2", "ls2")


def load(pair):
    px = pd.read_csv(DIR / f"{pair}_pixels.csv")
    bd = pd.read_csv(DIR / f"{pair}_bands.csv").set_index("name")
    rsr = pd.read_csv(ROOT / "ref" / f"rsr_{bd.satellite.iloc[0]}.csv")
    en = bd[bd.index.str.match(r"en_\d{3}$")]
    return px, bd, en, band_planck(rsr, "B6"), band_planck(rsr, "B7")


def temps(px, bd, en, b6, b7, windows, ii, shift=0.0):
    wl, sig = en.wavelength_nm.to_numpy(), en.sigma.to_numpy()
    use = np.any([(wl >= lo) & (wl <= hi) for lo, hi in windows], axis=0) & (sig > 0)
    spec = px[en.index[use]].to_numpy()[ii] + shift * sig[use]
    t_full, f_full, _ = full_fit(spec.sum(axis=0)[None], sig[use] * np.sqrt(len(ii)), planck(wl[use], T_GRID))
    out = {"T_full": t_full[0], "VRP_full": SIGMA_SB * t_full[0] ** 4 * f_full[0] * 0.95 * PIX_AREA / 1e6}
    for src, tag in (("en", "en2"), ("ls", "ls2")):
        l6 = px[f"{src}_B6"].to_numpy()[ii].sum() + shift * bd.loc[f"{src}_B6", "sigma"] * len(ii)
        l7 = px[f"{src}_B7"].to_numpy()[ii].sum() + shift * bd.loc[f"{src}_B7", "sigma"] * len(ii)
        t = two_band(np.array([l6]), np.array([l7]), b6, b7)[0][0]
        out[f"T_{tag}"] = t
        out[f"VRP_{tag}"] = SIGMA_SB * t ** 4 * PIX_AREA * l7 / np.interp(t, T_GRID, b7) / 1e6
        out[f"R_{src}"] = l7 / l6
    return out


def analyse(pair):
    px, bd, en, b6, b7 = load(pair)
    idx = np.arange(len(px))
    base = temps(px, bd, en, b6, b7, ALT_WINDOWS["czyste"], idx)
    rng = np.random.default_rng(0)
    boots = pd.DataFrame([temps(px, bd, en, b6, b7, ALT_WINDOWS["czyste"], rng.choice(idx, len(idx)))
                          for _ in range(N_BOOT)])
    row = dict(pair=pair, n_pix=len(px))
    for m in METHODS:
        row[f"T_{m}"] = round(base[f"T_{m}"], 1)
        row[f"T_{m}_lo"], row[f"T_{m}_hi"] = np.round(np.nanpercentile(boots[f"T_{m}"], [2.5, 97.5]), 1)
        row[f"VRP_{m}_MW"] = round(base[f"VRP_{m}"], 3)
    d = boots.T_ls2 - boots.T_en2
    row["dT_ls_en"] = round(base["T_ls2"] - base["T_en2"], 1)
    row["dT_ls_en_lo"], row["dT_ls_en_hi"] = np.round(np.nanpercentile(d, [2.5, 97.5]), 1)
    row["ln_ratio_en_ls"] = round(float(np.log(base["R_en"] / base["R_ls"])), 4)
    row["ln_ratio_sd"] = round(float(np.nanstd(np.log(boots.R_en / boots.R_ls))), 4)
    for s, name in ((-1, "tlo_minus"), (1, "tlo_plus")):
        t = temps(px, bd, en, b6, b7, ALT_WINDOWS["czyste"], idx, shift=s)
        for m in METHODS:
            row[f"dT_{m}_{name}"] = round(t[f"T_{m}"] - base[f"T_{m}"], 1)
    for w in ("wąskie", "szersze"):
        row[f"dT_full_okna_{w}"] = round(temps(px, bd, en, b6, b7, ALT_WINDOWS[w], idx)["T_full"] - base["T_full"], 1)
    return row


def regress(x, y, label):
    r = linregress(x, y)
    print(f"  {label}: nachylenie {r.slope:+.4f} ± {r.stderr:.4f}, wyraz wolny {r.intercept:+.4f} ± {r.intercept_stderr:.4f}, "
          f"R² {r.rvalue ** 2:.2f}, p {r.pvalue:.3f}")
    return r


def plot(t):
    fig = Figure(figsize=(14, 4.6))
    ax = fig.subplots(1, 3)
    x = np.arange(len(t))
    for k, (m, lab) in enumerate((("full", "EnMAP, full spectrum"), ("en2", "EnMAP, 2 bands"), ("ls2", "Landsat B6/B7"))):
        y = t[f"T_{m}"].to_numpy()
        err = np.vstack([y - t[f"T_{m}_lo"], t[f"T_{m}_hi"] - y])
        ax[0].errorbar(x + (k - 1) * 0.18, y, yerr=err, fmt="o", capsize=3, label=lab)
    ax[0].set_xticks(x, [f"{p[:2]}\n{v:.0f}°" for p, v in zip(t.pair, t.vza)])
    ax[0].set_ylabel("hot-component temperature [K]")
    ax[0].set_title("Single-component temperature (pixel sums, 95% CI)", fontsize=9)
    ax[0].legend(fontsize=8)
    err = np.vstack([t.dT_ls_en - t.dT_ls_en_lo, t.dT_ls_en_hi - t.dT_ls_en])
    ax[1].errorbar(t.vza, t.dT_ls_en, yerr=err, fmt="o", capsize=3, color="C2")
    for _, r in t.iterrows():
        ax[1].annotate(r.pair[:2], (r.vza, r.dT_ls_en), xytext=(4, 4), textcoords="offset points", fontsize=8)
    fit = linregress(t.vza, t.dT_ls_en)
    xx = np.linspace(t.vza.min() - 2, t.vza.max() + 2, 10)
    ax[1].plot(xx, fit.intercept + fit.slope * xx, "k-", lw=0.8,
               label=f"{fit.slope:+.2f} K/°, R²={fit.rvalue ** 2:.2f}, p={fit.pvalue:.2f}")
    ax[1].axhline(0, color="0.6", ls="--", lw=0.8)
    ax[1].set_xlabel("EnMAP view zenith angle [°]")
    ax[1].set_ylabel("T(Landsat) − T(EnMAP, 2 bands) [K]")
    ax[1].set_title("Landsat − EnMAP temperature difference", fontsize=9)
    ax[1].legend(fontsize=8)
    for k, m in enumerate(METHODS):
        ax[2].bar(x + (k - 1) * 0.27, t[f"VRP_{m}_MW"], width=0.27, label=("EnMAP full", "EnMAP 2 bands", "Landsat")[k])
    ax[2].set_xticks(x, [p[:2] for p in t.pair])
    ax[2].set_yscale("log")
    ax[2].set_ylabel("radiative power of hot component [MW]")
    ax[2].set_title("VRP (independent of emissivity)", fontsize=9)
    ax[2].legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(DIR / "fig_temperature.png", dpi=150)


def main():
    global DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", nargs="*", default=["05_20220823", "14_20230810", "20_20240116", "21_20240118", "24_20240211"])
    ap.add_argument("--dir", default="crosscal", help="folder w out/ z wynikami cross_sensor.py, np. crosscal_ring20")
    ap.add_argument("--cross", help="wynik cross_sensor.py dla tych par (domyślnie <dir>/summary.csv)")
    a = ap.parse_args()
    DIR = OUT / a.dir

    cross = pd.read_csv(a.cross or DIR / "summary.csv")
    cross = cross[cross.scale == "30 m"].pivot_table(index="pair", columns="band", values="total_ratio").join(
        cross.groupby("pair")[["enmap_vza_deg", "dt_h"]].first())
    t = pd.DataFrame([analyse(p) for p in a.pairs]).set_index("pair")
    t = t.join(cross).rename(columns={"enmap_vza_deg": "vza", "B6": "total_ratio_B6", "B7": "total_ratio_B7"})
    t["airmass_diff"] = 1 / np.cos(np.radians(t.vza)) - 1
    t["ln_total_B7_B6"] = np.log(t.total_ratio_B7 / t.total_ratio_B6)
    t = t.reset_index()
    t.to_csv(DIR / "temp_analysis.csv", index=False)

    pd.set_option("display.width", 200)
    print(t[["pair", "vza", "dt_h", "T_full", "T_en2", "T_ls2", "dT_ls_en", "dT_ls_en_lo", "dT_ls_en_hi",
             "ln_ratio_en_ls", "ln_total_B7_B6"]].to_string(index=False))
    print("\n1. Skąd różnica Landsat − EnMAP (n = %d par, wynik orientacyjny):" % len(t))
    regress(t.vza, t.dT_ls_en, "ΔT [K] względem kąta EnMAP [°]")
    regress(t.dt_h.abs(), t.dT_ls_en, "ΔT [K] względem odstępu czasu [h]")
    atm = regress(t.airmass_diff, t.ln_ratio_en_ls, "ln(B7/B6 EnMAP ÷ B7/B6 Landsat) względem różnicy masy powietrza")
    print(f"     → różnica grubości optycznej B6 − B7 (nachylenie): {atm.slope:+.3f}; "
          f"różnica przy pionowym widoku (wyraz wolny): {np.exp(atm.intercept) - 1:+.1%}")
    regress(t.ln_total_B7_B6, t.ln_ratio_en_ls, "zgodność: stosunek pasm z sum pikseli względem z całego okna")
    print("\n2. Czułość temperatury [K]:")
    cols = [c for c in t.columns if c.startswith("dT_") and ("tlo" in c or "okna" in c)]
    print(t[["pair"] + cols].to_string(index=False))
    print("   Emisyjność: T i VRP od niej nie zależą (skraca się); udział gorącej powierzchni f skaluje się jak 1/ε "
          "(ε 0,90–1,00 daje ±5% względem 0,95).")
    plot(t)
    print(f"\n3. Zapisano {DIR / 'temp_analysis.csv'} i {DIR / 'fig_temperature.png'}")


if __name__ == "__main__":
    main()