import argparse

import numpy as np
import pandas as pd
from matplotlib.figure import Figure

from common import OUT, ROOT

DIR = OUT / "crosscal"
C1, C2 = 1.191042e8, 1.4387752e4
SIGMA_SB = 5.670374e-8
EPS = 0.95
PIX_AREA = 900.0
T_GRID = np.arange(400.0, 1600.0, 2.0)
WINDOWS = {"czyste": [(1550, 1760), (2090, 2340)], "szerokie": [(1000, 1340), (1460, 1790), (2080, 2420)]}
N_BOOT = 200
MIN_SNR = 5.0


def planck(wl_nm, T):
    lam = np.asarray(wl_nm, float)[None, :] / 1000.0
    T = np.asarray(T, float)[:, None]
    return C1 / lam ** 5 / np.expm1(C2 / (lam * T))


def band_planck(rsr, band):
    r = rsr[band].to_numpy()
    return planck(rsr.wavelength_nm.to_numpy(), T_GRID) @ r / r.sum()


def two_band(l6, l7, b6, b7):
    ratio = b7 / b6
    order = np.argsort(ratio)
    with np.errstate(divide="ignore", invalid="ignore"):
        T = np.interp(l7 / l6, ratio[order], T_GRID[order], left=np.nan, right=np.nan)
        T[(l6 <= 0) | (l7 <= 0)] = np.nan
        f = l7 / (EPS * np.interp(T, T_GRID, b7))
    return T, f


def full_fit(L, sigma, B):
    w = 1.0 / sigma ** 2
    num = L @ (B * w).T
    den = (B * B * w).sum(axis=1)
    chi = (L ** 2 * w).sum(axis=1)[:, None] - num ** 2 / den
    chi[num <= 0] = np.inf
    k = chi.argmin(axis=1)
    rows = np.arange(len(L))
    return T_GRID[k], num[rows, k] / den[k] / EPS, chi[rows, k] / (L.shape[1] - 2)


def vrp_mw(T, f, mask):
    return float(np.nansum(EPS * SIGMA_SB * T[mask] ** 4 * f[mask] * PIX_AREA) / 1e6)


def pair_level(L6, L7, E6, E7, spectra, sigma, B, b6, b7):
    def one(ii):
        t_ls = two_band(np.array([L6[ii].sum()]), np.array([L7[ii].sum()]), b6, b7)[0][0]
        t_en = two_band(np.array([E6[ii].sum()]), np.array([E7[ii].sum()]), b6, b7)[0][0]
        t_full = full_fit(spectra[ii].sum(axis=0)[None], sigma * np.sqrt(len(ii)), B)[0][0]
        return t_full, t_en, t_ls
    idx = np.arange(len(L6))
    rng = np.random.default_rng(0)
    est = np.array(one(idx))
    boots = np.array([one(rng.choice(idx, len(idx))) for _ in range(N_BOOT)])
    d_en_full, d_ls_en = boots[:, 1] - boots[:, 0], boots[:, 2] - boots[:, 1]
    ci = lambda d: f"{np.nanpercentile(d, 2.5):.0f}..{np.nanpercentile(d, 97.5):.0f}"
    return dict(Tsum_full=round(float(est[0]), 1), Tsum_en2=round(float(est[1]), 1), Tsum_ls2=round(float(est[2]), 1),
                dTsum_en2_full=round(float(est[1] - est[0]), 1), ci_en2_full=ci(d_en_full),
                dTsum_ls2_en2=round(float(est[2] - est[1]), 1), ci_ls2_en2=ci(d_ls_en))


