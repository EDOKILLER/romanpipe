#!/usr/bin/env python3
"""
UNISCI MOSAICI 2.0 – unisce i mosaici L3 di Roman (tasselli «skycell») in un'unica immagine.

I mosaici L3 di Roman sono tasselli da 5000×5000 pixel della griglia fissa del cielo di STScI.
I tasselli di una stessa «regione di proiezione» (es. 052m38) hanno la stessa proiezione TAN,
lo stesso centro (ra_ref, dec_ref) e la stessa scala: ogni file dice dove cade il centro della
regione nei suoi pixel (meta.wcsinfo.x_ref, y_ref). Quindi ogni tassello va al suo posto con
uno spostamento INTERO di pixel: niente ricampionamento, i dati restano quelli originali.
Dove i tasselli si sovrappongono si fa la media pesata con il peso del file (weight, ivm).

Per ogni filtro scrive un FITS a piena risoluzione (MJy/sr, con WCS), da elaborare poi in
AutoAstroPipe (rumore, fondo, stiramento, colori, analisi), e un'immagine in bianco e nero di
CONTROLLO (tutti i filtri insieme, nord in alto, est a sinistra) per vedere se l'unione è venuta
bene: niente gradini fra i tasselli, niente buchi.

Uso:
    python3 unisci_mosaici.py CARTELLA_L3 [--riduzione 2] [--uscita CARTELLA] [--nome Fornax_A]
    python3 unisci_mosaici.py --autotest

Verificato sull'intestazione vera di r01060_p_v01001001003001_052m38x61y37_f158_coadd.asdf
(11/12/2026): con x_ref/y_ref e la proiezione TAN il centro del tassello torna a
RA 50,72693484°, Dec −37,16724750°, identico a meta.wcsinfo.ra/dec; x cresce verso est, y verso nord.
"""
import argparse
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import roman_asdf as RA  # noqa: E402

VERSIONE = "2.0"
RIGHE = 500                     # righe lette per volta (memoria contenuta)


# =============================================================================
# FITS senza astropy
# =============================================================================
def _ascii(t):
    return RA._ascii(str(t))


def _scheda(chiave, valore, commento=""):
    chiave = chiave.upper()[:8]
    if chiave in ("COMMENT", "HISTORY"):
        return f"{chiave:<8}{_ascii(valore)[:72]}".ljust(80)
    if isinstance(valore, bool):
        v = f"{'T' if valore else 'F':>20}"
    elif isinstance(valore, (int, np.integer)):
        v = f"{int(valore):>20}"
    elif isinstance(valore, (float, np.floating)):
        t = f"{float(valore):.15G}"
        if "." not in t and "E" not in t:
            t += "."
        v = f"{t:>20}"
    else:
        v = "'" + f"{_ascii(valore).replace(chr(39), chr(39) * 2)[:68]:<8}" + "'"
    riga = f"{chiave:<8}= {v}"
    if commento:
        riga += f" / {_ascii(commento)}"
    return riga[:80].ljust(80)


def _blocco(schede):
    t = "".join(schede) + "END".ljust(80)
    t += " " * ((-len(t)) % 2880)
    return t.encode("ascii")


def apri_fits_grande(percorso, ny, nx, schede):
    """Crea un FITS (un'unica HDU immagine float32) e restituisce la memmap dei dati da riempire."""
    p = [_scheda("SIMPLE", True, "conforms to FITS standard"), _scheda("BITPIX", -32), _scheda("NAXIS", 2),
         _scheda("NAXIS1", nx), _scheda("NAXIS2", ny)] + [_scheda(*s) for s in schede]
    testa = _blocco(p)
    n = ny * nx * 4
    with open(percorso, "wb") as f:
        f.write(testa)
        f.truncate(len(testa) + n + ((-n) % 2880))
    return np.memmap(percorso, dtype=">f4", mode="r+", offset=len(testa), shape=(ny, nx))


def leggi_fits_semplice(percorso):
    with open(percorso, "rb") as f:
        testa = b""
        while True:
            b = f.read(2880)
            testa += b
            if b"END" + b" " * 77 in [b[i:i + 80] for i in range(0, 2880, 80)]:
                break
    h = {}
    for i in range(0, len(testa), 80):
        r = testa[i:i + 80].decode("ascii")
        if r[8:10] == "= ":
            v = r[10:].split("/")[0].strip()
            h[r[:8].strip()] = v.strip("'").strip() if v.startswith("'") else (float(v) if re.match(r"^[-+0-9.E]+$", v) else v)
    d = np.memmap(percorso, dtype=">f4", mode="r", offset=len(testa), shape=(int(h["NAXIS2"]), int(h["NAXIS1"])))
    return h, d


