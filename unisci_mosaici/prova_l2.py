"""
Autotest di Unisci L2: file L2 finti con un gwcs costruito come quello vero di Roman
(rivelatore -> polinomi di distorsione -> V2V3 -> rotazione 3D -> cielo), mosaici L3 finti
sulla stessa regione, e un cielo «vero» noto (galassia + stelle) per controllare tutto.
"""
import shutil
import tempfile
from pathlib import Path

import numpy as np

import roman_asdf as RA
import gwcs_mini as GW
import unisci_mosaici as UM
import unisci_l2 as L

T = "tag:stsci.edu:asdf/transform/"
RA0, DEC0 = 51.92307692307693, -37.97987244485199          # centro della regione (come 052m38)
S3 = 1.5277777777777777e-05                                  # 0,055″
CONV = 0.5                                                   # MJy/sr per DN/s


def N(tag, **k):
    return RA.NodoProva(tag, k)


def poly(c):
    c = np.asarray(c, float)
    return N(T + "polynomial-1.3.0", coefficients=N("tag:stsci.edu:asdf/core/ndarray-1.1.0",
             data=[[float(v) for v in r] for r in c], datatype="float64", shape=list(c.shape)), inputs=["x", "y"], outputs=["z"])


def gwcs_finto(n, ra_p, dec_p, roll, k2=2e-6):
    """Rivelatore n×n da 0,11″ con una piccola distorsione quadratica, puntato su (ra_p, dec_p)."""
    cx = np.zeros((3, 3))
    cy = np.zeros((3, 3))
    cx[1, 0], cx[2, 0], cx[1, 1] = 0.11, k2, -k2 / 2       # v2 = 0,11 x + k2 x² - k2/2 xy
    cy[0, 1], cy[0, 2], cy[1, 1] = 0.11, k2 / 3, k2         # v3 = 0,11 y + ...
    det = N(T + "compose-1.4.0", forward=[
        N(T + "concatenate-1.4.0", forward=[N(T + "shift-1.4.0", offset=float(-(n - 1) / 2)),
                                            N(T + "shift-1.4.0", offset=float(-(n - 1) / 2))]),
        N(T + "compose-1.4.0", forward=[N(T + "remap_axes-1.5.0", mapping=[0, 1, 0, 1]),
                                        N(T + "concatenate-1.4.0", forward=[poly(cx), poly(cy)])])])
    sky = N(T + "compose-1.4.0", forward=[
        N(T + "concatenate-1.4.0", forward=[N(T + "scale-1.4.0", factor=1 / 3600), N(T + "scale-1.4.0", factor=1 / 3600)]),
        N("tag:stsci.edu:gwcs/spherical_cartesian-1.3.0", transform_type="spherical_to_cartesian", wrap_lon_at=180),
        N(T + "rotate_sequence_3d-1.2.0", angles=[0.0, 0.0, float(roll), float(dec_p), float(-ra_p)], axes_order="zyxyz",
          rotation_type="cartesian"),
        N("tag:stsci.edu:gwcs/spherical_cartesian-1.3.0", transform_type="cartesian_to_spherical", wrap_lon_at=360)])
    det["bounding_box"] = N(T + "property/bounding_box-1.2.0",
                            intervals={"x": [-0.5, n - 0.5], "y": [-0.5, n - 0.5]}, order="F")
    return N("tag:stsci.edu:gwcs/wcs-1.4.0", name="prova", steps=[
        N("tag:stsci.edu:gwcs/step-1.3.0", frame=N("tag:stsci.edu:gwcs/frame2d-1.2.0", name="detector"), transform=det),
        N("tag:stsci.edu:gwcs/step-1.3.0", frame=N("tag:stsci.edu:gwcs/frame2d-1.2.0", name="v2v3"), transform=sky),
        N("tag:stsci.edu:gwcs/step-1.3.0", frame=N("tag:stsci.edu:gwcs/celestial_frame-1.2.0", name="world"),
          transform=None)])


STELLE = [(-6.0, 4.0, 400.0), (5.0, -7.0, 250.0), (9.0, 8.0, 300.0), (-10.0, -9.0, 200.0), (1.5, 11.0, 150.0)]