def run(pair, windows):
    px = pd.read_csv(DIR / f"{pair}_pixels.csv")
    bd = pd.read_csv(DIR / f"{pair}_bands.csv").set_index("name")
    rsr = pd.read_csv(ROOT / "ref" / f"rsr_{bd.satellite.iloc[0]}.csv")
    en = bd[bd.index.str.match(r"en_\d{3}$")]
    wl = en.wavelength_nm.to_numpy()
    use = np.any([(wl >= lo) & (wl <= hi) for lo, hi in WINDOWS[windows]], axis=0) & (en.sigma.to_numpy() > 0)
    L = px[en.index[use]].to_numpy()
    sigma = en.sigma.to_numpy()[use]
    b6, b7 = band_planck(rsr, "B6"), band_planck(rsr, "B7")
    snr = {k: px[k].to_numpy() / max(bd.loc[k, "sigma"], 1e-9) for k in ("ls_B6", "ls_B7", "en_B6", "en_B7")}

    out = px[["row", "col"]].copy()
    ok_full = snr["en_B7"] >= MIN_SNR
    T, f, chi = np.full(len(px), np.nan), np.full(len(px), np.nan), np.full(len(px), np.nan)
    if ok_full.any():
        T[ok_full], f[ok_full], chi[ok_full] = full_fit(L[ok_full], sigma, planck(wl[use], T_GRID))
    out["T_full"], out["f_full"], out["chi2r_full"] = T, f, chi
    for tag, src in (("en2", "en"), ("ls2", "ls")):
        ok = (snr[f"{src}_B6"] >= MIN_SNR) & (snr[f"{src}_B7"] >= MIN_SNR)
        T2, f2 = two_band(px[f"{src}_B6"].to_numpy(), px[f"{src}_B7"].to_numpy(), b6, b7)
        out[f"T_{tag}"], out[f"f_{tag}"] = np.where(ok, T2, np.nan), np.where(ok, f2, np.nan)
    out.to_csv(DIR / f"{pair}_fit.csv", index=False, float_format="%.6g")
    level = pair_level(*(px[c].to_numpy() for c in ("ls_B6", "ls_B7", "en_B6", "en_B7")), L, sigma,
                       planck(wl[use], T_GRID), b6, b7)

    common = out[["T_full", "T_en2", "T_ls2"]].notna().all(axis=1).to_numpy()
    med = lambda c: round(float(np.nanmedian(out.loc[common, c])), 1) if common.any() else np.nan
    dT = lambda a, b: round(float(np.nanmedian(out.loc[common, a] - out.loc[common, b])), 1) if common.any() else np.nan
    summary = dict(pair=pair, windows=windows, n=len(px), **level, n_full=int(ok_full.sum()), n_common=int(common.sum()),
                   T_full=med("T_full"), T_en2=med("T_en2"), T_ls2=med("T_ls2"),
                   dT_en2_full=dT("T_en2", "T_full"), dT_ls2_en2=dT("T_ls2", "T_en2"),
                   chi2r_full=med("chi2r_full"),
                   vrp_full_MW=round(vrp_mw(out.T_full.to_numpy(), out.f_full.to_numpy(), common), 3),
                   vrp_en2_MW=round(vrp_mw(out.T_en2.to_numpy(), out.f_en2.to_numpy(), common), 3),
                   vrp_ls2_MW=round(vrp_mw(out.T_ls2.to_numpy(), out.f_ls2.to_numpy(), common), 3))
    plot(pair, out, common, px, en.index[use], wl[use])
    return summary


def plot(pair, out, common, px, cols, wl):
    fig = Figure(figsize=(15, 4.6))
    ax = fig.subplots(1, 3)
    c = out[common]
    for j, (x, y, lx, ly) in enumerate((("T_full", "T_en2", "EnMAP, pełne widmo", "EnMAP, 2 pasma (jak Landsat)"),
                                        ("T_en2", "T_ls2", "EnMAP, 2 pasma", "Landsat, B6 i B7"))):
        ax[j].scatter(c[x], c[y], s=5, alpha=0.4)
        lim = [np.nanpercentile(c[[x, y]].to_numpy(), 1) - 20, np.nanpercentile(c[[x, y]].to_numpy(), 99) + 20]
        ax[j].plot(lim, lim, "k--", lw=0.8)
        ax[j].set_xlim(lim)
        ax[j].set_ylim(lim)
        ax[j].set_xlabel(f"T [K]: {lx}")
        ax[j].set_ylabel(f"T [K]: {ly}")
        ax[j].set_title(f"{pair}: temperatura jednoskładnikowa (n={len(c)})", fontsize=9)
    ok = out.T_full.notna().to_numpy()
    if ok.any():
        idx = np.flatnonzero(ok)[np.argsort(out.T_full.to_numpy()[ok])]
        for k, i in enumerate(idx[[len(idx) // 10, len(idx) // 2, -max(len(idx) // 10, 1)]]):
            ax[2].plot(wl, px.loc[i, cols].to_numpy(), ".", ms=3, color=f"C{k}")
            fit = EPS * out.f_full[i] * planck(wl, [out.T_full[i]])[0]
            ax[2].plot(wl, fit, "-", lw=1, color=f"C{k}", label=f"T={out.T_full[i]:.0f} K, f={out.f_full[i]:.1e}")
    ax[2].set_xlabel("długość fali [nm] (tylko okna użyte w dopasowaniu)")
    ax[2].set_ylabel("radiancja [W m⁻² sr⁻¹ µm⁻¹]")
    ax[2].set_title("przykładowe widma EnMAP i dopasowanie Plancka", fontsize=9)
    ax[2].legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(DIR / f"{pair}_fit.png", dpi=120)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", nargs="*", help="domyślnie wszystkie pary z plikiem <para>_pixels.csv")
    ap.add_argument("--windows", choices=list(WINDOWS), default="czyste")
    a = ap.parse_args()
    pairs = a.pairs or sorted(p.name.replace("_pixels.csv", "") for p in DIR.glob("*_pixels.csv"))
    rows = []
    for pair in pairs:
        try:
            r = run(pair, a.windows)
        except Exception as e:
            r = dict(pair=pair, error=str(e)[:150])
        rows.append(r)
        print(f"{pair}: " + (r["error"] if "error" in r else
              f"T pełne widmo {r['T_full']} K, 2 pasma EnMAP {r['T_en2']} K, Landsat {r['T_ls2']} K, chi2r {r['chi2r_full']} | "
              f"suma: EnMAP 2 pasma − pełne {r['dTsum_en2_full']} K [{r['ci_en2_full']}], "
              f"Landsat − EnMAP {r['dTsum_ls2_en2']} K [{r['ci_ls2_en2']}]"))
    pd.DataFrame(rows).to_csv(DIR / f"fit_summary_{a.windows}.csv", index=False)
    print(f"\nZapisano {DIR / f'fit_summary_{a.windows}.csv'}")


if __name__ == "__main__":
    main()