# =============================================================================
# I TASSELLI
# =============================================================================
class Tassello:
    def __init__(self, percorso):
        self.percorso = Path(percorso)
        f = RA.FileRoman(self.percorso, usa_libreria=False)
        w = RA._valore(f.meta, "wcsinfo")
        if w is None or RA._prendi(w, "x_ref") is None:
            raise ValueError("manca meta.wcsinfo.x_ref: non è un mosaico L3 a tasselli (skycell)")
        self.ra_ref = float(w["ra_ref"])
        self.dec_ref = float(w["dec_ref"])
        self.scala = float(w.get("pixel_scale_ref") or w.get("pixel_scale"))
        self.orient = float(w.get("orientation_ref") or 0.0)
        self.x_ref = float(w["x_ref"])
        self.y_ref = float(w["y_ref"])
        self.ra_c = float(w.get("ra", np.nan))
        self.dec_c = float(w.get("dec", np.nan))
        self.nome_cella = str(w.get("skycell_name") or "")
        self.regione = self.nome_cella[:6] if self.nome_cella else f"{self.ra_ref:.4f}{self.dec_ref:+.4f}"
        ny, nx = (int(v) for v in (w.get("image_shape") or RA._prendi(f._nodo_dati(), "shape")))
        self.ny, self.nx = ny, nx
        filtro = RA._cerca(f.meta, "optical_element")
        if not filtro:
            m = re.search(r"_(f\d{3})_", self.percorso.name, re.I)
            filtro = m.group(1) if m else "?"
        self.filtro = str(filtro).upper()
        unita = ""
        try:
            unita = f.unita()
        except Exception:
            pass
        flusso = str(RA._valore(f.meta, "cal_step", "flux") or "")
        self.unita = unita or ("MJy/sr" if flusso.upper() == "COMPLETE" else "")
        f.chiudi()

    def apri(self):
        """(file, data, weight): array letti dal file (memmap se non compressi)."""
        f = RA.FileRoman(self.percorso, usa_libreria=False)
        dati = f._array(f._nodo_dati())
        nodo_w = RA._prendi(f.radice, "weight")
        peso = f._array(nodo_w) if nodo_w is not None else None
        if peso is None:
            nodo_e = RA._prendi(f.radice, "err")
            if nodo_e is not None:
                err = np.asarray(f._array(nodo_e), dtype=np.float32)
                with np.errstate(divide="ignore", invalid="ignore"):
                    peso = np.where(err > 0, 1.0 / err ** 2, 0).astype(np.float32)
        return f, dati, peso


def raggruppa(tasselli, scrivi=print):
    """Tiene la regione di proiezione con più tasselli e controlla che sia coerente."""
    per_reg = {}
    for t in tasselli:
        per_reg.setdefault((round(t.ra_ref, 7), round(t.dec_ref, 7), round(t.scala * 3.6e6, 3)), []).append(t)
    chiave, scelti = max(per_reg.items(), key=lambda kv: len(kv[1]))
    if len(per_reg) > 1:
        scrivi(f"ATTENZIONE: i file appartengono a {len(per_reg)} regioni di proiezione diverse; "
               f"uso quella con più tasselli ({len(scelti)} file, regione {scelti[0].regione}).")
    for t in scelti:
        if abs(t.orient) > 1e-6:
            raise ValueError(f"{t.percorso.name}: orientation_ref = {t.orient}° (atteso 0): caso non gestito")
        for v, v0 in ((t.x_ref, scelti[0].x_ref), (t.y_ref, scelti[0].y_ref)):
            if abs((v - v0) - round(v - v0)) > 1e-6:
                raise ValueError(f"{t.percorso.name}: spostamento non intero rispetto agli altri tasselli")
    return scelti


def geometria(tasselli):
    """Tela comune: per ogni tassello la colonna e la riga del suo pixel (0,0) nella tela."""
    x0 = [-t.x_ref for t in tasselli]
    y0 = [-t.y_ref for t in tasselli]
    xmin, ymin = min(x0), min(y0)
    for t, a, b in zip(tasselli, x0, y0):
        t.col = int(round(a - xmin))
        t.riga = int(round(b - ymin))
    nx = max(t.col + t.nx for t in tasselli)
    ny = max(t.riga + t.ny for t in tasselli)
    # pixel (0-based) della tela dove cade il centro della regione (x = 0, y = 0)
    cx, cy = -xmin, -ymin
    return ny, nx, cx, cy