def cielo_vero(ra, dec):
    """MJy/sr: fondo 0 + galassia (nucleo σ 4″ + alone σ 14″) + stelle (σ 0,25″); coordinate relative al centro in ″."""
    xi, eta = RA._proietta_tan(ra, dec, RA0, DEC0)
    x, y = xi * 3600, eta * 3600
    v = 20.0 * np.exp(-((x - 1) ** 2 + (y + 1) ** 2) / (2 * 4.0 ** 2)) + 6.0 * np.exp(-((x - 1) ** 2 + (y + 1) ** 2) / (2 * 14.0 ** 2))
    for sx, sy, a in STELLE:
        v = v + a * np.exp(-((x - sx) ** 2 + (y - sy) ** 2) / (2 * 0.25 ** 2))
    return v


def autotest():
    esiti = []
    tmp = Path(tempfile.mkdtemp(prefix="prova_l2_"))
    rng = np.random.default_rng(7)
    try:
        base = tmp / "Prova"
        (base / "L2").mkdir(parents=True)
        (base / "L3").mkdir()
        # --- mosaici L3 finti: 2×2 tasselli da 400 px (0,055″), sovrapposti di 20, centrati sulla regione
        n3, passo3 = 400, 380
        tot3 = passo3 + n3
        X0 = Y0 = (tot3 - 1) / 2                                  # x_ref del primo tassello = centro della tela
        for i in range(2):
            for j in range(2):
                c0, r0 = i * passo3, j * passo3
                xr, yr = X0 - c0, Y0 - r0
                yy, xx = np.mgrid[0:n3, 0:n3]
                ra, dec = RA._deproietta_tan((xx - xr) * S3, (yy - yr) * S3, RA0, DEC0)
                dati = cielo_vero(ra, dec).astype(np.float32) + rng.normal(0, 0.02, (n3, n3)).astype(np.float32)
                rac, decc = RA._deproietta_tan(((n3 - 1) / 2 - xr) * S3, ((n3 - 1) / 2 - yr) * S3, RA0, DEC0)
                meta = {"cal_step": {"flux": "COMPLETE"}, "instrument": {"optical_element": "F158"},
                        "wcsinfo": {"ra_ref": RA0, "dec_ref": DEC0, "pixel_scale_ref": S3, "orientation_ref": 0.0,
                                    "x_ref": xr, "y_ref": yr, "ra": float(rac), "dec": float(decc),
                                    "image_shape": [n3, n3], "skycell_name": f"052m38x{60 + i}y{36 + j}"}}
                RA.scrivi_asdf_prova(base / "L3" / f"r9_p_052m38x{60 + i}y{36 + j}_f158_coadd.asdf", {"meta": meta},
                                     {"data": dati, "weight": np.ones((n3, n3), np.float32)})
        UM.unisci(base / "L3", rid=2, scrivi=lambda t: None)
        # --- 4 esposizioni L2 finte (rivelatori 300 px, ruotati e spostati), fondi diversi, raggi cosmici
        n = 300
        cosmici = []
        fondi = [0.30, 0.42, 0.25, 0.37]
        guadagni = [0.95, 1.04, 1.00, 0.97]                     # calibrazioni diverse da file a file
        pendenze = [(0.05, -0.03), (-0.04, 0.02), (0.0, 0.06), (0.03, 0.03)]   # fondi inclinati nel rivelatore
        for k, (dra, ddec, roll) in enumerate([(-4, -4, 10.0), (4, -3, 13.0), (-3, 5, 7.0), (5, 4, 190.0)]):
            ra_p = RA0 + dra / 3600 / np.cos(np.radians(DEC0))
            dec_p = DEC0 + ddec / 3600
            w = gwcs_finto(n, ra_p, dec_p, roll)
            gw = GW.Gwcs(_rileggi(w))
            yy, xx = np.mgrid[0:n, 0:n]
            ra, dec = gw.cielo(xx, yy)
            vero = cielo_vero(ra, dec)
            xn = (xx - (n - 1) / 2) / ((n - 1) / 2)
            yn = (yy - (n - 1) / 2) / ((n - 1) / 2)
            piano = fondi[k] + pendenze[k][0] * xn + pendenze[k][1] * yn
            dati = ((vero * guadagni[k] + piano) / CONV).astype(np.float32) + rng.normal(0, 0.03, (n, n)).astype(np.float32)
            dq = np.zeros((n, n), np.uint32)
            # pixel da non usare con valori assurdi
            bad = rng.integers(0, n, (40, 2))
            dq[bad[:, 0], bad[:, 1]] |= 1
            dati[bad[:, 0], bad[:, 1]] = 1e4
            # raggi cosmici NON segnalati (devono sparire con il secondo passaggio)
            cr = rng.integers(20, n - 20, (15, 2))
            dati[cr[:, 0], cr[:, 1]] += 300.0
            ra_c, dec_c = gw.cielo(cr[:, 1].astype(float), cr[:, 0].astype(float))
            cosmici += list(zip(ra_c, dec_c))
            err = np.full((n, n), 0.03, np.float16)
            meta = {"wcs": w, "photometry": {"conversion_megajanskys": CONV}, "cal_step": {"flux": "INCOMPLETE"},
                    "instrument": {"optical_element": "F158", "detector": f"WFI0{k + 1}"}}
            RA.scrivi_asdf_prova(base / "L2" / f"r9_{k:04d}_wfi0{k + 1}_f158_cal.asdf", {"meta": meta},
                                 {"data": dati, "dq": dq, "err": err})
        righe = []
        out = L.unisci(base / "L2", scrivi=righe.append, rid=1)
        testo = "\n".join(righe)
        h, d = UM.leggi_fits_semplice(out / "Prova_F158_L2.fits")
        g = L.Griglia(h["CRVAL1"], h["CRVAL2"], h["CD2_2"], h["CRPIX1"] - 1, h["CRPIX2"] - 1, d.shape[1], d.shape[0])
        # 1) geometria
        scarto = [r for r in righe if "polinomio inverso" in r]
        esiti.append(("geometria: polinomio inverso preciso", bool(scarto) and float(scarto[0].split("inverso ")[1].split()[0]) < 0.01,
                      scarto[0].split("; ")[-1] if scarto else ""))
        # 2) allineamento con la griglia L3: centro del pixel L2 (i, j) = centro del blocco L3 2×2
        h3, d3 = UM.leggi_fits_semplice(base / "uniti" / "Prova_F158.fits")
        i, j = 50, 60
        ra2, dec2 = g.a_cielo(i, j)
        sx, sy = int(h["L3DX"]), int(h["L3DY"])
        ra3, dec3 = RA._deproietta_tan((2 * (i - sx) + 0.5 - (h3["CRPIX1"] - 1)) * h3["CD1_1"],
                                       (2 * (j - sy) + 0.5 - (h3["CRPIX2"] - 1)) * h3["CD2_2"], h3["CRVAL1"], h3["CRVAL2"])
        dist = np.hypot((ra2 - ra3) * np.cos(np.radians(dec2)), dec2 - dec3) * 3600
        esiti.append(("griglia allineata ai mosaici L3 (pixel L2 = 2×2 L3)", dist < 1e-6, f"{dist:.2e}″, spostamento tela {sx},{sy}"))
        # 3) valori: confronto con il cielo vero nei pixel coperti
        vv, uu = np.mgrid[0:d.shape[0], 0:d.shape[1]]
        ra, dec = g.a_cielo(uu, vv)
        vero = cielo_vero(ra, dec)
        ok = np.isfinite(d)
        # il mosaico deve essere scala·vero + fondo (scala = media geometrica dei guadagni, ≈ 0,99)
        m_fit = ok & (vero < 15)
        A_fit = np.vstack([vero[m_fit], np.ones(m_fit.sum())]).T
        scala, fondo = np.linalg.lstsq(A_fit, d[m_fit], rcond=None)[0]
        vuoto = ok & (vero < np.percentile(vero[ok], 5))
        r_v = (d - fondo - scala * vero)[vuoto]
        rumore_fondo = float(1.4826 * np.median(np.abs(r_v - np.median(r_v))))
        esiti.append(("fondi livellati (cielo uniforme)", rumore_fondo < 0.03 and abs(float(np.median(r_v))) < 0.01,
                      f"dispersione robusta {rumore_fondo:.4f}, mediana {np.median(r_v):+.4f} (fondi messi 0,25–0,42)"))
        galassia = ok & (vero > 2) & (vero < 25)
        rap_gal = (d - fondo)[galassia] / (scala * vero[galassia])
        dispersione = float(1.4826 * np.median(np.abs(rap_gal - np.median(rap_gal))))
        esiti.append(("galassia: guadagni pareggiati, niente gradini", dispersione < 0.005 and abs(scala - 0.99) < 0.02,
                      f"dispersione {dispersione:.4f} (guadagni messi 0,95–1,04; scala {scala:.4f})"))
        # flusso delle stelle (somma in un'apertura) rispetto al vero
        rapporti = []
        for sx, sy, a in STELLE:
            ras, decs = RA._deproietta_tan(sx / 3600, sy / 3600, RA0, DEC0)
            u, v = g.da_cielo(ras, decs)
            iu, iv = int(round(float(u))), int(round(float(v)))
            if 6 <= iu < d.shape[1] - 6 and 6 <= iv < d.shape[0] - 6:
                c = np.asarray(d[iv - 6:iv + 7, iu - 6:iu + 7]) - fondo
                t = vero[iv - 6:iv + 7, iu - 6:iu + 7]
                if np.isfinite(c).all():
                    rapporti.append(float(c.sum() / t.sum()))
        esiti.append(("stelle: flusso conservato", len(rapporti) >= 3 and all(abs(r / scala - 1) < 0.03 for r in rapporti),
                      "rapporti " + ", ".join(f"{r:.3f}" for r in rapporti)))
        # 4) raggi cosmici e pixel da non usare
        resti = []
        for rc, dc in cosmici:
            u, v = g.da_cielo(rc, dc)
            iu, iv = int(round(float(u))), int(round(float(v)))
            if 1 <= iu < d.shape[1] - 1 and 1 <= iv < d.shape[0] - 1:
                resti.append(float(np.nanmax(np.abs(np.asarray(d[iv - 1:iv + 2, iu - 1:iu + 2]) -
                                                     vero[iv - 1:iv + 2, iu - 1:iu + 2] - fondo))))
        esiti.append(("raggi cosmici tolti", len(resti) > 20 and np.percentile(resti, 90) < 5,
                      f"residuo al 90%: {np.percentile(resti, 90):.2f} (raggi da 150 MJy/sr)"))
        esiti.append(("pixel «da non usare» ignorati", float(np.nanmax(d)) < 500, f"massimo {np.nanmax(d):.1f}"))
        # 5) confronto con il mosaico L3
        conf = [r for r in righe if "confronto con il mosaico L3" in r]
        ok_conf = False
        if conf:
            t = conf[0]
            sp = float(t.split("(")[2].split("″")[0]) if "″" in t else 9
            rap = float(t.rsplit("flusso ", 1)[1].split()[0])
            ok_conf = sp < 0.01 and abs(rap - 0.99) < 0.03
        esiti.append(("confronto con L3: nessuno spostamento, stesso flusso", ok_conf, conf[0].strip() if conf else "manca"))
        # il confronto deve accorgersi di uno spostamento vero: L3 spostato di 6 px L3 = 3 px L2
        q = base / "uniti" / "spostato.fits"
        shutil.copy(base / "uniti" / "Prova_F158.fits", q)
        hq, dq_ = UM.leggi_fits_semplice(q)
        m = np.memmap(q, dtype=">f4", mode="r+", offset=dq_.offset, shape=dq_.shape)
        m[:] = np.roll(np.array(m), 6, axis=1)
        m.flush()
        del m, dq_
        r_sp = L.confronta_l3(out / "Prova_F158_L2.fits", q, 2, lambda t: None)
        esiti.append(("confronto: riconosce uno spostamento di 3 pixel", r_sp is not None and abs(r_sp[0] + 3) < 0.05
                      and abs(r_sp[1]) < 0.05, f"misurato {r_sp[0]:+.3f}, {r_sp[1]:+.3f}" if r_sp else "nessun risultato"))
        esiti.append(("immagine scritta", (out / "Prova_L2_bianco_nero.png").exists(), ""))
        esiti.append(("cartella temporanea cancellata", not any(p.name.startswith(".unione") for p in out.iterdir()), ""))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for nome, ok, dett in esiti:
        print(f"  {'OK ' if ok else 'NO '} {nome}  {dett}")
    buoni = sum(1 for e in esiti if e[1])
    print(f"{buoni}/{len(esiti)} – {'AUTOTEST SUPERATO' if buoni == len(esiti) else 'AUTOTEST FALLITO'}")
    return buoni == len(esiti)


def _rileggi(nodo):
    """Scrive e rilegge il gwcs come farebbe un file vero (stessi tag, stessi tipi)."""
    p = Path(tempfile.mkdtemp()) / "g.asdf"
    RA.scrivi_asdf_prova(p, {"meta": {"wcs": nodo}}, {"data": np.zeros((2, 2), np.float32)})
    f = RA.FileRoman(p, usa_libreria=False)
    w = RA._valore(f.meta, "wcs")
    f.chiudi()
    shutil.rmtree(p.parent, ignore_errors=True)
    return w


if __name__ == "__main__":
    autotest()
