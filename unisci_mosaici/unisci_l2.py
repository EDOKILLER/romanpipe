#!/usr/bin/env python3
"""
UNISCI L2 2.0 – mosaico dei file L2 di Roman (_cal.asdf, un rivelatore per file).

I file L2 sono le immagini dei singoli rivelatori, con le loro distorsioni: vanno RICAMPIONATI.
La geometria vera di ogni file è il gwcs (meta.wcs: rivelatore -> V2V3 -> cielo, già allineato a
Gaia da STScI), letto con gwcs_mini (verificato: gli angoli del rivelatore tornano esattamente
sulle coordinate di meta.wcsinfo.s_region).

Griglia d'uscita: la stessa proiezione dei mosaici L3 di STScI (regione della griglia del cielo,
TAN), con pixel da 0,11″ (la risoluzione dei rivelatori): ogni pixel copre esattamente 2×2 pixel
dei mosaici L3. Se accanto c'è la cartella L3 la griglia si prende da lì, altrimenti si crea.

Passi, per ogni filtro:
  1. per ogni file: gwcs su una maglia di punti -> polinomio inverso (tela -> rivelatore), con il
     suo scarto; conversione DN/s -> MJy/sr con meta.photometry.conversion_megajanskys;
  2. livelli: il fondo e il guadagno cambiano da un file all'altro; mediane a blocchi 16×16 portate
     sulla tela; nelle sovrapposizioni la retta fra due file dà il rapporto dei guadagni (dove c'è
     luce di galassia) e poi lo scalino di fondo; minimi quadrati (media dei log-guadagni = 0, somma
     degli scalini = 0);
  3. ricampionamento bilineare dei pixel buoni (dq senza DO_NOT_USE / NON_SCIENCE), media pesata
     (peso per esposizione = 1/mediana(err²));
  4. secondo passaggio: si scartano i pixel lontani dalla media (raggi cosmici, pixel caldi);
  5. se ci sono i mosaici L3 già uniti (cartella «uniti»), confronto: spostamento e rapporto di flusso.
Risultato: un FITS per filtro (MJy/sr, WCS, FILTER) da elaborare in AutoAstroPipe, più un'immagine
in bianco e nero di CONTROLLO per vedere se il mosaico è venuto bene.

Uso:
    python3 unisci_l2.py CARTELLA_L2 [--filtri F062,F158] [--uscita CART] [--nome Fornax_A]
                         [--senza-rigetto] [--max-file N] [--riduzione 2]
    python3 unisci_l2.py --autotest
"""
import argparse
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import roman_asdf as RA          # noqa: E402
import gwcs_mini as GW           # noqa: E402
import unisci_mosaici as UM      # noqa: E402

VERSIONE = "2.0"
DO_NOT_USE, NON_SCIENCE = 1, 1 << 9
BLOCCO = 16                      # blocchi per i livelli
MAGLIA = 64                      # passo della maglia per il polinomio inverso
GRADO = 5
RIGHE = 256


# =============================================================================
# GRIGLIA (stessa proiezione dei mosaici L3, pixel 2×)
# =============================================================================
class Griglia:
    """Tela TAN: pixel (u, v) 0-based; ξ = (u - cu)·scala verso EST, η = (v - cv)·scala verso NORD."""

    def __init__(self, ra0, dec0, scala, cu, cv, nx, ny, regione=""):
        self.ra0, self.dec0, self.scala = float(ra0), float(dec0), float(scala)
        self.cu, self.cv, self.nx, self.ny = float(cu), float(cv), int(nx), int(ny)
        self.regione = regione
        self.sx = self.sy = 0          # di quanti pixel L2 la tela è stata allargata a sinistra/in basso

    def da_cielo(self, ra, dec):
        xi, eta = RA._proietta_tan(ra, dec, self.ra0, self.dec0)
        return xi / self.scala + self.cu, eta / self.scala + self.cv

    def a_cielo(self, u, v):
        return RA._deproietta_tan((np.asarray(u) - self.cu) * self.scala, (np.asarray(v) - self.cv) * self.scala,
                                  self.ra0, self.dec0)

    def schede(self):
        return [("WCSAXES", 2), ("CTYPE1", "RA---TAN"), ("CTYPE2", "DEC--TAN"), ("CUNIT1", "deg"), ("CUNIT2", "deg"),
                ("CRPIX1", self.cu + 1.0), ("CRPIX2", self.cv + 1.0), ("CRVAL1", self.ra0), ("CRVAL2", self.dec0),
                ("CD1_1", self.scala, "x cresce verso EST"), ("CD1_2", 0.0), ("CD2_1", 0.0),
                ("CD2_2", self.scala, "y cresce verso NORD"), ("RADESYS", "ICRS"),
                ("L3DX", self.sx, "pixel L2 (i,j) = pixel L3 2(i-L3DX), 2(j-L3DY)"), ("L3DY", self.sy)]