def schede_wcs(t0, cx, cy):
    s = t0.scala
    return [("WCSAXES", 2), ("CTYPE1", "RA---TAN"), ("CTYPE2", "DEC--TAN"), ("CUNIT1", "deg"), ("CUNIT2", "deg"),
            ("CRPIX1", cx + 1.0, "centro della regione di proiezione"), ("CRPIX2", cy + 1.0),
            ("CRVAL1", t0.ra_ref), ("CRVAL2", t0.dec_ref),
            ("CD1_1", s, "x cresce verso EST (come i file di Roman)"), ("CD1_2", 0.0), ("CD2_1", 0.0),
            ("CD2_2", s, "y cresce verso NORD"), ("RADESYS", "ICRS")]


def pixel_a_cielo(x, y, t0, cx, cy):
    """Pixel della tela (0-based) -> (RA, Dec) in gradi."""
    return RA._deproietta_tan((np.asarray(x) - cx) * t0.scala, (np.asarray(y) - cy) * t0.scala,
                              t0.ra_ref, t0.dec_ref)


# =============================================================================
# UNIONE DI UN FILTRO
# =============================================================================
def riduci(blocco, f):
    """Media a blocchi f×f ignorando i NaN (le righe sono già un multiplo di f)."""
    ny, nx = blocco.shape
    nx2 = nx - nx % f
    b = blocco[:, :nx2].reshape(ny // f, f, nx2 // f, f)
    ok = np.isfinite(b)
    s = np.where(ok, b, 0).sum(axis=(1, 3), dtype=np.float64)
    n = ok.sum(axis=(1, 3))
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(n > 0, s / np.maximum(n, 1), np.nan).astype(np.float32)


def livella_fondi(tasselli, scrivi=print):
    """Gradini fra i tasselli: nelle strisce dove due tasselli si sovrappongono (stessi pixel di cielo)
    misura la differenza mediana e trova, ai minimi quadrati, uno scalino per tassello (somma zero).
    Restituisce {tassello: scalino da togliere}."""
    if len(tasselli) < 2:
        return {t: 0.0 for t in tasselli}
    aperti = {t: t.apri() for t in tasselli}
    equazioni = []
    for i, a in enumerate(tasselli):
        for j in range(i + 1, len(tasselli)):
            b = tasselli[j]
            r0, r1 = max(a.riga, b.riga), min(a.riga + a.ny, b.riga + b.ny)
            c0, c1 = max(a.col, b.col), min(a.col + a.nx, b.col + b.nx)
            if r1 - r0 < 10 or c1 - c0 < 10:
                continue
            passo = max(1, int(((r1 - r0) * (c1 - c0) / 2e6) ** 0.5))          # al più ~2 milioni di pixel
            da = np.asarray(aperti[a][1][r0 - a.riga:r1 - a.riga:passo, c0 - a.col:c1 - a.col:passo], np.float32)
            db = np.asarray(aperti[b][1][r0 - b.riga:r1 - b.riga:passo, c0 - b.col:c1 - b.col:passo], np.float32)
            ok = np.isfinite(da) & np.isfinite(db)
            if ok.sum() < 500:
                continue
            diff = (da - db)[ok]
            equazioni.append((i, j, float(np.median(diff)), int(ok.sum())))
    for f, dati, peso in aperti.values():
        f.chiudi()
    del aperti
    if not equazioni:
        return {t: 0.0 for t in tasselli}
    n = len(tasselli)
    A = np.zeros((len(equazioni) + 1, n))
    y = np.zeros(len(equazioni) + 1)
    for k, (i, j, d, m) in enumerate(equazioni):
        A[k, i], A[k, j], y[k] = 1.0, -1.0, d
    A[-1, :] = 1.0                                            # somma degli scalini = 0
    o = np.linalg.lstsq(A, y, rcond=None)[0]
    resto = max(abs(o[i] - o[j] - d) for i, j, d, m in equazioni)
    scrivi(f"   {tasselli[0].filtro}: fondi livellati su {len(equazioni)} sovrapposizioni, scalini fino a "
           f"{np.max(np.abs(o)):.3g} (resto dopo la correzione {resto:.2g})")
    return {t: float(v) for t, v in zip(tasselli, o)}


def unisci_filtro(tasselli, ny, nx, cx, cy, percorso_fits, rid, temp, nome, scrivi=print, avanza=None, livella=True):
    """Somma pesata dei tasselli di un filtro; scrive il FITS e restituisce l'immagine ridotta."""
    t0 = tasselli[0]
    scalini = livella_fondi(tasselli, scrivi) if livella else {t: 0.0 for t in tasselli}
    num = np.memmap(temp / "num.bin", dtype=np.float32, mode="w+", shape=(ny, nx))
    den = np.memmap(temp / "den.bin", dtype=np.float32, mode="w+", shape=(ny, nx))
    for k, t in enumerate(tasselli, 1):
        inizio = time.time()
        f, dati, peso = t.apri()
        for r0 in range(0, t.ny, RIGHE):
            r1 = min(t.ny, r0 + RIGHE)
            d = np.asarray(dati[r0:r1], dtype=np.float32) - np.float32(scalini[t])
            w = np.asarray(peso[r0:r1], dtype=np.float32) if peso is not None else np.ones_like(d)
            buono = np.isfinite(d) & np.isfinite(w) & (w > 0)
            sl = (slice(t.riga + r0, t.riga + r1), slice(t.col, t.col + t.nx))
            num[sl] += np.where(buono, d * w, 0)
            den[sl] += np.where(buono, w, 0)
        f.chiudi()
        del dati, peso
        scrivi(f"   {t.filtro}: tassello {k}/{len(tasselli)} {t.nome_cella} ({time.time() - inizio:.0f} s)")
        if avanza:
            avanza()
    schede = [("OBJECT", nome), ("TELESCOP", "ROMAN"), ("INSTRUME", "WFI"), ("FILTER", t0.filtro),
              ("BUNIT", t0.unita or "MJy/sr"), ("NCOMBINE", len(tasselli), "tasselli L3 uniti"),
              ("REGIONE", t0.regione, "regione di proiezione della griglia STScI")] + schede_wcs(t0, cx, cy) + [
              ("ORIGIN", f"Unisci mosaici {VERSIONE}"),
              ("COMMENT", "Tasselli L3 (skycell) messi al loro posto senza ricampionamento;"),
              ("COMMENT", "nelle sovrapposizioni media pesata con meta weight (ivm)."),
              ("COMMENT", "Fondi dei tasselli livellati sulle sovrapposizioni" if livella else "Fondi non livellati"),
              ("COMMENT", "Pixel senza dati = NaN. x verso est, y verso nord.")]
    for t in tasselli:
        schede.append(("HISTORY", t.percorso.name))
    out = apri_fits_grande(percorso_fits, ny, nx, schede)
    pezzi = []
    passo = RIGHE - RIGHE % rid
    for r0 in range(0, ny, passo):
        r1 = min(ny, r0 + passo)
        with np.errstate(invalid="ignore", divide="ignore"):
            v = np.where(den[r0:r1] > 0, num[r0:r1] / den[r0:r1], np.nan).astype(np.float32)
        out[r0:r1] = v
        r1r = r0 + (r1 - r0) - (r1 - r0) % rid
        if r1r > r0:
            pezzi.append(riduci(v[:r1r - r0], rid))
    out.flush()
    del out, num, den
    for n in ("num.bin", "den.bin"):
        try:
            (temp / n).unlink()
        except OSError:
            pass
    return np.concatenate(pezzi, axis=0)


# =============================================================================
# IMMAGINI
# =============================================================================
def statistiche(img, campioni=2_000_000, seme=1):
    """Fondo cielo e rumore robusti (mediana con taglio iterativo)."""
    v = img[np.isfinite(img)]
    if v.size == 0:
        return 0.0, 1.0
    if v.size > campioni:
        v = np.random.default_rng(seme).choice(v, campioni, replace=False)
    fondo, sigma = float(np.median(v)), float(1.4826 * np.median(np.abs(v - np.median(v))))
    for _ in range(8):
        sel = v[(v > fondo - 3 * sigma) & (v < fondo + 2.5 * sigma)]
        if sel.size < 100:
            break
        fondo = float(np.median(sel))
        sigma = float(1.4826 * np.median(np.abs(sel - fondo))) or sigma
    return fondo, max(sigma, 1e-30)


def per_schermo(a):
    """Dal verso dei file (x verso est, y verso nord, riga 0 a sud) al cielo visto da terra:
    nord in alto, est a sinistra."""
    return a[::-1, ::-1]


def _strisce(ny, passo=1000):
    for r0 in range(0, ny, passo):
        yield slice(r0, min(ny, r0 + passo))


def immagine_bn(ridotte, scrivi=print):
    """Tutti i filtri insieme: MEDIA dei rapporti segnale/rumore dei filtri presenti in ogni pixel
    (così le zone coperte da meno filtri non diventano più scure), poi stiramento asinh.
    Lavora a strisce in float32 (immagini grandi)."""
    stat = {f: statistiche(img) for f, img in ridotte.items()}
    ny, nx = next(iter(ridotte.values())).shape
    sn = np.full((ny, nx), np.nan, np.float32)
    for sl in _strisce(ny):
        somma = np.zeros((sl.stop - sl.start, nx), np.float32)
        conta = np.zeros_like(somma)
        for f, img in ridotte.items():
            fondo, sigma = stat[f]
            v = (img[sl] - np.float32(fondo)) / np.float32(sigma)
            ok = np.isfinite(v)
            somma += np.where(ok, v, 0)
            conta += ok
        with np.errstate(invalid="ignore", divide="ignore"):
            sn[sl] = np.where(conta > 0, somma / np.maximum(conta, 1), np.nan)
    campione = sn[::max(1, ny // 1500), ::max(1, nx // 1500)]
    v = campione[np.isfinite(campione)]
    alto = float(np.percentile(v, 99.97)) if v.size else 1.0
    beta = np.float32(2.0)
    den = np.float32(np.arcsinh((alto + 1.0) / 2.0))
    out = np.zeros((ny, nx), np.uint8)
    for sl in _strisce(ny):
        y = np.arcsinh((np.nan_to_num(sn[sl], nan=-1.0) + 1) / beta) / den
        out[sl] = (np.clip(y, 0, 1) * 255 + 0.5).astype(np.uint8)
    return out


def salva_immagine(arr, percorso, qualita=92):
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    im = Image.fromarray(per_schermo(arr))
    if str(percorso).lower().endswith((".jpg", ".jpeg")):
        im.save(percorso, quality=qualita, subsampling=0)
    else:
        im.save(percorso)
    return im.size


def salva_anteprima(arr, percorso, lato=2000):
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    im = Image.fromarray(per_schermo(arr))
    im.thumbnail((lato, lato), Image.LANCZOS)
    im.save(percorso)
    return im.size


# =============================================================================
# PROGRAMMA
# =============================================================================
def unisci(cartella, uscita=None, rid=2, nome=None, scrivi=print, livella=True):
    cartella = Path(cartella).expanduser()
    file = sorted(p for p in cartella.iterdir() if p.name.endswith("_coadd.asdf") or
                  (p.suffix == ".asdf" and "_coadd" in p.name))
    if not file:
        raise SystemExit(f"Nessun mosaico *_coadd.asdf in {cartella}")
    nome = nome or (cartella.parent.name if cartella.name.upper() in ("L3", "MOSAICI") else cartella.name)
    uscita = Path(uscita).expanduser() if uscita else cartella.parent / "uniti"
    uscita.mkdir(parents=True, exist_ok=True)
    scrivi(f"Unisci mosaici {VERSIONE}: {len(file)} file in {cartella}")
    tasselli = []
    for p in file:
        try:
            tasselli.append(Tassello(p))
        except Exception as e:
            scrivi(f"   salto {p.name}: {e}")
    tasselli = raggruppa(tasselli, scrivi)
    ny, nx, cx, cy = geometria(tasselli)
    t0 = tasselli[0]
    filtri = sorted({t.filtro for t in tasselli})
    # controllo della geometria: il centro di ogni tassello deve tornare alle sue coordinate
    peggiore = 0.0
    for t in tasselli:
        if np.isfinite(t.ra_c):
            ra, dec = pixel_a_cielo(t.col + (t.nx - 1) / 2, t.riga + (t.ny - 1) / 2, t0, cx, cy)
            d = np.hypot((ra - t.ra_c) * np.cos(np.radians(dec)), dec - t.dec_c) * 3600
            peggiore = max(peggiore, float(d))
    scrivi(f"Regione {t0.regione}: tela {nx}×{ny} pixel ({nx * t0.scala * 60:.1f}′ × {ny * t0.scala * 60:.1f}′), "
           f"filtri {', '.join(filtri)}; controllo posizioni: errore massimo {peggiore:.4f}″")
    if peggiore > 0.05:
        raise SystemExit("Le posizioni dei tasselli non tornano: mi fermo per non fare un'unione sbagliata.")
    gb = ny * nx * 4 / 1e9
    libero = shutil.disk_usage(uscita).free / 1e9
    serve = gb * (len(filtri) + 2) + 0.5
    scrivi(f"Ogni FITS sarà di {gb:.2f} GB; servono circa {serve:.1f} GB liberi (ce ne sono {libero:.0f}).")
    if libero < serve:
        raise SystemExit("Spazio su disco insufficiente.")
    temp = Path(tempfile.mkdtemp(prefix=".unione_", dir=uscita))
    ridotte = {}
    fatti = [0]
    totale = len(tasselli)
    inizio = time.time()

    def avanza():
        fatti[0] += 1
        trascorso = time.time() - inizio
        resto = trascorso / fatti[0] * (totale - fatti[0])
        scrivi(f"   avanzamento {fatti[0]}/{totale} tasselli, mancano circa {resto / 60:.0f} min")

    try:
        for filtro in filtri:
            del_filtro = [t for t in tasselli if t.filtro == filtro]
            percorso = uscita / f"{nome}_{filtro}.fits"
            scrivi(f"{filtro}: {len(del_filtro)} tasselli -> {percorso.name}")
            ridotte[filtro] = unisci_filtro(del_filtro, ny, nx, cx, cy, percorso, rid, temp, nome, scrivi, avanza, livella)
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    scrivi("Immagine di controllo in bianco e nero (tutti i filtri)…")
    bn = immagine_bn(ridotte, scrivi)
    dim = salva_immagine(bn, uscita / f"{nome}_bianco_nero.png")
    salva_anteprima(bn, uscita / f"{nome}_bianco_nero_anteprima.png")
    scrivi(f"   {nome}_bianco_nero.png ({dim[0]}×{dim[1]})")
    del bn
    ra_c, dec_c = pixel_a_cielo((nx - 1) / 2, (ny - 1) / 2, t0, cx, cy)
    with open(uscita / f"{nome}_LEGGIMI.txt", "w", encoding="utf-8") as f:
        f.write(f"{nome}: mosaici L3 di Roman uniti con «Unisci mosaici {VERSIONE}» il {time.strftime('%d/%m/%Y %H:%M')}\n\n"
                f"Regione di proiezione {t0.regione}, {len(tasselli)} tasselli, filtri {', '.join(filtri)}.\n"
                f"Tela {nx}×{ny} pixel da {t0.scala * 3600:.4f}″ = {nx * t0.scala * 60:.1f}′ × {ny * t0.scala * 60:.1f}′.\n"
                f"Centro dell'immagine: RA {ra_c:.5f}°, Dec {dec_c:+.5f}°.\n\n"
                f"FITS (uno per filtro, piena risoluzione, MJy/sr, WCS TAN; pixel senza dati = NaN):\n"
                + "".join(f"  {nome}_{fl}.fits ({sum(t.filtro == fl for t in tasselli)} tasselli)\n" for fl in filtri)
                + f"  Fondi dei tasselli {'livellati sulle sovrapposizioni' if livella else 'NON livellati'}.\n"
                f"  I FITS sono pronti per AutoAstroPipe (FILTER, BUNIT, WCS nell'intestazione).\n"
                f"\nImmagine di CONTROLLO (ridotta di {rid}×, nord in alto, est a sinistra):\n"
                f"  {nome}_bianco_nero.png – media dei filtri presenti in ogni pixel (rapporto segnale/rumore), scala asinh\n"
                f"  {nome}_bianco_nero_anteprima.png – versione piccola (2000 pixel)\n\n"
                f"Attenzione: nei FITS x cresce verso est (come nei file di Roman): DS9 e AutoAstroPipe\n"
                f"usano il WCS e mostrano le coordinate giuste; l'immagine può apparire specchiata.\n\n"
                f"Dati della messa in servizio (Prompt, romancal 1.2.0): qualità variabile, possono essere\n"
                f"rielaborati da STScI.\n")
    scrivi(f"Fatto in {(time.time() - inizio) / 60:.1f} min. Risultati in {uscita}")
    return uscita


# =============================================================================
# AUTOTEST (tasselli finti con la stessa geometria dei file veri)
# =============================================================================
def autotest():
    esiti = []
    tmp = Path(tempfile.mkdtemp(prefix="prova_unisci_"))
    try:
        L3 = tmp / "Prova" / "L3"
        L3.mkdir(parents=True)
        n, passo, s = 120, 100, 1.5277777777777777e-05          # tasselli 120 px, sovrapposti di 20
        ra_ref, dec_ref = 51.92307692307693, -37.97987244485199
        rng = np.random.default_rng(3)
        verita = {}
        H = W = passo * 2 + (n - passo)
        # cielo finto: una «galassia» al centro + una stella; diverso per filtro
        yy, xx = np.mgrid[0:H, 0:W]
        for k, filtro in enumerate(("F062", "F158", "F213")):
            cielo = 1.0 + (k + 1) * 50 * np.exp(-((xx - 100) ** 2 + (yy - 90) ** 2) / (2 * 15.0 ** 2))
            if filtro == "F062":                                    # alone più azzurro del nucleo
                cielo = cielo + 4 * np.exp(-((xx - 100) ** 2 + (yy - 90) ** 2) / (2 * 22.0 ** 2))
            cielo[30, 170] += 500                                   # stella a est e a sud
            verita[filtro] = cielo.astype(np.float32)
        # origine della tela: colonna/riga 0 = x_ref 64899.5 nel primo tassello
        X0, Y0 = 64899.5, -50300.5
        for filtro, cielo in verita.items():
            for i in range(2):
                for j in range(2):
                    if filtro == "F062" and j == 0:
                        continue                                    # F062 senza il nucleo della galassia, come per Fornax A
                    c0, r0 = i * passo, j * passo
                    pezzo = cielo[r0:r0 + n, c0:c0 + n] + rng.normal(0, 0.01, (n, n)).astype(np.float32)
                    pezzo = pezzo + np.float32(0.3 * (i - j) + 0.1 * i * j)          # gradino di fondo del tassello
                    peso = np.full((n, n), 4.0 if i == 0 else 1.0, np.float32)
                    if (i, j) == (0, 0):
                        pezzo[5, 5] = np.nan
                    xr, yr = X0 - c0, Y0 - r0
                    rac, decc = RA._deproietta_tan(((n - 1) / 2 - xr) * s, ((n - 1) / 2 - yr) * s, ra_ref, dec_ref)
                    meta = {"model_type": "MosaicModel", "cal_step": {"flux": "COMPLETE"},
                            "instrument": {"name": "WFI", "optical_element": filtro},
                            "wcsinfo": {"ra_ref": ra_ref, "dec_ref": dec_ref, "pixel_scale_ref": s,
                                        "pixel_scale": s, "orientation_ref": 0.0, "x_ref": xr, "y_ref": yr,
                                        "ra": float(rac), "dec": float(decc), "image_shape": [n, n],
                                        "projection": "TAN", "skycell_name": f"052m38x{60 + i}y{36 + j}"}}
                    RA.scrivi_asdf_prova(L3 / f"r09999_p_v01_052m38x{60 + i}y{36 + j}_{filtro.lower()}_coadd.asdf",
                                         {"meta": meta}, {"data": pezzo.astype(np.float32), "weight": peso},
                                         compressione="lz4" if (i + j) % 2 else None)
        righe = []
        out = unisci(L3, rid=2, scrivi=lambda t: righe.append(t))
        h, d = leggi_fits_semplice(out / "Prova_F158.fits")
        esiti.append(("tela delle dimensioni giuste", d.shape == (H, W), f"{d.shape} attesa {(H, W)}"))
        scarto = d - verita["F158"]
        scarto = scarto - np.nanmedian(scarto)                    # i fondi sono giusti a meno di una costante
        esiti.append(("valori al posto giusto e gradini di fondo tolti", float(np.nanmax(np.abs(scarto))) < 0.06,
                      f"scarto massimo {np.nanmax(np.abs(scarto)):.4f} (gradini messi: fino a 0,4)"))
        esiti.append(("pixel senza dati = NaN", bool(np.isnan(d[5, 5])), ""))
        h62, d62 = leggi_fits_semplice(out / "Prova_F062.fits")
        esiti.append(("tassello mancante = NaN", bool(np.isnan(d62[10, 10]) and np.isfinite(d62[H - 5, W - 5])), ""))
        # WCS: la stella (colonna 170, riga 30) deve stare dove dice la proiezione
        ra_s, dec_s = RA._deproietta_tan((170 - (h["CRPIX1"] - 1)) * h["CD1_1"], (30 - (h["CRPIX2"] - 1)) * h["CD2_2"],
                                         h["CRVAL1"], h["CRVAL2"])
        ra_v, dec_v = RA._deproietta_tan((170 - X0) * s, (30 - Y0) * s, ra_ref, dec_ref)
        esiti.append(("WCS del FITS coerente con i file", abs(ra_s - ra_v) < 1e-9 and abs(dec_s - dec_v) < 1e-9,
                      f"{ra_s:.7f} {dec_s:.7f}"))
        controllo = [r for r in righe if "controllo posizioni" in r]
        esiti.append(("controllo delle posizioni dei centri", bool(controllo) and "0.0000″" in controllo[0],
                      controllo[0] if controllo else ""))
        from PIL import Image
        bn = np.asarray(Image.open(out / "Prova_bianco_nero.png"))
        esiti.append(("immagine di controllo scritta (ridotta 2×)", bn.shape == (H // 2, W // 2), f"{bn.shape}"))
        esiti.append(("niente immagine a colori (la fa AutoAstroPipe)", not (out / "Prova_colori.jpg").exists(), ""))
        # orientamento: la stella è a est e a sud -> nell'immagine a SINISTRA e in BASSO
        giusto = int(bn[(H - 1 - 30) // 2, (W - 1 - 170) // 2])            # sud-est -> in basso a sinistra
        sbagliati = [int(bn[30 // 2, (W - 1 - 170) // 2]), int(bn[(H - 1 - 30) // 2, 170 // 2]), int(bn[30 // 2, 170 // 2])]
        esiti.append(("nord in alto, est a sinistra", giusto > 3 * max(sbagliati) and giusto > 100,
                      f"stella {giusto}, posizioni specchiate {sbagliati}"))
        # bianco e nero: nessun gradino fra la zona con 3 filtri e quella con 2 (cielo vuoto)
        a3 = bn[(H - 1 - 200) // 2 - 3:(H - 1 - 200) // 2 + 3, (W - 1 - 60) // 2 - 3:(W - 1 - 60) // 2 + 3].mean()
        a2 = bn[(H - 1 - 15) // 2 - 3:(H - 1 - 15) // 2 + 3, (W - 1 - 30) // 2 - 3:(W - 1 - 30) // 2 + 3].mean()
        esiti.append(("b/n senza gradini dove mancano filtri", abs(a3 - a2) < 12, f"{a3:.0f} contro {a2:.0f}"))
        esiti.append(("LEGGIMI scritto", (out / "Prova_LEGGIMI.txt").exists(), ""))
        esiti.append(("cartella temporanea cancellata", not any(p.name.startswith(".unione_") for p in out.iterdir()), ""))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for nome, ok, dett in esiti:
        print(f"  {'OK ' if ok else 'NO '} {nome}  {dett}")
    buoni = sum(1 for e in esiti if e[1])
    print(f"{buoni}/{len(esiti)} – {'AUTOTEST SUPERATO' if buoni == len(esiti) else 'AUTOTEST FALLITO'}")
    return buoni == len(esiti)


def controlla_pacchetti():
    mancano = []
    for mod, pacchetto in (("numpy", "python3-numpy"), ("yaml", "python3-yaml"), ("PIL", "python3-pil")):
        try:
            __import__(mod)
        except ImportError:
            mancano.append(pacchetto)
    if mancano:
        raise SystemExit("Mancano dei pacchetti Python. Installali con:\n    sudo apt install " + " ".join(mancano))
    try:
        import lz4.block  # noqa: F401
    except ImportError:
        print("Nota: manca il pacchetto lz4 (sudo apt install python3-lz4). Se i file di Roman sono compressi\n"
              "con lz4 la lettura funziona lo stesso ma è MOLTO più lenta.", flush=True)


def main():
    controlla_pacchetti()
    a = argparse.ArgumentParser(description="Unisce i mosaici L3 di Roman (skycell) in un'immagine sola.")
    a.add_argument("cartella", nargs="?", help="cartella con i file *_coadd.asdf (es. Fornax_A/L3)")
    a.add_argument("--riduzione", type=int, default=2, help="riduzione delle immagini PNG/JPG (1 = piena)")
    a.add_argument("--uscita", help="cartella dei risultati (predefinita: accanto a L3, «uniti»)")
    a.add_argument("--nome", help="nome dell'oggetto (predefinito: la cartella sopra L3)")
    a.add_argument("--non-livellare", action="store_true", help="non correggere i gradini di fondo fra i tasselli")
    a.add_argument("--autotest", action="store_true")
    o = a.parse_args()
    if o.autotest:
        sys.exit(0 if autotest() else 1)
    if not o.cartella:
        a.error("indica la cartella dei mosaici")
    unisci(o.cartella, o.uscita, max(1, o.riduzione), o.nome, scrivi=lambda t: print(t, flush=True),
           livella=not o.non_livellare)


if __name__ == "__main__":
    main()