def griglia_da_l3(cartella_l3, fattore=2):
    """La griglia dei mosaici L3 (unisci_mosaici.geometria) con pixel fattore× più grandi, allineati:
    il pixel L2 (i, j) copre i pixel L3 (2i..2i+1, 2j..2j+1)."""
    file = sorted(Path(cartella_l3).glob("*_coadd.asdf"))
    if not file:
        return None
    tas = UM.raggruppa([UM.Tassello(p) for p in file], lambda t: None)
    ny3, nx3, cx3, cy3 = UM.geometria(tas)
    t0 = tas[0]
    # centro del pixel L2 C = centro dei pixel L3 f·C .. f·C+f-1 -> colonna L3 f·C + (f-1)/2
    cu = (cx3 - (fattore - 1) / 2) / fattore
    cv = (cy3 - (fattore - 1) / 2) / fattore
    return Griglia(t0.ra_ref, t0.dec_ref, t0.scala * fattore, cu, cv, -(-nx3 // fattore), -(-ny3 // fattore),
                   t0.regione), (ny3, nx3, cx3, cy3, t0)


def estendi(g, impronte):
    """Allarga la tela (di pixel interi) perché contenga tutte le impronte (u, v) dei file."""
    us = np.concatenate([i[0] for i in impronte])
    vs = np.concatenate([i[1] for i in impronte])
    sx = int(np.ceil(max(0.0, -us.min() + 2)))
    sy = int(np.ceil(max(0.0, -vs.min() + 2)))
    g.cu += sx
    g.cv += sy
    g.sx += sx
    g.sy += sy
    g.nx = max(g.nx + sx, int(np.ceil(us.max() + sx + 2)))
    g.ny = max(g.ny + sy, int(np.ceil(vs.max() + sy + 2)))
    return sx, sy


# =============================================================================
# UN FILE L2
# =============================================================================
class EspL2:
    def __init__(self, percorso):
        self.percorso = Path(percorso)
        f = RA.FileRoman(self.percorso, usa_libreria=False)
        self.wcs = GW.Gwcs(RA._valore(f.meta, "wcs"))
        nodo = f._nodo_dati()
        self.ny, self.nx = (int(v) for v in RA._prendi(nodo, "shape"))
        filtro = RA._cerca(f.meta, "optical_element")
        if not filtro:
            m = re.search(r"_(f\d{3})_", self.percorso.name, re.I)
            filtro = m.group(1) if m else "?"
        self.filtro = str(filtro).upper()
        self.unita = f.unita() or ""
        conv = RA._valore(f.meta, "photometry", "conversion_megajanskys")
        flusso = str(RA._valore(f.meta, "cal_step", "flux") or "")
        if flusso.upper() == "COMPLETE":
            self.conv = 1.0
        elif conv is None:
            raise ValueError("manca meta.photometry.conversion_megajanskys")
        else:
            self.conv = float(conv)
        self.rivelatore = str(RA._valore(f.meta, "instrument", "detector") or "")
        f.chiudi()
        self.scalino = 0.0
        self.guadagno = 1.0
        self.pendenze = (0.0, 0.0)
        self.peso = 1.0

    # --- geometria
    def impronta(self, g, passo=MAGLIA):
        xs = np.arange(-0.5, self.nx - 0.5 + 1e-9, passo)
        if xs[-1] < self.nx - 0.5:
            xs = np.append(xs, self.nx - 0.5)
        ys = np.arange(-0.5, self.ny - 0.5 + 1e-9, passo)
        if ys[-1] < self.ny - 0.5:
            ys = np.append(ys, self.ny - 0.5)
        X, Y = np.meshgrid(xs, ys)
        ra, dec = self.wcs.cielo(X, Y)
        U, V = g.da_cielo(ra, dec)
        self.maglia = (X.ravel(), Y.ravel(), U.ravel(), V.ravel())
        bordo = np.concatenate([U[0], U[-1], U[:, 0], U[:, -1]]), np.concatenate([V[0], V[-1], V[:, 0], V[:, -1]])
        return bordo

    def adatta_inverso(self):
        """Polinomio (grado GRADO) tela -> rivelatore, adattato sulla maglia; scarto su punti intermedi."""
        X, Y, U, V = self.maglia
        self.u0, self.v0 = U.mean(), V.mean()
        self.s = max(np.ptp(U), np.ptp(V)) / 2
        A = self._base((U - self.u0) / self.s, (V - self.v0) / self.s)
        self.cx = np.linalg.lstsq(A, X, rcond=None)[0]
        self.cy = np.linalg.lstsq(A, Y, rcond=None)[0]
        # controllo su punti NON usati per l'adattamento (a metà della maglia)
        xs = np.arange(MAGLIA / 2, self.nx, MAGLIA * 3)
        ys = np.arange(MAGLIA / 2, self.ny, MAGLIA * 3)
        Xc, Yc = np.meshgrid(xs, ys)
        ra, dec = self.wcs.cielo(Xc, Yc)
        Uc, Vc = self._griglia.da_cielo(ra, dec)
        xp, yp = self.inverso(Uc, Vc)
        self.scarto = float(np.max(np.hypot(xp - Xc, yp - Yc)))
        return self.scarto

    @staticmethod
    def _base(a, b):
        col = []
        for i in range(GRADO + 1):
            for j in range(GRADO + 1 - i):
                col.append(a ** i * b ** j)
        return np.stack(col, axis=-1)

    def inverso(self, U, V):
        a = (np.asarray(U, float) - self.u0) / self.s
        b = (np.asarray(V, float) - self.v0) / self.s
        x = np.zeros(np.broadcast(a, b).shape)
        y = np.zeros_like(x)
        k = 0
        pot_a = np.ones_like(x)
        for i in range(GRADO + 1):
            pot_b = np.ones_like(x)
            for j in range(GRADO + 1 - i):
                t = pot_a * pot_b
                x += self.cx[k] * t
                y += self.cy[k] * t
                k += 1
                pot_b = pot_b * b
            pot_a = pot_a * a
        return x, y

    def inverso_striscia(self, uu, vv):
        """Come inverso() su tutta la griglia uu × vv, ma veloce: per ogni riga il polinomio in a ha
        coefficienti che dipendono solo da b, quindi x = C(b) @ [a^0..a^G] (prodotto di matrici)."""
        a = (np.asarray(uu, float) - self.u0) / self.s
        b = (np.asarray(vv, float) - self.v0) / self.s
        Pa = np.vstack([a ** i for i in range(GRADO + 1)])          # (G+1, ncol)
        Pb = np.vstack([b ** j for j in range(GRADO + 1)])          # (G+1, nrig)
        Cx = np.zeros((len(b), GRADO + 1))
        Cy = np.zeros((len(b), GRADO + 1))
        k = 0
        for i in range(GRADO + 1):
            for j in range(GRADO + 1 - i):
                Cx[:, i] += self.cx[k] * Pb[j]
                Cy[:, i] += self.cy[k] * Pb[j]
                k += 1
        return Cx @ Pa, Cy @ Pa

    def prepara(self, g):
        self._griglia = g
        bordo = self.impronta(g)
        self.adatta_inverso()
        # derivate delle coordinate normalizzate del rivelatore rispetto alla tela (al centro)
        uc, vc = self.u0, self.v0
        x1, y1 = self.inverso(np.array([uc - 50.0, uc + 50.0, uc, uc]), np.array([vc, vc, vc - 50.0, vc + 50.0]))
        hx, hy = (self.nx - 1) / 2, (self.ny - 1) / 2
        self.jac = (((x1[1] - x1[0]) / 100 / hx, (x1[3] - x1[2]) / 100 / hx),
                    ((y1[1] - y1[0]) / 100 / hy, (y1[3] - y1[2]) / 100 / hy))
        U, V = bordo
        self.u_min = max(0, int(np.floor(U.min())))
        self.u_max = min(g.nx, int(np.ceil(U.max())) + 1)
        self.v_min = max(0, int(np.floor(V.min())))
        self.v_max = min(g.ny, int(np.ceil(V.max())) + 1)
        return bordo

    # --- dati
    def leggi(self):
        f = RA.FileRoman(self.percorso, usa_libreria=False)
        d = np.asarray(f._array(f._nodo_dati()), dtype=np.float32) * np.float32(self.conv)
        dq = RA._prendi(f.radice, "dq")
        dq = np.asarray(f._array(dq)) if dq is not None else np.zeros(d.shape, np.uint32)
        er = RA._prendi(f.radice, "err")
        er = np.asarray(f._array(er), dtype=np.float32) * np.float32(self.conv) if er is not None else None
        f.chiudi()
        buono = np.isfinite(d) & ((dq & (DO_NOT_USE | NON_SCIENCE)) == 0)
        if er is not None:
            buono &= np.isfinite(er) & (er > 0)
            self.peso = float(1.0 / max(np.median(er[buono]) ** 2, 1e-30)) if buono.any() else 0.0
        return d, buono, er

    def campiona_griglia(self, d, buono, fattore=BLOCCO, b=8):
        """Valori del file negli STESSI punti della tela per tutti i file: centri delle celle
        fattore×fattore della tela. Mediane a blocchi b×b del rivelatore (robuste alle stelle),
        poi interpolazione bilineare della mappa delle mediane nella posizione esatta del punto.
        Restituisce (indici delle celle, valori)."""
        import warnings
        ny, nx = (self.ny // b) * b, (self.nx // b) * b
        dd = np.where(buono[:ny, :nx], d[:ny, :nx], np.nan).reshape(ny // b, b, nx // b, b)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            med = np.nanmedian(dd.transpose(0, 2, 1, 3).reshape(ny // b, nx // b, b * b), axis=-1)
        c0 = int(np.ceil((self.u_min - (fattore - 1) / 2) / fattore))
        c1 = int(np.floor((self.u_max - 1 - (fattore - 1) / 2) / fattore))
        r0 = int(np.ceil((self.v_min - (fattore - 1) / 2) / fattore))
        r1 = int(np.floor((self.v_max - 1 - (fattore - 1) / 2) / fattore))
        if c1 < c0 or r1 < r0:
            return np.zeros(0, np.int64), np.zeros(0), np.zeros(0), np.zeros(0)
        cc = np.arange(c0, c1 + 1)
        rr = np.arange(r0, r1 + 1)
        x, y = self.inverso_striscia(cc * fattore + (fattore - 1) / 2, rr * fattore + (fattore - 1) / 2)
        # coordinate nella mappa delle mediane (centro del blocco k = k·b + (b-1)/2)
        X = (x - (b - 1) / 2) / b
        Y = (y - (b - 1) / 2) / b
        my, mx = med.shape
        dentro = (X >= 0) & (X <= mx - 1) & (Y >= 0) & (Y <= my - 1)
        Xc = np.clip(X, 0, mx - 1.000001)
        Yc = np.clip(Y, 0, my - 1.000001)
        x0 = Xc.astype(int)
        y0 = Yc.astype(int)
        fx, fy = Xc - x0, Yc - y0
        v = ((1 - fx) * (1 - fy) * med[y0, x0] + fx * (1 - fy) * med[y0, x0 + 1] +
             (1 - fx) * fy * med[y0 + 1, x0] + fx * fy * med[y0 + 1, x0 + 1])
        ok = dentro & np.isfinite(v)
        R, C = np.meshgrid(rr, cc, indexing="ij")
        idx = R.astype(np.int64) * 1_000_000 + C
        xn = (x - (self.nx - 1) / 2) / ((self.nx - 1) / 2)
        yn = (y - (self.ny - 1) / 2) / ((self.ny - 1) / 2)
        return idx[ok], v[ok].astype(np.float64), xn[ok], yn[ok]

    def ricampiona(self, d, buono, extra=None):
        """Genera (v0, v1, u0, u1, valori, validi[, extra campionato]) a strisce di righe della tela."""
        uu = np.arange(self.u_min, self.u_max)
        for r0 in range(self.v_min, self.v_max, RIGHE):
            r1 = min(self.v_max, r0 + RIGHE)
            x, y = self.inverso_striscia(uu, np.arange(r0, r1))
            dentro = (x >= -0.5) & (x <= self.nx - 0.5) & (y >= -0.5) & (y <= self.ny - 0.5)
            sel = np.flatnonzero(dentro)
            if sel.size == 0:
                continue
            xs = np.clip(x.ravel()[sel], 0, self.nx - 1)
            ys = np.clip(y.ravel()[sel], 0, self.ny - 1)
            x0 = np.minimum(xs.astype(np.int32), self.nx - 2)
            y0 = np.minimum(ys.astype(np.int32), self.ny - 2)
            fx = (xs - x0).astype(np.float32)
            fy = (ys - y0).astype(np.float32)
            lin = y0.astype(np.int64) * self.nx + x0
            dpi, bpi = d.ravel(), buono.ravel()
            epi = extra.ravel() if extra is not None else None
            somma = np.zeros(sel.size, np.float32)
            pesi = np.zeros(sel.size, np.float32)
            somma_e = np.zeros(sel.size, np.float32) if extra is not None else None
            for off, w in ((0, (1 - fx) * (1 - fy)), (1, fx * (1 - fy)), (self.nx, (1 - fx) * fy), (self.nx + 1, fx * fy)):
                ii = lin + off
                wb = np.where(bpi[ii], w, np.float32(0))
                somma += wb * np.where(bpi[ii], dpi[ii], np.float32(0))
                pesi += wb
                if extra is not None:
                    somma_e += wb * np.where(bpi[ii], epi[ii], np.float32(0))
            buoni = pesi > 0.5
            val = np.full(x.shape, np.nan, np.float32)
            ok = np.zeros(x.shape, bool)
            with np.errstate(invalid="ignore", divide="ignore"):
                val.ravel()[sel] = np.where(buoni, somma / np.maximum(pesi, 1e-6), np.nan)
            ok.ravel()[sel] = buoni
            ext = None
            if extra is not None:
                ext = np.full(x.shape, np.nan, np.float32)
                with np.errstate(invalid="ignore", divide="ignore"):
                    ext.ravel()[sel] = np.where(buoni, somma_e / np.maximum(pesi, 1e-6), np.nan)
            yield r0, r1, self.u_min, self.u_max, val, ok, ext


# =============================================================================
# LIVELLI DEL FONDO FRA LE ESPOSIZIONI
# =============================================================================
def livelli(esp, g, scrivi=print, fattore=BLOCCO):
    """Uno scalino per file dalle sovrapposizioni (mediane a blocchi sulla tela ridotta di «fattore»)."""
    campioni = []
    for k, e in enumerate(esp):
        d, buono, _ = e.leggi()
        campioni.append(e.campiona_griglia(d, buono, fattore))
        if (k + 1) % 20 == 0:
            scrivi(f"   livelli: letti {k + 1}/{len(esp)} file")
    coppie = []
    for i in range(len(esp)):
        for j in range(i + 1, len(esp)):
            a, b = esp[i], esp[j]
            if a.u_max <= b.u_min or b.u_max <= a.u_min or a.v_max <= b.v_min or b.v_max <= a.v_min:
                continue
            comuni, ia, ib = np.intersect1d(campioni[i][0], campioni[j][0], return_indices=True)
            if comuni.size >= 30:
                coppie.append((i, j, campioni[i][1][ia], campioni[j][1][ib],
                               campioni[i][2][ia], campioni[i][3][ia], campioni[j][2][ib], campioni[j][3][ib]))
    if not coppie:
        scrivi("   livelli: nessuna sovrapposizione fra i file, niente correzione")
        return
    n = len(esp)

    def risolvi(eq, vincolo_peso):
        """Minimi quadrati p_i - p_j = d_ij (pesati) con somma dei p = 0."""
        A = np.zeros((len(eq) + 1, n))
        y = np.zeros(len(eq) + 1)
        w = np.ones(len(eq) + 1)
        for k, (i, j, dd, ww) in enumerate(eq):
            A[k, i], A[k, j], y[k], w[k] = 1.0, -1.0, dd, ww
        A[-1, :] = 1.0
        w[-1] = vincolo_peso * w[:-1].max()
        return np.linalg.lstsq(A * w[:, None], y * w, rcond=None)[0]

    # 1) GUADAGNI: dove la sovrapposizione copre luci diverse (alone della galassia) la retta
    #    b = s·a + c dà il rapporto dei guadagni; log s = l_i - l_j
    eq_g = []
    for i, j, va, vb, *_ in coppie:
        q10, q90 = np.percentile(va, [10, 90])
        if q90 - q10 < 0.03 or va.size < 60:                 # solo cielo: il guadagno non si misura
            continue
        # Theil-Sen: mediana delle pendenze fra coppie di punti con luci abbastanza diverse
        # (robusta alle stelle e agli errori su entrambi i valori; la regressione semplice sottostima)
        rng = np.random.default_rng(i * 100003 + j)
        n_c = min(20000, va.size * (va.size - 1) // 2)
        p1 = rng.integers(0, va.size, n_c)
        p2 = rng.integers(0, va.size, n_c)
        da = va[p1] - va[p2]
        sel = np.abs(da) > 0.2 * (q90 - q10)
        if sel.sum() < 50:
            continue
        pend = float(np.median((vb[p1] - vb[p2])[sel] / da[sel]))
        if not (0.7 < pend < 1.4):
            continue
        eq_g.append((i, j, float(np.log(pend)), np.sqrt(va.size) * min(1.0, (q90 - q10) / 0.3)))
    guad = np.exp(risolvi(eq_g, 10)) if eq_g else np.ones(n)
    collegati = {k for i, j, _, _ in eq_g for k in (i, j)}
    for k in range(n):
        if k not in collegati:
            guad[k] = 1.0
    # 2) PIANI dopo i guadagni: ogni file ha un fondo o + px·xn + py·yn (xn, yn = coordinate del
    #    rivelatore fra -1 e 1). In ogni punto comune: P_i(punto) - P_j(punto) = g_i·a - g_j·b.
    #    Minimi quadrati con equazioni normali (3 incognite per file), due giri con taglio dei punti
    #    anomali (stelle), somma degli scalini e delle pendenze = 0, piccola penalità sulle pendenze.
    m = 3 * n
    sol = np.zeros(m)
    for giro in range(3):
        AtA = np.zeros((m, m))
        Atb = np.zeros(m)
        resti = []
        for i, j, va, vb, xi, yi, xj, yj in coppie:
            y = guad[i] * va - guad[j] * vb
            M = np.stack([np.ones_like(xi), xi, yi, -np.ones_like(xj), -xj, -yj], axis=1)
            col = [3 * i, 3 * i + 1, 3 * i + 2, 3 * j, 3 * j + 1, 3 * j + 2]
            r = y - M @ sol[col]
            if giro > 0:
                sig = 1.4826 * np.median(np.abs(r - np.median(r))) + 1e-12
                tieni = np.abs(r - np.median(r)) < 3 * sig
                M, y, r = M[tieni], y[tieni], r[tieni]
            resti.append(np.median(np.abs(r)))
            w = 1.0 / np.sqrt(max(len(y), 1))                 # ogni sovrapposizione pesa più o meno uguale
            AtA[np.ix_(col, col)] += w * (M.T @ M)
            Atb[col] += w * (M.T @ y)
        scala_p = np.trace(AtA) / m
        # vincoli (le differenze fra file non vedono ciò che è comune a tutti):
        #   somma degli scalini = 0; somma delle pendenze ESPRESSE SUL CIELO (∂P/∂u, ∂P/∂v) = 0
        v = np.zeros(m)
        v[0::3] = 1.0
        AtA += 10 * scala_p * np.outer(v, v)
        for asse in range(2):
            v = np.zeros(m)
            for k, e in enumerate(esp):
                v[3 * k + 1] = e.jac[0][asse]                 # ∂xn/∂u o ∂xn/∂v
                v[3 * k + 2] = e.jac[1][asse]                 # ∂yn/∂u o ∂yn/∂v
            v /= max(np.abs(v).max(), 1e-30)
            AtA += 10 * scala_p * np.outer(v, v)
        AtA[np.arange(1, m, 3), np.arange(1, m, 3)] += 1e-3 * scala_p
        AtA[np.arange(2, m, 3), np.arange(2, m, 3)] += 1e-3 * scala_p
        AtA[np.arange(0, m, 3), np.arange(0, m, 3)] += 1e-6 * scala_p
        sol = np.linalg.solve(AtA, Atb)
    o, px, py = sol[0::3], sol[1::3], sol[2::3]
    resto = float(np.median(resti))
    for e, gk, a0, a1, a2 in zip(esp, guad, o, px, py):
        e.guadagno = float(gk)
        e.scalino = float(a0)
        e.pendenze = (float(a1), float(a2))
    collegati_o = {k for c in coppie for k in c[:2]}
    isolati = n - len(collegati_o)
    pend_max = float(np.max(np.hypot(px, py)))
    scrivi(f"   livelli: {len(coppie)} sovrapposizioni; guadagni su {len(eq_g)} coppie: da {guad.min():.3f} a "
           f"{guad.max():.3f}; scalini da {o.min():.3g} a {o.max():.3g}, pendenze fino a {pend_max:.3g} MJy/sr "
           f"da centro a bordo (resto mediano {resto:.2g}){f'; {isolati} file senza vicini' if isolati else ''}")


# =============================================================================
# UNIONE DI UN FILTRO
# =============================================================================
def unisci_filtro(esp, g, percorso_fits, temp, nome, rid, rigetto=True, scrivi=print):
    filtro = esp[0].filtro
    num = np.memmap(temp / "num.bin", dtype=np.float32, mode="w+", shape=(g.ny, g.nx))
    den = np.memmap(temp / "den.bin", dtype=np.float32, mode="w+", shape=(g.ny, g.nx))
    inizio = time.time()
    passaggi = 2 if rigetto else 1
    media = None
    scartati = 0
    totali = 0
    for passo in range(passaggi):
        if passo == 1:
            media = np.memmap(temp / "media.bin", dtype=np.float32, mode="w+", shape=(g.ny, g.nx))
            for r0 in range(0, g.ny, 1000):
                r1 = min(g.ny, r0 + 1000)
                with np.errstate(invalid="ignore", divide="ignore"):
                    media[r0:r1] = np.where(den[r0:r1] > 0, num[r0:r1] / den[r0:r1], np.nan)
            num[:] = 0
            den[:] = 0
        for k, e in enumerate(esp, 1):
            d, buono, er = e.leggi()
            d = d * np.float32(e.guadagno) - np.float32(e.scalino)
            if e.pendenze != (0.0, 0.0):
                xn = (np.arange(e.nx, dtype=np.float32) - (e.nx - 1) / 2) / ((e.nx - 1) / 2)
                yn = (np.arange(e.ny, dtype=np.float32) - (e.ny - 1) / 2) / ((e.ny - 1) / 2)
                d = d - np.float32(e.pendenze[0]) * xn[None, :] - np.float32(e.pendenze[1]) * yn[:, None]
            if er is not None:
                er = er * np.float32(e.guadagno)
            for r0, r1, u0, u1, val, ok, ev in e.ricampiona(d, buono, er if passo == 1 else None):
                if passo == 1:
                    m = np.asarray(media[r0:r1, u0:u1])
                    fuori = ok & np.isfinite(m) & (np.abs(val - m) > 5 * ev + 0.1 * np.abs(m))
                    scartati += int(fuori.sum())
                    totali += int(ok.sum())
                    ok = ok & ~fuori
                w = np.float32(e.peso)
                sl = (slice(r0, r1), slice(u0, u1))
                num[sl] += np.where(ok, val * w, 0)
                den[sl] += np.where(ok, w, 0)
            trascorso = time.time() - inizio
            fatti = passo * len(esp) + k
            resto = trascorso / fatti * (passaggi * len(esp) - fatti)
            scrivi(f"   {filtro}: passaggio {passo + 1}/{passaggi}, file {k}/{len(esp)} "
                   f"({e.percorso.name[:40]}…), mancano circa {resto / 60:.0f} min")
    if rigetto and totali:
        scrivi(f"   {filtro}: scartati {scartati} pixel anomali ({100 * scartati / totali:.3f}%)")
    schede = [("OBJECT", nome), ("TELESCOP", "ROMAN"), ("INSTRUME", "WFI"), ("FILTER", filtro),
              ("BUNIT", "MJy/sr"), ("NCOMBINE", len(esp), "file L2 ricampionati"),
              ("REGIONE", g.regione)] + g.schede() + [
              ("ORIGIN", f"Unisci L2 {VERSIONE}"),
              ("COMMENT", "File L2 ricampionati (bilineare) con il gwcs di ogni file;"),
              ("COMMENT", "DN/s -> MJy/sr con meta.photometry; fondi livellati fra le esposizioni;"),
              ("COMMENT", "media pesata (1/mediana err^2)" + ("; pixel anomali scartati." if rigetto else "."))]
    out = UM.apri_fits_grande(percorso_fits, g.ny, g.nx, schede)
    pezzi = []
    passo_r = 1000 - 1000 % rid
    for r0 in range(0, g.ny, passo_r):
        r1 = min(g.ny, r0 + passo_r)
        with np.errstate(invalid="ignore", divide="ignore"):
            v = np.where(den[r0:r1] > 0, num[r0:r1] / den[r0:r1], np.nan).astype(np.float32)
        out[r0:r1] = v
        r1r = r0 + (r1 - r0) - (r1 - r0) % rid
        if r1r > r0:
            pezzi.append(UM.riduci(v[:r1r - r0], rid) if rid > 1 else v[:r1r - r0])
    out.flush()
    del out, num, den, media
    for n in ("num.bin", "den.bin", "media.bin"):
        try:
            (temp / n).unlink()
        except OSError:
            pass
    return np.concatenate(pezzi, axis=0)


# =============================================================================
# CONFRONTO CON I MOSAICI L3 DI STScI
# =============================================================================
def _media_mobile(a, r):
    """Media su un quadrato (2r+1)×(2r+1) con le somme cumulate (bordi: finestra ridotta)."""
    k = 2 * r + 1
    p = np.pad(a, r, mode="edge")
    c = np.cumsum(np.cumsum(p, axis=0), axis=1)
    c = np.pad(c, ((1, 0), (1, 0)))
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


def confronta_l3(percorso_l2, percorso_l3, fattore=2, scrivi=print):
    """Riduce l'L3 di «fattore» (stessa griglia dell'L2) e misura spostamento e rapporto di flusso
    in alcune zone con molta struttura coperte da entrambi."""
    h2, d2 = UM.leggi_fits_semplice(percorso_l2)
    h3, d3 = UM.leggi_fits_semplice(percorso_l3)
    sx, sy = int(h2.get("L3DX", 0)), int(h2.get("L3DY", 0))
    ny, nx = d2.shape
    z = 1024
    while z > 64 and z > 0.35 * min(ny, nx):
        z //= 2
    p = max(1, z // 64)
    zone = []
    for v0 in range(sy, ny - z + 1, z // 2):
        for u0 in range(sx, nx - z + 1, z // 2):
            b0, b1 = fattore * (v0 - sy), fattore * (u0 - sx)
            if b0 + fattore * z > d3.shape[0] or b1 + fattore * z > d3.shape[1]:
                continue
            a = np.asarray(d2[v0:v0 + z:p, u0:u0 + z:p])
            b = np.asarray(d3[b0:b0 + fattore * z:fattore * p, b1:b1 + fattore * z:fattore * p])
            if np.isfinite(a).mean() > 0.98 and np.isfinite(b).mean() > 0.98:
                zone.append((float(np.nanstd(b)), v0, u0))
    if not zone:
        scrivi("   confronto con L3: nessuna zona in comune")
        return None
    zone.sort(reverse=True)
    risultati = []
    for _, v0, u0 in zone[:3]:
        a = np.asarray(d2[v0:v0 + z, u0:u0 + z], dtype=np.float64)
        b0, b1 = fattore * (v0 - sy), fattore * (u0 - sx)
        b = np.asarray(d3[b0:b0 + fattore * z, b1:b1 + fattore * z], dtype=np.float64)
        b = b.reshape(z, fattore, z, fattore).mean(axis=(1, 3))
        ok = np.isfinite(a) & np.isfinite(b)
        fa, fb = np.median(a[ok]), np.median(b[ok])
        A = np.where(ok, a - fa, 0)
        B = np.where(ok, b - fb, 0)
        # solo i dettagli fini (sorgenti compatte): tolgo la luce diffusa con una media mobile 15×15
        Ah, Bh = A - _media_mobile(A, 7), B - _media_mobile(B, 7)
        F = np.fft.fft2(Ah) * np.conj(np.fft.fft2(Bh))
        c = np.real(np.fft.ifft2(F))
        iy, ix = np.unravel_index(np.argmax(c), c.shape)

        def sub(cm, c0, cp):
            den = cm - 2 * c0 + cp
            return 0.0 if den == 0 else 0.5 * (cm - cp) / den
        dy = iy + sub(c[iy - 1, ix], c[iy, ix], c[(iy + 1) % z, ix])
        dx = ix + sub(c[iy, ix - 1], c[iy, ix], c[iy, (ix + 1) % z])
        dy = dy - z if dy > z / 2 else dy
        dx = dx - z if dx > z / 2 else dx
        # flusso: luce diffusa su blocchi 16×16 (la nitidezza diversa dei due ricampionamenti non conta),
        # pendenza di Theil-Sen fra i blocchi L2 e L3 (indipendente dai fondi)
        k = 16
        zz = (z // k) * k
        okb = ok[:zz, :zz].reshape(zz // k, k, zz // k, k).mean(axis=(1, 3)) > 0.95
        ab = np.where(ok, a, 0)[:zz, :zz].reshape(zz // k, k, zz // k, k).mean(axis=(1, 3))[okb]
        bb = np.where(ok, b, 0)[:zz, :zz].reshape(zz // k, k, zz // k, k).mean(axis=(1, 3))[okb]
        rapporto = float("nan")
        if bb.size > 30 and np.ptp(bb) > 0:
            rng = np.random.default_rng(1)
            p1, p2 = rng.integers(0, bb.size, 20000), rng.integers(0, bb.size, 20000)
            dbb = bb[p1] - bb[p2]
            sel = np.abs(dbb) > 0.2 * (np.percentile(bb, 90) - np.percentile(bb, 10))
            if sel.sum() > 50:
                rapporto = float(np.median((ab[p1] - ab[p2])[sel] / dbb[sel]))
        risultati.append((dx, dy, rapporto))
    r = np.array(risultati)
    scala = abs(float(h2["CD1_1"])) * 3600
    dx, dy, rap = np.median(r[:, 0]), np.median(r[:, 1]), np.nanmedian(r[:, 2])
    scrivi(f"   confronto con il mosaico L3 di STScI ({len(risultati)} zone da {z}²): spostamento "
           f"{dx:+.3f}, {dy:+.3f} pixel ({np.hypot(dx, dy) * scala:.3f}″), rapporto di flusso {rap:.3f} "
           f"(luce diffusa, blocchi 16×16)")
    return dx, dy, rap


# =============================================================================
# PROGRAMMA
# =============================================================================
def unisci(cartella, uscita=None, nome=None, filtri=None, rigetto=True, max_file=None, rid=2, scrivi=print):
    cartella = Path(cartella).expanduser()
    file = sorted(cartella.glob("*_cal.asdf"))
    if not file:
        raise SystemExit(f"Nessun file *_cal.asdf in {cartella}")
    nome = nome or (cartella.parent.name if cartella.name.upper() in ("L2",) else cartella.name)
    uscita = Path(uscita).expanduser() if uscita else cartella.parent / "uniti_L2"
    uscita.mkdir(parents=True, exist_ok=True)
    inizio = time.time()
    scrivi(f"Unisci L2 {VERSIONE}: {len(file)} file in {cartella}")
    esp = []
    for p in file:
        if filtri:
            m = re.search(r"_(f\d{3})_", p.name, re.I)
            if m and m.group(1).upper() not in filtri:
                continue
        try:
            esp.append(EspL2(p))
        except Exception as ex:
            scrivi(f"   salto {p.name}: {ex}")
    if max_file:
        per_f = {}
        for e in esp:
            per_f.setdefault(e.filtro, []).append(e)
        esp = [e for lista in per_f.values() for e in lista[:max_file]]
    if not esp:
        raise SystemExit("Nessun file da unire.")
    cart_l3 = cartella.parent / "L3"
    gl3 = griglia_da_l3(cart_l3) if cart_l3.is_dir() else None
    if gl3:
        g, info_l3 = gl3
        scrivi(f"Griglia dei mosaici L3 ({g.regione}) con pixel da {g.scala * 3600:.3f}″")
    else:
        ra, dec = esp[0].wcs.cielo(np.array([esp[0].nx / 2]), np.array([esp[0].ny / 2]))
        g = Griglia(float(ra[0]), float(dec[0]), 0.11 / 3600, 0, 0, 1, 1, "propria")
        info_l3 = None
        scrivi("Nessuna cartella L3 accanto: griglia TAN propria da 0,11″")
    impronte, buoni = [], []
    for e in esp:
        try:
            impronte.append(e.prepara(g))
            buoni.append(e)
        except Exception as ex:
            scrivi(f"   salto {e.percorso.name}: geometria non leggibile ({ex})")
    esp = buoni
    if not esp:
        raise SystemExit("Nessun file con una geometria leggibile.")
    sx, sy = estendi(g, impronte)
    if sx or sy:
        impronte = [e.prepara(g) for e in esp]
    peggiore = max(e.scarto for e in esp)
    scrivi(f"Tela {g.nx}×{g.ny} pixel ({g.nx * g.scala * 60:.1f}′ × {g.ny * g.scala * 60:.1f}′); "
           f"{len(esp)} file; geometria: scarto massimo del polinomio inverso {peggiore:.4f} pixel")
    if peggiore > 0.05:
        raise SystemExit("Il polinomio inverso non riproduce il gwcs abbastanza bene: mi fermo.")
    gb = g.ny * g.nx * 4 / 1e9
    filtri_presenti = sorted({e.filtro for e in esp})
    libero = shutil.disk_usage(uscita).free / 1e9
    serve = gb * (len(filtri_presenti) + 3) + 0.5
    scrivi(f"Ogni FITS sarà di {gb:.2f} GB; servono circa {serve:.1f} GB liberi (ce ne sono {libero:.0f}).")
    if libero < serve:
        raise SystemExit("Spazio su disco insufficiente.")
    temp = Path(tempfile.mkdtemp(prefix=".unione_l2_", dir=uscita))
    ridotte = {}
    try:
        for filtro in filtri_presenti:
            del_f = [e for e in esp if e.filtro == filtro]
            scrivi(f"{filtro}: {len(del_f)} file")
            livelli(del_f, g, scrivi)
            percorso = uscita / f"{nome}_{filtro}_L2.fits"
            ridotte[filtro] = unisci_filtro(del_f, g, percorso, temp, nome, rid, rigetto, scrivi)
            l3 = cartella.parent / "uniti" / f"{nome}_{filtro}.fits"
            if info_l3 and l3.exists():
                try:
                    confronta_l3(percorso, l3, 2, scrivi)
                except Exception as ex:
                    scrivi(f"   confronto con L3 non riuscito: {ex}")
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    if len(ridotte) >= 1:
        scrivi("Immagine di controllo in bianco e nero (i colori si fanno in AutoAstroPipe)…")
        bn = UM.immagine_bn(ridotte, scrivi)
        UM.salva_immagine(bn, uscita / f"{nome}_L2_bianco_nero.png")
        UM.salva_anteprima(bn, uscita / f"{nome}_L2_bianco_nero_anteprima.png")
        del bn
    scrivi(f"Fatto in {(time.time() - inizio) / 60:.1f} min. Risultati in {uscita}")
    return uscita


def rifai(cartella, uscita=None, nome=None, rid=2, immagini=True, confronto=True, scrivi=print):
    """Rilegge i FITS già fatti: rifà le immagini e/o il confronto con L3 (in pochi minuti)."""
    cartella = Path(cartella).expanduser()
    nome = nome or (cartella.parent.name if cartella.name.upper() in ("L2",) else cartella.name)
    uscita = Path(uscita).expanduser() if uscita else cartella.parent / "uniti_L2"
    fits = sorted(uscita.glob(f"{nome}_F*_L2.fits"))
    if not fits:
        raise SystemExit(f"Nessun FITS {nome}_F*_L2.fits in {uscita}")
    ridotte = {}
    for p in fits:
        filtro = p.name[len(nome) + 1:].split("_")[0]
        scrivi(f"{filtro}: {p.name}")
        if confronto:
            l3 = cartella.parent / "uniti" / f"{nome}_{filtro}.fits"
            if l3.exists():
                confronta_l3(p, l3, 2, scrivi)
        if immagini:
            h, d = UM.leggi_fits_semplice(p)
            pezzi = []
            passo = 1000 - 1000 % rid
            for r0 in range(0, d.shape[0], passo):
                r1 = min(d.shape[0], r0 + passo)
                r1 -= (r1 - r0) % rid
                if r1 > r0:
                    v = np.asarray(d[r0:r1], dtype=np.float32)
                    pezzi.append(UM.riduci(v, rid) if rid > 1 else v)
            ridotte[filtro] = np.concatenate(pezzi, axis=0)
    if immagini:
        scrivi("Immagine di controllo in bianco e nero (i colori si fanno in AutoAstroPipe)…")
        bn = UM.immagine_bn(ridotte, scrivi)
        UM.salva_immagine(bn, uscita / f"{nome}_L2_bianco_nero.png")
        UM.salva_anteprima(bn, uscita / f"{nome}_L2_bianco_nero_anteprima.png")
        del bn
    scrivi("Fatto.")


def main():
    UM.controlla_pacchetti()
    a = argparse.ArgumentParser(description="Mosaico dei file L2 di Roman (ricampionati con il gwcs).")
    a.add_argument("cartella", nargs="?")
    a.add_argument("--filtri", help="es. F062,F158 (predefinito: tutti)")
    a.add_argument("--uscita")
    a.add_argument("--nome")
    a.add_argument("--senza-rigetto", action="store_true", help="un solo passaggio, senza scartare i pixel anomali")
    a.add_argument("--max-file", type=int, help="al più N file per filtro (per una prova veloce)")
    a.add_argument("--riduzione", type=int, default=2, help="riduzione delle immagini PNG/JPG")
    a.add_argument("--solo-immagini", action="store_true", help="rifà solo l'immagine di controllo dai FITS già fatti")
    a.add_argument("--solo-confronto", action="store_true", help="rifà solo il confronto con L3 dai FITS già fatti")
    a.add_argument("--autotest", action="store_true")
    o = a.parse_args()
    if o.autotest:
        import prova_l2
        sys.exit(0 if prova_l2.autotest() else 1)
    if not o.cartella:
        a.error("indica la cartella dei file L2")
    if o.solo_immagini or o.solo_confronto:
        rifai(o.cartella, o.uscita, o.nome, max(1, o.riduzione), o.solo_immagini, o.solo_confronto,
              scrivi=lambda t: print(t, flush=True))
        return
    filtri = {f.strip().upper() for f in o.filtri.split(",")} if o.filtri else None
    unisci(o.cartella, o.uscita, o.nome, filtri, not o.senza_rigetto, o.max_file, max(1, o.riduzione),
           scrivi=lambda t: print(t, flush=True))


if __name__ == "__main__":
    main()
