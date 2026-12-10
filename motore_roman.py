# -*- coding: utf-8 -*-
"""
ROMANPIPE - MOTORE DI CALCOLO (senza finestra)
=============================================
Cercare, scaricare e analizzare i dati del Nancy Grace Roman Space Telescope.

Tre fonti di dati:
  1. SIMULAZIONI UFFICIALI (subito, senza account): le tabelle «manifest» delle
     simulazioni CCS di STScI (HLWAS, GBTDS, mosaici HLWAS) elencano decine di
     migliaia di file .asdf nel bucket pubblico stpubdata su Amazon S3;
  2. MAST (dati veri): la ricerca Roman di MAST con il token personale. Durante la
     messa in servizio (dicembre 2026) risponde «Only authorized users»: il
     programma lo dice chiaramente e riprova quando l'archivio si apre;
  3. FILE .asdf SUL PC (anche scaricati a mano dal Roman Research Nexus).

Analisi: anteprima, unità fisiche (MJy/sr), sorgenti con magnitudini AB e
coordinate, mosaico dei 18 rivelatori di un'esposizione, conversione in FITS
(per AutoAstroPipe). I risultati (grafici, CSV) sono in inglese.

Usa solo numpy, scipy, matplotlib e PyYAML (+ astropy solo per scrivere i FITS).
(C) 2026 Edoardo Battistel - RomanPipe 1.3
"""
import csv
import json
import math
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

import roman_asdf as RA

NOME_PROGRAMMA = "RomanPipe"
VERSIONE = "1.3"
AUTORE = "Edoardo Battistel"
FIRMA = f"© 2026 {AUTORE}"
UA = f"RomanPipe/{VERSIONE} (Python urllib)"

FILTRI = ["F062", "F087", "F106", "F129", "F146", "F158", "F184", "F213"]
RIVELATORI = [f"WFI{i:02d}" for i in range(1, 19)]
S3_BASE = "https://stpubdata.s3.amazonaws.com/"
MAST_BASE = "https://mast.stsci.edu/search/{m}/api/v0.1/{servizio}"
MAST_MISSIONI = ("roman_wfi", "roman")
MAST_MB = {"L2": 214.0, "L3": 27.5}       # file veri (9/12/2026): _cal 214 MB, _coadd 27,5 MB
MAST_TEMPO = 240                           # la ricerca Roman di MAST è lenta (30–100 s, dicembre 2026)
MAST_RAGGIO_MAX = 0.5                      # gradi: oltre 30′ MAST risponde 400
CATEGORIE_MAST = {"COM": "messa in servizio", "GI,CCS,NASA": "scienza", "CAL": "calibrazione"}
# gruppi di dati consigliati da STScI (RDox «Roman Commissioning Datasets», 8/12/2026)
GRUPPI_MAST = {
    "Tutti (cerca per zona del cielo)": None,
    "F · prime immagini (1059)": "1059",
    "F · NGC 1316, Fornax A (1060)": "1060",
    "F · prime immagini (1061)": "1061",
    "B · centro galattico (1054)": "1054",
    "C · Nebulosa di Orione (1083)": "1083",
    "H · NGC 1433, SN 2026ahvu (1089)": "1089",
    "L · ammasso M13 (1055)": "1055",
    "M · Grande Nube affollata (1018)": "1018",
    "Q · LMC, astrometria (1006)": "1006",
    "G · campo COSMOS (1049)": "1049",
    "A · Euclid Deep Field South (1062)": "1062",
    "E · campo di Kepler (1087)": "1087",
    "P · stelle standard (1009)": "1009",
}
NED_URL = "https://ned.ipac.caltech.edu/srs/ObjectLookup"
TEMPO_MAX = 60
JANSKY_AB = 3631.0
RAGGIO_APERTURA_ARCSEC = 0.33       # 3 pixel dei rivelatori (0,11″), 6 pixel dei mosaici L3 (0,055″)

MANIFESTI = {   # nome del file -> (descrizione, livello)
    "hlwas_manifest.ecsv": ("Simulazione HLWAS (campo di galassie)", "L2"),
    "gbtds_manifest.ecsv": ("Simulazione GBTDS (centro della Via Lattea)", "L2"),
    "hlwas_coadd_manifest.ecsv": ("Simulazione HLWAS: mosaici", "L3"),
}
DIMENSIONE_TIPICA_MB = {"L2": 205.0, "L3": 500.0}     # misurati: _cal 205 MB, _coadd 502 MB


# =============================================================================
# CARTELLE
# =============================================================================
def cartella_dati():
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "romanpipe"


def cartella_cataloghi():
    return cartella_dati() / "cataloghi"


def cartella_scarico_predefinita():
    for nome in ("Scrivania", "Desktop"):
        p = Path.home() / nome / "Astronomia"
        if p.exists():
            return p / "Roman"
    return Path.home() / "Roman"


def file_token():
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", Path.home())) / "romanpipe" / "mast_token"
    return Path.home() / ".config" / "romanpipe" / "mast_token"


def leggi_token():
    t = os.environ.get("MAST_API_TOKEN", "").strip()
    if t:
        return t
    try:
        return file_token().read_text(encoding="utf-8").strip() or None
    except Exception:
        return None


def salva_token(token):
    p = file_token()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(token.strip(), encoding="utf-8")
    try:
        p.chmod(0o600)
    except Exception:
        pass
    return p


# =============================================================================
# RETE
# =============================================================================
def _richiesta(url, dati=None, intestazioni=None, metodo=None, timeout=TEMPO_MAX):
    h = {"User-Agent": UA}
    h.update(intestazioni or {})
    corpo = None
    if dati is not None:
        corpo = json.dumps(dati).encode()
        h["Content-Type"] = "application/json"
        # NIENTE «Accept: application/json»: con quella intestazione la ricerca Roman di MAST
        # risponde sempre 204 vuoto (verificato il 9/12/2026)
    req = urllib.request.Request(url, data=corpo, headers=h,
                                 method=metodo or ("POST" if corpo is not None else "GET"))
    return urllib.request.urlopen(req, timeout=timeout)


def url_s3(uri):
    """s3://stpubdata/roman/... -> https://stpubdata.s3.amazonaws.com/roman/..."""
    uri = str(uri)
    if uri.startswith("s3://"):
        resto = uri[5:]
        secchio, _, chiave = resto.partition("/")
        if secchio == "stpubdata":
            return S3_BASE + chiave
        return f"https://{secchio}.s3.amazonaws.com/{chiave}"
    return uri


def dimensione_remota(url, timeout=30):
    """Byte di un file remoto (HEAD), None se non si sa."""
    try:
        with _richiesta(url, metodo="HEAD", timeout=timeout) as r:
            n = r.headers.get("Content-Length")
            return int(n) if n else None
    except Exception:
        return None


def scarica(url, destinazione, progresso=None, fermo=None, intestazioni=None, timeout=TEMPO_MAX):
    """Scarica url in destinazione riprendendo un .parziale (Range). progresso(fatti, totale).
    Restituisce il percorso; solleva InterruptedError se fermato."""
    dest = Path(destinazione)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    tmp = dest.with_name(dest.name + ".parziale")
    gia = tmp.stat().st_size if tmp.exists() else 0
    h = dict(intestazioni or {})
    if gia:
        h["Range"] = f"bytes={gia}-"
    try:
        r = _richiesta(url, intestazioni=h, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code == 416 and gia:            # già completo
            tmp.replace(dest)
            return dest
        raise
    with r:
        if gia and r.status != 206:          # il server non riprende: si ricomincia
            gia = 0
        tot = r.headers.get("Content-Length")
        tot = int(tot) + gia if tot else None
        fatti = gia
        with open(tmp, "ab" if gia else "wb") as f:
            ultimo = 0.0
            while True:
                if fermo is not None and fermo.is_set():
                    raise InterruptedError("scarico fermato")
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                fatti += len(b)
                if progresso and time.time() - ultimo > 0.3:
                    ultimo = time.time()
                    progresso(fatti, tot)
    if tot and fatti < tot:
        raise IOError(f"scarico incompleto ({fatti} di {tot} byte): riprova, riparte da dove si era fermato")
    tmp.replace(dest)
    if progresso:
        progresso(fatti, tot or fatti)
    return dest


# =============================================================================
# COORDINATE E NOMI
# =============================================================================
def _sessagesimale(t, ore):
    parti = [float(x) for x in re.split(r"[:hdms°'\"\s]+", t.strip().lstrip("+-")) if x]
    if not parti:
        raise ValueError(t)
    v = parti[0] + (parti[1] / 60 if len(parti) > 1 else 0) + (parti[2] / 3600 if len(parti) > 2 else 0)
    v = -v if t.strip().startswith("-") else v
    return v * 15 if ore else v


def leggi_coordinate(testo):
    """'52.6 -52.5', '52.6, -52.5', '03:30:24 -52:33:00', '03h30m24s -52d33m00s' -> (ra, dec) in gradi.
    None se il testo non sono coordinate."""
    t = str(testo).strip().replace(",", " ")
    m = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)", t)
    if m:
        ra, dec = float(m.group(1)), float(m.group(2))
        if 0 <= ra < 360 and -90 <= dec <= 90:
            return ra, dec
        return None
    m = re.fullmatch(r"(\d{1,2}[:h ]\s*\d{1,2}[:m ]\s*\d{1,2}(?:\.\d+)?s?)\s+([-+]?\d{1,2}[:d° ]\s*\d{1,2}[:m' ]\s*\d{1,2}(?:\.\d+)?[s\"]?)", t)
    if m:
        try:
            return _sessagesimale(m.group(1), True), _sessagesimale(m.group(2), False)
        except ValueError:
            return None
    return None


def risolvi_nome(nome, timeout=30):
    """Coordinate di un oggetto da NED (ObjectLookup). (ra, dec, nome_preferito) o solleva ValueError."""
    c = leggi_coordinate(nome)
    if c:
        return c[0], c[1], f"{c[0]:.4f} {c[1]:+.4f}"
    with _richiesta(NED_URL, dati={"name": {"v": str(nome).strip()}}, timeout=timeout) as r:
        j = json.loads(r.read().decode("utf-8"))
    pref = j.get("Preferred") or {}
    pos = pref.get("Position") or {}
    ra, dec = pos.get("RA"), pos.get("Dec")
    if ra is None or dec is None:
        raise ValueError(f"NED non conosce «{nome}» (risposta {j.get('ResultCode')})")
    return float(ra), float(dec), str((pref.get("Name") or nome)).strip()


def distanza_gradi(ra1, dec1, ra2, dec2):
    """Distanza angolare in gradi (anche con array)."""
    a1, d1, a2, d2 = map(np.radians, (ra1, dec1, ra2, dec2))
    s = np.sin((d2 - d1) / 2) ** 2 + np.cos(d1) * np.cos(d2) * np.sin((a2 - a1) / 2) ** 2
    return np.degrees(2 * np.arcsin(np.sqrt(np.clip(s, 0, 1))))


# =============================================================================
# CATALOGO DELLE SIMULAZIONI (manifesti ECSV)
# =============================================================================
def leggi_ecsv(percorso):
    """Legge un ECSV semplice (valori senza spazi) senza astropy: {colonna: lista di testi}."""
    nomi = None
    colonne = None
    with open(percorso, "r", encoding="utf-8") as f:
        for riga in f:
            if riga.startswith("#") or not riga.strip():
                continue
            parti = riga.split()
            if nomi is None:
                nomi = parti
                colonne = [[] for _ in nomi]
                continue
            if len(parti) != len(nomi):
                continue
            for c, v in zip(colonne, parti):
                c.append(v)
    if nomi is None:
        raise ValueError(f"{Path(percorso).name}: tabella vuota o non ECSV")
    return dict(zip(nomi, colonne))


def _programma(uri):
    m = re.search(r"/(r\d{5})/", uri)
    return m.group(1) if m else ""


def _gruppo_esposizione(uri):
    """Chiave che unisce i 18 rivelatori di una stessa esposizione: r0034201010001005007_0003."""
    m = re.search(r"/(r\d{13,}_\d{4})_wfi\d\d_", uri)
    return m.group(1) if m else Path(uri).name


class Catalogo:
    """Tutte le righe dei manifesti in array numpy, con una cache .npz per aprire in fretta."""

    CAMPI = ("fonte", "livello", "filtro", "rivelatore", "ra", "dec", "data", "esposizione", "uri", "gruppo")

    def __init__(self):
        self.dati = {k: np.array([], dtype=object) for k in self.CAMPI}
        self.fonti = {}

    def __len__(self):
        return len(self.dati["uri"])

    @staticmethod
    def da_manifesto(percorso, fonte, livello):
        c = leggi_ecsv(percorso)
        n = len(next(iter(c.values())))
        if "l2_s3_uri" in c:
            uri = c["l2_s3_uri"]
            ra, dec = c["detector_ra"], c["detector_dec"]
            filtro, riv = c["optical_element"], c["detector"]
            data, esp = c["start_time"], c["exptime"]
            gruppo = [_gruppo_esposizione(u) for u in uri]
        elif "l3_s3_uri" in c:
            uri = c["l3_s3_uri"]
            ra, dec = c["skycell_ra"], c["skycell_dec"]
            filtro, riv = c["optical_element"], [""] * n
            data, esp = [""] * n, c["exptime"]
            gruppo = c.get("skycell_name", [""] * n)
        else:
            raise ValueError(f"{Path(percorso).name}: mancano le colonne l2_s3_uri / l3_s3_uri")
        return {"fonte": np.array([fonte] * n, dtype=object), "livello": np.array([livello] * n, dtype=object),
                "filtro": np.array([s.upper() for s in filtro], dtype=object),
                "rivelatore": np.array([s.upper() for s in riv], dtype=object),
                "ra": np.array(ra, dtype=float), "dec": np.array(dec, dtype=float),
                "data": np.array(data, dtype=object), "esposizione": np.array(esp, dtype=float),
                "uri": np.array(uri, dtype=object), "gruppo": np.array(gruppo, dtype=object)}

    def aggiungi(self, parti):
        for k in self.CAMPI:
            self.dati[k] = np.concatenate([self.dati[k], parti[k]]) if len(self.dati[k]) else parti[k]

    @classmethod
    def carica(cls, cartella=None, log=None):
        """Carica i manifesti della cartella (o la cache, se più nuova)."""
        cart = Path(cartella or cartella_cataloghi())
        cat = cls()
        for nome, (descr, liv) in MANIFESTI.items():
            p = cart / nome
            if not p.exists():
                continue
            cache = cart / (p.stem + ".npz")
            parti = None
            if cache.exists() and cache.stat().st_mtime >= p.stat().st_mtime:
                try:
                    z = np.load(cache, allow_pickle=True)
                    parti = {k: z[k] for k in cls.CAMPI}
                except Exception:
                    parti = None
            if parti is None:
                t0 = time.time()
                parti = cls.da_manifesto(p, descr, liv)
                try:
                    np.savez(cache, **parti)
                except Exception:
                    pass
                if log:
                    log(f"  letto {nome}: {len(parti['uri'])} file in {time.time() - t0:.1f} s")
            cat.aggiungi(parti)
            cat.fonti[descr] = len(parti["uri"])
        return cat

    def cerca(self, ra=None, dec=None, raggio=None, filtri=None, livello=None, rivelatore=None, limite=500,
              una_esposizione=False):
        """Indici delle righe che rispettano i criteri, dalla più vicina al centro."""
        d = self.dati
        n = len(self)
        if n == 0:
            return [], None
        ok = np.ones(n, dtype=bool)
        if livello:
            ok &= d["livello"] == livello
        if filtri:
            ok &= np.isin(d["filtro"], list(filtri))
        if rivelatore:
            ok &= d["rivelatore"] == rivelatore
        dist = None
        if ra is not None and dec is not None:
            dist = np.full(n, np.inf)
            dist[ok] = distanza_gradi(ra, dec, d["ra"][ok], d["dec"][ok])
            if raggio:
                ok &= dist <= raggio
        idx = np.nonzero(ok)[0]
        if dist is not None:
            idx = idx[np.argsort(dist[idx], kind="stable")]
        if una_esposizione and len(idx):
            g0 = d["gruppo"][idx[0]]
            idx = np.nonzero(d["gruppo"] == g0)[0]
        return [int(i) for i in idx[:limite]], dist

    def riga(self, i, dist=None):
        d = self.dati
        uri = str(d["uri"][i])
        return {"fonte": str(d["fonte"][i]), "livello": str(d["livello"][i]), "filtro": str(d["filtro"][i]),
                "rivelatore": str(d["rivelatore"][i]), "ra": float(d["ra"][i]), "dec": float(d["dec"][i]),
                "data": str(d["data"][i])[:19], "esposizione": float(d["esposizione"][i]), "uri": uri,
                "url": url_s3(uri), "nome": Path(uri).name, "gruppo": str(d["gruppo"][i]),
                "distanza": float(dist[i]) if dist is not None and np.isfinite(dist[i]) else None,
                "mb": DIMENSIONE_TIPICA_MB.get(str(d["livello"][i]))}

    def esposizione_completa(self, gruppo):
        """Le righe (tutti i rivelatori) di una stessa esposizione."""
        return [int(i) for i in np.nonzero(self.dati["gruppo"] == gruppo)[0]]

    def campi(self):
        """Centri e raggi dei campi simulati, per suggerire dove cercare."""
        uscita = []
        d = self.dati
        for f in sorted(set(d["fonte"])):
            m = d["fonte"] == f
            ra, dec = d["ra"][m], d["dec"][m]
            x = np.mean(np.cos(np.radians(dec)) * np.cos(np.radians(ra)))
            y = np.mean(np.cos(np.radians(dec)) * np.sin(np.radians(ra)))
            z = np.mean(np.sin(np.radians(dec)))
            ra0 = math.degrees(math.atan2(y, x)) % 360
            dec0 = math.degrees(math.atan2(z, math.hypot(x, y)))
            r = float(np.percentile(distanza_gradi(ra0, dec0, ra, dec), 99))
            uscita.append((f, ra0, dec0, r, int(m.sum())))
        return uscita


def importa_manifesti(cartelle=None, destinazione=None, log=None):
    """Copia i manifesti trovati (es. in ~/Scaricati) nella cartella dei cataloghi."""
    dest = Path(destinazione or cartella_cataloghi())
    dest.mkdir(parents=True, exist_ok=True)
    cartelle = cartelle or [Path.home() / "Scaricati", Path.home() / "Downloads", Path.home() / "Scrivania"]
    copiati = []
    for nome in MANIFESTI:
        for c in cartelle:
            p = Path(c) / nome
            if p.exists() and p.stat().st_size > 1000:
                q = dest / nome
                if not q.exists() or q.stat().st_size != p.stat().st_size or q.stat().st_mtime < p.stat().st_mtime:
                    shutil.copy2(p, q)
                    copiati.append(nome)
                    if log:
                        log(f"  copiato {nome} da {c}")
                break
    return copiati


def manifesti_mancanti(cartella=None):
    cart = Path(cartella or cartella_cataloghi())
    return [n for n in MANIFESTI if not (cart / n).exists()]


def url_miniatura(riga, mast=None):
    """Le simulazioni hanno accanto ai prodotti un *_thumb.png (miniatura); per MAST la chiede a
    retrieve_product (<fileSetName>_thumb.png, ~10–80 kB)."""
    if riga.get("mast"):
        return (mast or Mast()).url_prodotto(riga["uri"] + "_thumb.png")
    u = riga["url"]
    for s in ("_cal.asdf", "_coadd.asdf"):
        if u.endswith(s):
            return u[: -len(s)] + "_thumb.png"
    return None


# =============================================================================
# MAST (dati veri)
# =============================================================================
class MastNonAperto(Exception):
    """MAST non lascia cercare o scaricare questi dati (401/403)."""


class MastLento(Exception):
    """MAST sovraccarico: risposta vuota (204), errore 5xx o tempo scaduto. Riprovare più tardi."""


class Mast:
    """Ricerca e scarico dei dati Roman da MAST (formato del sito, verificato il 9/12/2026):
    POST .../search/roman_wfi/api/v0.1/search, niente token, niente intestazione Accept;
    condizioni program_category ("COM" = messa in servizio), program, productLevel, optical_element,
    detector; cono al massimo 30′; scarico con retrieve_product (rimanda a S3)."""

    COLONNE = ["fileSetName", "productLevel", "optical_element", "detector", "ra", "dec", "visit_start_time",
               "exposure_start_time", "exposure_time", "program", "program_title", "program_category",
               "exposure_type", "dataset_category", "access", "s_region"]

    def __init__(self, token=None, base=MAST_BASE, missioni=MAST_MISSIONI, tempo=MAST_TEMPO, usa_token=False):
        # i dati Roman pubblici non vogliono il token; resta solo per il futuro (dati riservati)
        self.token = (token if token is not None else leggi_token()) if usa_token else None
        self.base = base
        self.missioni = missioni
        self.missione = missioni[0]
        self.tempo = tempo
        self.ultimo_totale = None

    def _int(self):
        return {"Authorization": f"token {self.token}"} if self.token else {}

    def _post(self, servizio, corpo, missione=None):
        url = self.base.format(m=missione or self.missione, servizio=servizio)
        try:
            with _richiesta(url, dati=corpo, intestazioni=self._int(), timeout=self.tempo) as r:
                testo = r.read()
                if r.status == 204 or not testo.strip():
                    raise MastLento("MAST ha risposto senza contenuto (204): in questi giorni la ricerca Roman "
                                    "è molto carica. Riprova tra qualche minuto.")
                return json.loads(testo.decode("utf-8"))
        except urllib.error.HTTPError as e:
            testo = ""
            try:
                testo = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            dettaglio = ""
            try:
                dettaglio = json.loads(testo).get("detail", "")
            except Exception:
                dettaglio = testo[:200]
            if e.code in (401, 403):
                raise MastNonAperto(f"MAST non lascia vedere questi dati (HTTP {e.code}"
                                    + (f": «{dettaglio}»" if dettaglio else "") + ").")
            if e.code >= 500:
                raise MastLento(f"MAST è sovraccarico (HTTP {e.code}). Riprova tra qualche minuto.")
            raise IOError(f"MAST HTTP {e.code}: {dettaglio or testo[:300]}")
        except (TimeoutError, OSError) as e:
            if isinstance(e, (MastLento, MastNonAperto)):
                raise
            if "timed out" in str(e).lower() or isinstance(e, TimeoutError):
                raise MastLento(f"MAST non ha risposto entro {self.tempo // 60} minuti (è sotto forte carico). "
                                "Riprova più tardi o restringi la ricerca (programma, filtro, livello).")
            raise

    def corpo_ricerca(self, ra=None, dec=None, raggio=0.2, filtri=None, livello="L2", rivelatore=None,
                      limite=500, programma=None, categoria="COM", solo_conteggio=False):
        condizioni = []
        if categoria:
            condizioni.append({"program_category": categoria})
        if programma:
            condizioni.append({"program": str(programma).strip()})
        if livello:
            condizioni.append({"productLevel": livello.strip("L")})
        if filtri and len(filtri) == 1:
            condizioni.append({"optical_element": list(filtri)[0]})
        if rivelatore:
            condizioni.append({"detector": rivelatore})
        corpo = {"conditions": condizioni, "limit": int(limite), "offset": 0, "skip_count": False,
                 "count_only": bool(solo_conteggio), "select_cols": list(self.COLONNE)}
        if ra is not None and dec is not None:
            r = min(float(raggio), MAST_RAGGIO_MAX) * 3600
            corpo.update({"target": [f"{ra} {dec}"], "radius": r, "radius_units": "arcseconds"})
        return corpo

    def cerca(self, ra=None, dec=None, raggio=0.2, filtri=None, livello="L2", rivelatore=None, limite=500,
              programma=None, categoria="COM"):
        corpo = self.corpo_ricerca(ra, dec, raggio, filtri, livello, rivelatore, limite, programma, categoria)
        ultimo = None
        for m in self.missioni:
            try:
                j = self._post("search", corpo, m)
                self.missione = m
                break
            except MastNonAperto as e:
                ultimo = e
        else:
            raise ultimo
        self.ultimo_totale = j.get("totalResults") if isinstance(j, dict) else None
        righe = j.get("results") if isinstance(j, dict) else j
        uscita = []
        for r in righe or []:
            filtro = str(r.get("optical_element") or "").upper()
            if filtri and filtro not in filtri:
                continue
            livelli = str(r.get("productLevel") or "")
            liv = "L3" if (str(r.get("dataset_category") or "") == "skycell" or
                           ("3" in livelli and "2" not in livelli)) else "L2"
            ra_r, dec_r = r.get("ra"), r.get("dec")
            nome = str(r.get("fileSetName"))
            uscita.append({"fonte": "MAST (dati veri)", "livello": liv, "livelli": livelli, "filtro": filtro,
                           "rivelatore": str(r.get("detector") or "").upper(),
                           "ra": float(ra_r) if ra_r is not None else float("nan"),
                           "dec": float(dec_r) if dec_r is not None else float("nan"),
                           "data": str(r.get("visit_start_time") or r.get("exposure_start_time") or "")[:19],
                           "esposizione": float(r.get("exposure_time") or 0), "uri": nome, "url": None,
                           "nome": nome, "gruppo": re.sub(r"_wfi\d\d_", "_", nome),
                           "programma": str(r.get("program") or ""), "titolo": str(r.get("program_title") or ""),
                           "distanza": (float(distanza_gradi(ra, dec, ra_r, dec_r))
                                        if ra is not None and ra_r is not None else None),
                           "mb": MAST_MB.get(liv), "mast": True})
        return uscita

    def prodotti(self, dataset_ids):
        j = self._post("post_list_products", {"dataset_ids": list(dataset_ids)})
        prod = j.get("products", j) if isinstance(j, dict) else j
        piatti = []
        for p in prod or []:
            piatti.extend(p if isinstance(p, list) else [p])
        return [p for p in piatti if isinstance(p, dict)]

    def url_prodotto(self, nome_file):
        """retrieve_product rimanda a S3 (urllib segue il rimando; niente token)."""
        return (self.base.format(m=self.missione, servizio="retrieve_product") + "?product_name="
                + urllib.parse.quote(nome_file))

    def url_file(self, nome_file):
        return self.url_prodotto(nome_file), {}

    def scegli_file(self, riga, con_dimensione=False):
        """Il file da scaricare per una riga di MAST: _cal.asdf (L2) o _coadd.asdf (L3).
        Con con_dimensione=True restituisce (nome, MB)."""
        prod = self.prodotti([riga["uri"]])
        voci = [(str(p.get("filename") or p.get("product_name") or p.get("uri") or "").split("/")[-1], p)
                for p in prod]
        for suff in ("_cal.asdf", "_coadd.asdf"):
            for n, p in voci:
                if n.endswith(suff) and n.startswith(riga["uri"]):
                    return (n, (float(p.get("size") or 0) / 1e6) or None) if con_dimensione else n
        raise IOError(f"nessun file _cal.asdf o _coadd.asdf fra i prodotti di {riga['uri']}")


# =============================================================================
# ANALISI DI UN FILE
# =============================================================================
def pixel_a_radec(h, x, y):
    """Pixel (0-based) -> (ra, dec) con un WCS TAN (dizionario o Header FITS; senza SIP)."""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    dx, dy = x - (float(h["CRPIX1"]) - 1), y - (float(h["CRPIX2"]) - 1)
    if "CD1_1" in h:
        cd = [[float(h["CD1_1"]), float(h.get("CD1_2", 0) if hasattr(h, "get") else h["CD1_2"])],
              [float(h.get("CD2_1", 0) if hasattr(h, "get") else h["CD2_1"]), float(h["CD2_2"])]]
    else:
        pc = [[float(h.get("PC1_1", 1)), float(h.get("PC1_2", 0))], [float(h.get("PC2_1", 0)), float(h.get("PC2_2", 1))]]
        cd = [[pc[0][0] * float(h["CDELT1"]), pc[0][1] * float(h["CDELT1"])],
              [pc[1][0] * float(h["CDELT2"]), pc[1][1] * float(h["CDELT2"])]]
    xi = cd[0][0] * dx + cd[0][1] * dy
    eta = cd[1][0] * dx + cd[1][1] * dy
    return RA._deproietta_tan(xi, eta, float(h["CRVAL1"]), float(h["CRVAL2"]))


def scala_pixel_arcsec(h):
    try:
        det = float(h["CD1_1"]) * float(h["CD2_2"]) - float(h["CD1_2"]) * float(h["CD2_1"])
        return math.sqrt(abs(det)) * 3600
    except Exception:
        return float("nan")


class Analisi:
    """Un file Roman aperto: immagine in unità fisiche, coordinate, sorgenti."""

    def __init__(self, percorso, log=None):
        self.percorso = Path(percorso)
        f = RA.FileRoman(self.percorso)
        try:
            self.info = f.info()
            problema = RA.problema_immagine(self.info)
            if problema:
                raise ValueError(f"{self.percorso.name}: {problema}")
            self.img = f.immagine()
            self.wcs, self.wcs_descr = f.wcs_fits(self.img.shape, log)
            foto = RA._valore(f.meta, "photometry") or {}
            self.conversione = RA._numero(RA._prendi(foto, "conversion_megajanskys"))
            self.area_pixel = RA._numero(RA._prendi(foto, "pixel_area"))
            self.programma = RA._testo(RA._valore(f.meta, "observation", "program")
                                       or RA._valore(f.meta, "program", "investigator_name") or "")
            # 1.1: i mosaici L3 (MosaicModel) hanno il passo «flux» completato: dati già in MJy/sr;
            # il fattore di conversione sta solo nella tabella dei singoli rivelatori
            self.flux_fatto = RA._testo(RA._valore(f.meta, "cal_step", "flux")).upper() == "COMPLETE"
            scala_wcsinfo = RA._numero(RA._valore(f.meta, "wcsinfo", "pixel_scale"))
            if not self.info.get("inizio"):
                t = RA._valore(f.meta, "coadd_info", "time_first")
                if RA._e_mappa(t):
                    t = RA._prendi(t, "value")
                self.info["inizio"] = RA._testo(t) if t is not None else ""
        finally:
            f.chiudi()
        u = (self.info.get("unita") or "").replace(" ", "")
        if scala_wcsinfo and not self.conversione:
            self.area_pixel = math.radians(float(scala_wcsinfo)) ** 2
        if self.flux_fatto or "MJY" in u.upper():
            self.unita_originale = "MJy/sr"
            self.fattore_mjysr = 1.0
        elif self.conversione and u.upper() in ("DN/S", "DN/SEC", ""):
            self.unita_originale = "DN/s"
            self.fattore_mjysr = float(self.conversione)
        else:
            self.unita_originale = u or "?"
            self.fattore_mjysr = None
        if not self.area_pixel and self.wcs is not None:
            s = scala_pixel_arcsec(self.wcs)
            if np.isfinite(s):
                self.area_pixel = (s / 206264.806) ** 2
        self.sorgenti = None

    # ---------------------------------------------------------- statistiche
    def statistiche(self):
        d = self.img
        ok = np.isfinite(d)
        v = d[ok][:: max(1, ok.sum() // 2_000_000)]
        med = float(np.median(v))
        mad = float(np.median(np.abs(v - med))) * 1.4826
        return {"pixel": int(d.size), "validi": float(ok.mean()), "mediana": med, "rumore": mad,
                "min": float(np.min(v)), "max": float(np.max(v)), "p99_9": float(np.percentile(v, 99.9))}

    def ridotta(self, lato=1024):
        """Immagine ridotta (media a blocchi) per anteprime veloci."""
        return riduci(self.img, lato)

    # ---------------------------------------------------------- sorgenti
    def scala_pixel(self):
        """Secondi d'arco per pixel (0,11″ rivelatori, 0,055″ mosaici L3); None se non si sa."""
        if self.area_pixel:
            return math.degrees(math.sqrt(self.area_pixel)) * 3600
        s = scala_pixel_arcsec(self.wcs) if self.wcs is not None else float("nan")
        return s if np.isfinite(s) else None

    def trova_sorgenti(self, soglia=5.0, raggio_arcsec=RAGGIO_APERTURA_ARCSEC, massimo=150000, fermo=None, avvisa=None):
        """Sorgenti = massimi locali dell'immagine lisciata sopra soglia × rumore (va bene anche nei
        campi affollati del bulge, dove le stelle si toccano); fotometria in un'apertura circolare.
        1.2: apertura e lisciatura in secondi d'arco (uguali su rivelatori e mosaici) e rumore MISURATO
        sull'immagine lisciata: nei mosaici ricampionati il rumore dei pixel vicini è correlato e la
        formula per pixel indipendenti lo sottostimava (decine di migliaia di finte sorgenti)."""
        from scipy import ndimage as ndi
        d = self.img
        scala = self.scala_pixel() or 0.11
        raggio = max(1.5, raggio_arcsec / scala)          # 3 px sui rivelatori, 6 px sui mosaici
        sigma_l = max(1.0, raggio / 3.0)
        if avvisa:
            avvisa("stima del fondo del cielo")
        fondo, rumore = fondo_e_rumore(d)
        lav = np.where(np.isfinite(d), d - fondo, 0.0).astype(np.float32)
        liscia = ndi.gaussian_filter(lav, sigma_l)
        teorico = rumore / (2 * math.sqrt(math.pi) * sigma_l)            # se i pixel fossero indipendenti
        rumore_liscio = rumore_misurato(liscia, np.isfinite(d))
        self.correlazione = max(1.0, rumore_liscio / teorico) if teorico > 0 else 1.0
        if fermo is not None and fermo.is_set():
            raise InterruptedError("analisi fermata")
        if avvisa:
            avvisa("ricerca delle sorgenti")
        lato = max(5, 2 * int(round(raggio * 0.8)) + 1)
        massimi = (liscia == ndi.maximum_filter(liscia, size=lato, mode="nearest")) & (liscia > soglia * rumore_liscio)
        b = int(math.ceil(raggio))
        massimi[:b, :] = massimi[-b:, :] = False
        massimi[:, :b] = massimi[:, -b:] = False
        yy, xx = np.nonzero(massimi)
        picchi = liscia[yy, xx]
        ordine = np.argsort(-picchi)[:massimo]
        yy, xx, picchi = yy[ordine], xx[ordine], picchi[ordine]
        # baricentro 3×3 per la posizione fine
        sx = np.zeros(len(xx)); sy = np.zeros(len(xx)); sw = np.zeros(len(xx))
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                w = np.clip(liscia[yy + dy, xx + dx], 0, None)
                sx += w * dx; sy += w * dy; sw += w
        sw[sw == 0] = 1
        xc, yc = xx + sx / sw, yy + sy / sw
        if fermo is not None and fermo.is_set():
            raise InterruptedError("analisi fermata")
        if avvisa:
            avvisa(f"fotometria di {len(xc)} sorgenti")
        flussi, errori = fotometria_apertura(lav, xc, yc, raggio, rumore, self.info.get("esposizione") or 0,
                                             self.correlazione)
        cattivi = ~np.isfinite(d)
        vicini_nan = ndi.maximum_filter(cattivi.astype(np.uint8), size=int(2 * raggio + 1))[yy, xx] > 0
        ra = dec = None
        if self.wcs is not None:
            ra, dec = pixel_a_radec(self.wcs, xc, yc)
        uscita = []
        for k in range(len(xc)):
            fl, er = float(flussi[k]), float(errori[k])
            rec = {"id": k + 1, "x": float(xc[k]), "y": float(yc[k]), "flux": fl, "flux_err": er,
                   "snr": fl / er if er > 0 else float("nan"), "peak": float(picchi[k]),
                   "flag_bad_pixels": int(vicini_nan[k])}
            if ra is not None:
                rec["ra"], rec["dec"] = float(ra[k]), float(dec[k])
            rec["mag_ab"], rec["mag_err"] = self.magnitudine(fl, er)
            uscita.append(rec)
        self.sorgenti = uscita
        self.fondo, self.rumore = fondo, rumore
        self.raggio_px, self.raggio_arcsec, self.soglia = raggio, raggio * scala, soglia
        return uscita

    def magnitudine(self, flusso, errore=None):
        """Flusso (unità dell'immagine × pixel) -> magnitudine AB. None se mancano le calibrazioni."""
        if not self.fattore_mjysr or not self.area_pixel or flusso is None or not flusso > 0:
            return None, None
        jy = flusso * self.fattore_mjysr * self.area_pixel * 1e6
        m = -2.5 * math.log10(jy / JANSKY_AB)
        e = 1.0857 * errore / flusso if errore and flusso > 0 else None
        return m, e

    def salva_sorgenti(self, percorso):
        campi = ["id", "ra", "dec", "x", "y", "mag_ab", "mag_err", "flux", "flux_err", "snr", "peak",
                 "flag_bad_pixels"]
        with open(percorso, "w", newline="", encoding="utf-8") as f:
            f.write(f"# RomanPipe {VERSIONE} - source list of {self.percorso.name}\n")
            f.write(f"# filter {self.info['filtro']}, detector {self.info['rivelatore'] or '-'}, "
                    f"level {self.info['livello']}, units of flux: {self.unita_originale} x pixel\n")
            f.write(f"# AB magnitudes from meta.photometry (conversion_megajanskys={self.fattore_mjysr}, "
                    f"pixel_area={self.area_pixel} sr); coordinates: {RA._ascii(self.wcs_descr)}\n")
            if getattr(self, "raggio_px", None):
                f.write(f"# aperture radius {self.raggio_arcsec:.2f} arcsec = {self.raggio_px:.2f} px; threshold "
                        f"{self.soglia:g} x measured noise of the smoothed image (correlation factor "
                        f"{self.correlazione:.2f})\n")
            f.write(f"# {FIRMA}\n")
            w = csv.DictWriter(f, fieldnames=campi, extrasaction="ignore")
            w.writeheader()
            for s in self.sorgenti or []:
                w.writerow({k: (f"{v:.7f}" if k in ("ra", "dec") and v is not None else
                                f"{v:.4f}" if isinstance(v, float) and v is not None else v)
                            for k, v in s.items()})
        return Path(percorso)

    def titolo(self):
        i = self.info
        riv = f" {i['rivelatore']}" if i["rivelatore"] else ""
        return f"Roman WFI {i['filtro']}{riv} ({i['livello']}) - {self.percorso.name}"


def riduci(img, lato=1024):
    ny, nx = img.shape
    f = max(1, int(math.ceil(max(ny, nx) / lato)))
    if f == 1:
        return img.copy(), 1
    ny2, nx2 = ny // f * f, nx // f * f
    with np.errstate(invalid="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            r = np.nanmean(img[:ny2, :nx2].reshape(ny2 // f, f, nx2 // f, f), axis=(1, 3))
    return r.astype(np.float32), f


def fondo_e_rumore(img, maglia=64):
    """Fondo del cielo lisciato (mediana a maglie, poi interpolata) e rumore (MAD)."""
    from scipy import ndimage as ndi
    import warnings
    ny, nx = img.shape
    gy, gx = max(1, ny // maglia), max(1, nx // maglia)
    cy, cx = ny // gy, nx // gx
    pezzi = img[:gy * cy, :gx * cx].reshape(gy, cy, gx, cx).transpose(0, 2, 1, 3).reshape(gy, gx, -1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        med = np.nanmedian(pezzi, axis=2)
        # seconda passata: togli le sorgenti brillanti dalla maglia
        mad = np.nanmedian(np.abs(pezzi - med[..., None]), axis=2) * 1.4826
        pezzi = np.where(pezzi > med[..., None] + 3 * mad[..., None], np.nan, pezzi)
        med = np.nanmedian(pezzi, axis=2)
    med = np.where(np.isfinite(med), med, np.nanmedian(med) if np.isfinite(med).any() else 0.0)
    med = ndi.median_filter(med, size=3, mode="nearest")
    fondo = ndi.zoom(med, (ny / gy, nx / gx), order=1, mode="nearest")[:ny, :nx]
    if fondo.shape != img.shape:
        fondo = np.pad(fondo, ((0, ny - fondo.shape[0]), (0, nx - fondo.shape[1])), mode="edge")
    res = (img - fondo)[np.isfinite(img)]
    res = res[:: max(1, res.size // 2_000_000)]
    rumore = float(np.median(np.abs(res - np.median(res))) * 1.4826)
    return fondo.astype(np.float32), rumore


def rumore_misurato(img, validi=None, campioni=2_000_000):
    """Rumore (σ) di un'immagine dal MAD dei pixel, tolte le sorgenti brillanti (due passate)."""
    v = img[validi] if validi is not None else img.ravel()
    v = v[np.isfinite(v)]
    v = v[:: max(1, v.size // campioni)]
    if v.size == 0:
        return float("nan")
    med = np.median(v)
    s = np.median(np.abs(v - med)) * 1.4826
    v = v[np.abs(v - med) < 5 * s] if s > 0 else v
    med = np.median(v)
    return float(np.median(np.abs(v - med)) * 1.4826)


def fotometria_apertura(img_senza_fondo, x, y, raggio, rumore, esposizione=0.0, correlazione=1.0):
    """Somma dei pixel entro raggio da (x, y) (pixel interi, NaN già a 0) ed errore: rumore del cielo
    più rumore di Poisson della sorgente (immagini in DN/s: conteggi ≈ flusso × tempo di posa)."""
    r = int(math.ceil(raggio))
    oy, ox = np.mgrid[-r:r + 1, -r:r + 1]
    dentro = (ox ** 2 + oy ** 2) <= raggio ** 2
    ny, nx = img_senza_fondo.shape
    flussi = np.zeros(len(x))
    for k, (xc, yc) in enumerate(zip(x, y)):
        xi, yi = int(round(xc)), int(round(yc))
        y0, y1, x0, x1 = yi - r, yi + r + 1, xi - r, xi + r + 1
        if y0 < 0 or x0 < 0 or y1 > ny or x1 > nx:
            yy0, xx0 = max(0, y0), max(0, x0)
            pezzo = np.zeros((2 * r + 1, 2 * r + 1), dtype=np.float32)
            pezzo[yy0 - y0:min(ny, y1) - y0, xx0 - x0:min(nx, x1) - x0] = img_senza_fondo[yy0:min(ny, y1), xx0:min(nx, x1)]
        else:
            pezzo = img_senza_fondo[y0:y1, x0:x1]
        flussi[k] = float(pezzo[dentro].sum())
    npix = dentro.sum()
    poisson = np.clip(flussi, 0, None) / esposizione if esposizione and esposizione > 0 else 0.0
    # con rumore correlato (mosaici ricampionati) l'errore del cielo in un'apertura è più grande:
    # si usa il rapporto fra rumore misurato e teorico dell'immagine lisciata
    errori = np.sqrt(npix * (rumore * correlazione) ** 2 + poisson)
    return flussi, errori


# =============================================================================
# GRAFICI (matplotlib, in inglese)
# =============================================================================
def limiti_stretch(r, basso=0.5, alto=99.7):
    v = r[np.isfinite(r)]
    if v.size == 0:
        return 0.0, 1.0
    a, b = np.percentile(v, [basso, alto])
    return float(a), float(max(b, a + 1e-6))


def immagine_asinh(r, a=None, b=None, morbidezza=0.02):
    if a is None:
        a, b = limiti_stretch(r)
    t = np.clip((r - a) / (b - a), 0, 1)
    return np.arcsinh(t / morbidezza) / np.arcsinh(1 / morbidezza)


def disegna_anteprima(fig, an, sorgenti=True):
    """Anteprima (asinh) con le sorgenti trovate cerchiate."""
    r, f = an.ridotta(1400)
    ax = fig.add_subplot(111)
    ax.imshow(immagine_asinh(r), origin="lower", cmap="gray", interpolation="nearest",
              extent=(-0.5, r.shape[1] * f - 0.5, -0.5, r.shape[0] * f - 0.5))
    if sorgenti and an.sorgenti:
        s = an.sorgenti[:2000]
        ax.scatter([q["x"] for q in s], [q["y"] for q in s], s=14, facecolors="none", edgecolors="#f59e0b",
                   linewidths=0.6)
    ax.set_xlabel("x (pixel)")
    ax.set_ylabel("y (pixel)")
    i = an.info
    st = an.statistiche()
    testo = f"{i['filtro']} {i['rivelatore']} {i['livello']}  ·  {i['esposizione']:.0f} s  ·  {i['inizio'][:19]}"
    if an.sorgenti is not None:
        testo += f"  ·  {len(an.sorgenti)} sources"
    ax.set_title(f"Nancy Grace Roman Space Telescope - WFI\n{testo}", fontsize="medium")
    ax.text(0.01, 0.01, f"valid pixels {st['validi'] * 100:.1f} %  ·  sky {st['mediana']:.3g} {an.unita_originale}",
            transform=ax.transAxes, color="w", fontsize="x-small", va="bottom")


def disegna_magnitudini(fig, an):
    s = [q for q in (an.sorgenti or []) if q.get("mag_ab") is not None]
    ax1 = fig.add_subplot(121)
    ax2 = fig.add_subplot(122)
    if not s:
        ax1.text(0.5, 0.5, "No calibrated sources", ha="center", va="center", transform=ax1.transAxes)
        return
    m = np.array([q["mag_ab"] for q in s])
    e = np.array([q["mag_err"] or np.nan for q in s])
    ax1.hist(m, bins=np.arange(math.floor(m.min()), math.ceil(m.max()) + 0.25, 0.25), color="#1d4ed8")
    ax1.set_xlabel(f"{an.info['filtro']} magnitude (AB)")
    ax1.set_ylabel("number of sources")
    ax1.set_title("Source counts")
    ax2.scatter(m, e, s=3, color="#1d4ed8")
    ax2.set_yscale("log")
    ax2.set_xlabel(f"{an.info['filtro']} magnitude (AB)")
    ax2.set_ylabel("magnitude error")
    ok = np.isfinite(e)
    lim = None
    if ok.sum() > 10:
        lim = limite_5sigma(m[ok], e[ok])
        if lim:
            ax2.axvline(lim, color="#b91c1c", ls="--", lw=1)
            ax2.text(lim, ax2.get_ylim()[1], f" 5σ ≈ {lim:.1f}", color="#b91c1c", va="top", fontsize="small")
    ax2.set_title("Photometric errors")


def limite_5sigma(m, e):
    """Magnitudine alla quale l'errore vale 0,217 (S/N = 5), da un'interpolazione."""
    m = np.asarray(m, dtype=float)
    e = np.array([np.nan if v is None else v for v in e], dtype=float)
    ok = np.isfinite(m) & np.isfinite(e)
    m, e = m[ok], e[ok]
    ordine = np.argsort(m)
    m, e = m[ordine], e[ordine]
    # errore medio per intervalli di 0,25 mag (le singole sorgenti sono rumorose)
    if len(m) > 50:
        bordi = np.arange(m.min(), m.max() + 0.25, 0.25)
        cent, med = [], []
        for a, b in zip(bordi[:-1], bordi[1:]):
            q = (m >= a) & (m < b)
            if q.sum() >= 5:
                cent.append((a + b) / 2)
                med.append(np.median(e[q]))
        if len(cent) > 2:
            m, e = np.array(cent), np.array(med)
    sopra = np.nonzero(e >= 0.217)[0]
    if len(sopra) == 0:
        return None
    k = sopra[0]
    if k == 0:
        return float(m[0])
    return float(np.interp(0.217, [e[k - 1], e[k]], [m[k - 1], m[k]]))


class Leggera:
    """Solo ciò che serve al mosaico (immagine ridotta, WCS, info): 18 rivelatori interi
    occuperebbero 1,2 GB di memoria."""

    def __init__(self, percorso, lato=256, log=None):
        a = Analisi(percorso, log)
        self.percorso, self.info, self.wcs, self.wcs_descr = a.percorso, a.info, a.wcs, a.wcs_descr
        self.forma = a.img.shape
        self._ridotta = riduci(a.img, lato)
        del a

    def ridotta(self, lato=256):
        return self._ridotta


def griglia_cielo(an, passo=32):
    """Bordi dei pixel ridotti di un rivelatore in (ra, dec), per pcolormesh."""
    ny, nx = an.forma if hasattr(an, "forma") else an.img.shape
    r, f = an.ridotta(256) if hasattr(an, "forma") else riduci(an.img, max(ny, nx) // passo)
    ys = np.arange(r.shape[0] + 1) * f - 0.5
    xs = np.arange(r.shape[1] + 1) * f - 0.5
    X, Y = np.meshgrid(xs, ys)
    ra, dec = pixel_a_radec(an.wcs, X, Y)
    return r, ra, dec


def disegna_mosaico(fig, analisi, titolo=None):
    """I rivelatori di un'esposizione sul cielo (proiezione gnomonica attorno al centro)."""
    ax = fig.add_subplot(111)
    pezzi = [a for a in analisi if a.wcs is not None]
    if not pezzi:
        ax.text(0.5, 0.5, "No coordinates in these files", ha="center", va="center", transform=ax.transAxes)
        return
    tutti = np.concatenate([a.ridotta(256)[0][np.isfinite(a.ridotta(256)[0])].ravel() for a in pezzi])
    tutti = tutti[:: max(1, tutti.size // 500000)]
    a_lim, b_lim = limiti_stretch(tutti, 1, 99.5)
    ra0 = float(np.degrees(np.arctan2(np.mean([math.sin(math.radians(float(a.wcs["CRVAL1"]))) for a in pezzi]),
                                      np.mean([math.cos(math.radians(float(a.wcs["CRVAL1"]))) for a in pezzi])))) % 360
    dec0 = float(np.mean([float(a.wcs["CRVAL2"]) for a in pezzi]))
    for a in pezzi:
        r, ra, dec = griglia_cielo(a)
        xi, eta = RA._proietta_tan(ra, dec, ra0, dec0)
        ax.pcolormesh(-xi, eta, immagine_asinh(r, a_lim, b_lim), cmap="gray", shading="flat", vmin=0, vmax=1,
                      rasterized=True)
        cx, cy = -np.mean(xi), np.mean(eta)
        if a.info["rivelatore"]:
            ax.text(cx, cy, a.info["rivelatore"].replace("WFI", ""), color="#fbbf24", ha="center", va="center",
                    fontsize="small", alpha=0.8)
    ax.set_aspect("equal")
    ax.set_xlabel("ΔRA·cos(Dec) (degrees, east to the left)")
    ax.set_ylabel("ΔDec (degrees)")
    ticks = ax.get_xticks()
    ax.set_xticks(ticks)
    ax.set_xticklabels([f"{-t:.2f}" for t in ticks])
    filtri = sorted({a.info["filtro"] for a in pezzi})
    ax.set_title(titolo or f"Roman WFI - {len(pezzi)} detectors, {', '.join(filtri)}, "
                           f"centre RA {ra0:.3f}°, Dec {dec0:+.3f}°", fontsize="medium")


def salva_figura(funzione, percorso, larghezza=11, altezza=8, dpi=150):
    """Disegna con funzione(fig) su una Figure Agg e salva (PNG/PDF) con la firma."""
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    fig = Figure(figsize=(larghezza, altezza), dpi=dpi, layout="constrained")
    FigureCanvasAgg(fig)
    funzione(fig)
    fig.text(0.995, 0.004, FIRMA, ha="right", va="bottom", fontsize="x-small", color="#6b7280")
    fig.savefig(percorso, dpi=dpi)
    return Path(percorso)


# =============================================================================
# FILE SUL PC
# =============================================================================
def elenca_asdf(cartella):
    c = Path(cartella)
    if not c.exists():
        return []
    return sorted(p for p in c.rglob("*.asdf") if p.is_file())


def descrivi_file(p):
    """Riga per la tabella dei file sul PC (veloce: legge solo l'intestazione)."""
    try:
        i = RA.leggi_info(p, usa_libreria=False)
        return {"nome": p.name, "filtro": i["filtro"], "rivelatore": i["rivelatore"], "livello": i["livello"],
                "data": (i["inizio"] or "")[:19], "mb": p.stat().st_size / 1e6, "percorso": str(p),
                "adatto": RA.problema_immagine(i) is None, "s_region": i.get("s_region") or ""}
    except Exception as e:
        return {"nome": p.name, "filtro": "?", "rivelatore": "", "livello": "?", "data": "",
                "mb": p.stat().st_size / 1e6, "percorso": str(p), "adatto": False, "errore": str(e)}


def _scheda_fits(chiave, valore, commento=""):
    """Una riga (card) FITS di 80 caratteri."""
    chiave = chiave.upper()[:8]
    if chiave in ("COMMENT", "HISTORY"):
        return f"{chiave:<8}{RA._ascii(valore)[:72]}".ljust(80)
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
        testo = RA._ascii(valore).replace("'", "''")[:68]
        v = f"'{testo:<8}'"
    riga = f"{chiave:<8}= {v}"
    if commento:
        riga += f" / {RA._ascii(commento)}"
    return riga[:80].ljust(80)


def _blocco_intestazione(schede):
    testo = "".join(schede) + "END".ljust(80)
    testo += " " * ((-len(testo)) % 2880)
    return testo.encode("ascii")


def scrivi_fits(destinazione, img, primaria, wcs=None, unita=""):
    """FITS con un'estensione immagine SCI (float32) senza astropy. primaria: lista (chiave, valore, commento)."""
    img = np.ascontiguousarray(img, dtype=">f4")
    ny, nx = img.shape
    p = [_scheda_fits("SIMPLE", True, "conforms to FITS standard"), _scheda_fits("BITPIX", 8),
         _scheda_fits("NAXIS", 0), _scheda_fits("EXTEND", True)]
    p += [_scheda_fits(*t) for t in primaria]
    e = [_scheda_fits("XTENSION", "IMAGE", "image extension"), _scheda_fits("BITPIX", -32), _scheda_fits("NAXIS", 2),
         _scheda_fits("NAXIS1", nx), _scheda_fits("NAXIS2", ny), _scheda_fits("PCOUNT", 0), _scheda_fits("GCOUNT", 1),
         _scheda_fits("EXTNAME", "SCI")]
    if wcs is not None:
        for k in ("WCSAXES", "CTYPE1", "CTYPE2", "CUNIT1", "CUNIT2", "CRPIX1", "CRPIX2", "CRVAL1", "CRVAL2",
                  "CD1_1", "CD1_2", "CD2_1", "CD2_2", "RADESYS"):
            if k in wcs:
                v = wcs[k]
                e.append(_scheda_fits(k, v if isinstance(v, str) else float(v) if k != "WCSAXES" else int(v)))
    if unita:
        e.append(_scheda_fits("BUNIT", unita))
    dati = img.tobytes()
    dati += b"\0" * ((-len(dati)) % 2880)
    with open(destinazione, "wb") as f:
        f.write(_blocco_intestazione(p))
        f.write(_blocco_intestazione(e))
        f.write(dati)
    return Path(destinazione)


def leggi_fits_sci(percorso):
    """Rilettura minima del FITS scritto da scrivi_fits (per la verifica)."""
    with open(percorso, "rb") as f:
        b = f.read()
    pos, hdu = 0, []
    while pos < len(b):
        h = {}
        while True:
            blocco = b[pos:pos + 2880].decode("ascii")
            pos += 2880
            fine = False
            for k in range(36):
                c = blocco[80 * k:80 * k + 80]
                if c.startswith("END "):
                    fine = True
                    break
                if c[8:10] == "= ":
                    h[c[:8].strip()] = c[10:].split("/")[0].strip().strip("'").strip()
            if fine:
                break
        n = 0
        if int(h.get("NAXIS", 0)) == 2:
            nx, ny = int(h["NAXIS1"]), int(h["NAXIS2"])
            n = nx * ny * 4
            hdu.append((h, np.frombuffer(b[pos:pos + n], dtype=">f4").reshape(ny, nx)))
        else:
            hdu.append((h, None))
        pos += n + ((-n) % 2880)
    return hdu


def converti_fits(percorso, cartella, log=print):
    """Converte un .asdf in FITS (per AutoAstroPipe), senza astropy. (destinazione, ok, descrizione WCS)."""
    cartella = Path(cartella)
    cartella.mkdir(parents=True, exist_ok=True)
    a = Analisi(percorso, log)
    info = a.info
    base = RA.nome_base(info)
    dest = cartella / f"{base}.fits"
    k = 1
    while dest.exists():
        k += 1
        dest = cartella / f"{base}_{k}.fits"
    prim = [("TELESCOP", "ROMAN", "Nancy Grace Roman Space Telescope"), ("INSTRUME", "WFI", "Wide Field Instrument"),
            ("FILTER", info["filtro"], "optical element")]
    if info["rivelatore"]:
        prim.append(("DETECTOR", info["rivelatore"], "WFI detector"))
    if info["esposizione"]:
        prim.append(("EXPTIME", float(info["esposizione"]), "exposure time (s)"))
    if info["inizio"]:
        prim.append(("DATE-OBS", info["inizio"][:23], "exposure start"))
    if info["lambda_um"]:
        prim.append(("PHOTPLAM", info["lambda_um"] * 1e4, "pivot wavelength (Angstrom)"))
    if a.fattore_mjysr and a.unita_originale == "DN/s":
        prim.append(("PHOTMJSR", float(a.fattore_mjysr), "MJy/sr per DN/s"))
    if a.area_pixel:
        prim.append(("PIXAR_SR", float(a.area_pixel), "pixel area (sr)"))
    prim += [("ROMANLIV", info["livello"], "Roman product level"), ("ORIGFILE", Path(percorso).name[:68], "original ASDF"),
             ("CREATOR", f"RomanPipe {VERSIONE}", "converted by"), ("AUTHOR", AUTORE),
             ("HISTORY", f"Converted from Roman ASDF {Path(percorso).name}"), ("HISTORY", f"WCS: {a.wcs_descr}")]
    scrivi_fits(dest, a.img, prim, a.wcs, a.unita_originale)
    letto = leggi_fits_sci(dest)[1][1]
    ok = letto.shape == a.img.shape and bool(np.array_equal(letto.astype(np.float32), a.img, equal_nan=True))
    return dest, ok, a.wcs_descr


def trova_autoastropipe():
    for p in (Path.home() / ".local" / "bin" / "AutoAstroPipe", Path.home() / ".local" / "bin" / "autoastropipe"):
        if p.exists():
            return p
    return shutil.which("AutoAstroPipe") or shutil.which("autoastropipe")


# =============================================================================
# PROVE AUTOMATICHE DEL MOTORE (senza rete: dati sintetici e server locali)
# =============================================================================
MAST_FILE_PROVA = {}      # nome del prodotto → file del server di prova (retrieve_product)


def _server_prova(cartella):
    """Server HTTP locale: file con Range (come S3) e una finta API di MAST."""
    import http.server
    import socketserver

    class Gestore(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _mast(self):
            """Come il MAST vero (9/12/2026): 204 vuoto se c'è «Accept: application/json»;
            niente token; 500 se program = "500" (sovraccarico); retrieve_product → 302 al file."""
            if "/api/v0.1/" not in self.path:
                return False
            n = int(self.headers.get("Content-Length") or 0)
            corpo = json.loads(self.rfile.read(n) or b"{}") if n else {}
            self.server.richieste.append({"percorso": self.path, "corpo": corpo, "accept": self.headers.get("Accept"),
                                          "token": self.headers.get("Authorization")})
            codice = 200
            if "application/json" in (self.headers.get("Accept") or ""):
                self.send_response(204)
                self.end_headers()
                return True
            if self.path.endswith("/search"):
                cond = {k: v for c in corpo.get("conditions", []) for k, v in c.items()}
                if cond.get("program") == "500":
                    codice, testo = 500, b"Internal Server Error"
                elif corpo.get("radius", 0) > 1800:
                    codice, testo = 400, json.dumps({"detail": "Radius greater than 30 arcminutes is not supported"}).encode()
                else:
                    righe = [{"fileSetName": f"r0099901001001001001_0001_wfi{k:02d}_f158", "productLevel": "1, 2, 4",
                              "optical_element": "F158", "detector": f"WFI{k:02d}", "ra": 10.0 + 0.01 * (k - 7),
                              "dec": -40.0, "visit_start_time": "2026-11-02T03:04:05", "exposure_time": 139.8,
                              "program": 999, "program_title": "CAR 169.2 prova", "program_category": "COM",
                              "dataset_category": "detector", "exposure_type": "WFI_IMAGE"} for k in (7, 8)]
                    righe.append({"fileSetName": "r00999_p_v01001001001001_001m00x00y00_f158", "productLevel": "3, 4",
                                  "optical_element": "F158", "detector": None, "ra": 10.0, "dec": -40.0,
                                  "visit_start_time": None, "exposure_start_time": None, "exposure_time": 1453.6,
                                  "program": 999, "program_category": "COM", "dataset_category": "skycell"})
                    if cond.get("productLevel"):
                        righe = [r for r in righe if cond["productLevel"] in r["productLevel"]]
                    testo = json.dumps({"results": [] if corpo.get("count_only") else righe,
                                        "totalResults": len(righe), "search_params": corpo}).encode()
            elif self.path.endswith("/post_list_products"):
                prod = []
                for d in corpo.get("dataset_ids", []):
                    suff = ("_coadd.asdf", "_cat.parquet", "_thumb.png") if "_p_" in d else (
                        "_uncal.asdf", "_cal.asdf", "_cat.parquet", "_thumb.png")
                    prod += [{"filename": d + s_, "size": 214437526 if s_ == "_cal.asdf" else 1000, "file_suffix": s_[:-5]}
                             for s_ in suff]
                prod.append({"filename": "roman_wfi_flat_0478.asdf", "size": 134539282, "category": "REFERENCE"})
                testo = json.dumps({"products": prod}).encode()
            elif "/retrieve_product" in self.path:
                nome = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("product_name", [""])[0]
                self.send_response(302)
                self.send_header("Location", "/" + urllib.parse.quote(MAST_FILE_PROVA.get(nome, nome)))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return True
            else:
                codice, testo = 404, b"{}"
            self.send_response(codice)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(testo)))
            self.end_headers()
            self.wfile.write(testo)
            return True

        def do_GET_mast(self):
            return "/retrieve_product" in self.path and self._mast()

        def do_POST(self):
            self._mast()

        def do_HEAD(self):
            self.do_GET(solo_testa=True)

        def do_GET(self, solo_testa=False):
            if self.do_GET_mast():
                return
            p = Path(cartella) / urllib.parse.unquote(self.path.lstrip("/").split("?")[0])
            if not p.is_file():
                self.send_response(404)
                self.end_headers()
                return
            dati = p.read_bytes()
            inizio = 0
            rng = self.headers.get("Range")
            if rng:
                inizio = int(rng.split("=")[1].split("-")[0])
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {inizio}-{len(dati) - 1}/{len(dati)}")
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(len(dati) - inizio))
            self.end_headers()
            if not solo_testa:
                try:
                    self.wfile.write(dati[inizio:])
                except (ConnectionError, BrokenPipeError):
                    pass                     # il client ha interrotto (prova «scarico fermato»)

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Gestore)
    srv.daemon_threads = True
    srv.richieste = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/"


def crea_asdf_prova(percorso, n_stelle=60, seme=1, lato=512, ra0=10.0, dec0=-40.0, filtro="F158", rivelatore="WFI07",
                    mosaico=False, correlato=False):
    """File Roman sintetico con stelle gaussiane di flusso noto: L2 (DN/s, fattore 0,5 MJy/sr per DN/s)
    oppure, con mosaico=True, L3 come i mosaici di romancal (MJy/sr, passo flux COMPLETE, niente
    photometry, scala in wcsinfo.pixel_scale, data in coadd_info.time_first). Restituisce le stelle."""
    rng = np.random.default_rng(seme)
    img = rng.normal(0.8, 0.05, (lato, lato)).astype(np.float32)
    if correlato:                      # come un mosaico ricampionato: pixel vicini correlati
        from scipy import ndimage as ndi
        r = ndi.gaussian_filter(rng.normal(0, 1, (lato, lato)), 1.2)
        img = (0.8 + 0.05 * r / r.std()).astype(np.float32)
    yy, xx = np.mgrid[0:lato, 0:lato]
    stelle = []
    for k in range(n_stelle):
        x, y = rng.uniform(20, lato - 20, 2)
        fl = float(10 ** rng.uniform(1.0, 3.0))           # DN/s totali
        s = 2.0 if mosaico else 1.0          # stessa stella: σ = 0,11″ = 1 px rivelatore = 2 px mosaico
        img += (fl / (2 * math.pi * s * s) * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * s * s))).astype(np.float32)
        stelle.append((x, y, fl))
    dq = np.zeros((lato, lato), dtype=np.uint32)
    dq[5:9, 5:9] = 1
    scala = (0.055 if mosaico else 0.11) / 3600
    vert = []
    for px, py in ((-0.5, -0.5), (-0.5, lato - 0.5), (lato - 0.5, lato - 0.5), (lato - 0.5, -0.5)):
        xi, eta = -(px - (lato - 1) / 2) * scala, (py - (lato - 1) / 2) * scala
        r, d = RA._deproietta_tan(xi, eta, ra0, dec0)
        vert += [float(r), float(d)]
    s_region = "POLYGON ICRS " + " ".join(f"{v:.9f}" for v in vert)
    meta = {"model_type": "ImageModel", "product_type": "l2", "telescope": "ROMAN",
            "instrument": {"name": "WFI", "optical_element": filtro, "detector": rivelatore},
            "exposure": {"exposure_time": 139.8, "start_time": "2027-01-02T03:04:05.000"},
            "photometry": {"conversion_megajanskys": 0.5, "pixel_area": (0.11 / 206264.806) ** 2},
            "wcsinfo": {"s_region": s_region, "ra_ref": ra0, "dec_ref": dec0}}
    if mosaico:
        meta = {"model_type": "MosaicModel", "product_type": "p_visit_coadd", "telescope": "ROMAN",
                "instrument": {"name": "WFI", "optical_element": filtro},
                "cal_step": {"flux": "COMPLETE", "resample": "COMPLETE"},
                "coadd_info": {"exposure_time": 495.6, "time_first": "2027-07-05T14:41:26.000"},
                "wcsinfo": {"s_region": s_region, "pixel_scale": scala, "ra": ra0, "dec": dec0}}
        img = img * 0.5                                   # MJy/sr (stesso fattore del file L2)
        RA.scrivi_asdf_prova(percorso, {"meta": meta}, {"data": img, "weight": np.ones_like(img)})
        return stelle
    meta["cal_step"] = {"flux": "INCOMPLETE", "photom": "COMPLETE"}
    RA.scrivi_asdf_prova(percorso, {"meta": meta}, {"data": img, "dq": dq})
    return stelle


def autotest_motore(cartella, stampa=print):
    """Prove del motore su dati sintetici. Restituisce (riuscite, totali)."""
    cart = Path(cartella)
    cart.mkdir(parents=True, exist_ok=True)
    esiti = []

    def v(cond, testo):
        esiti.append(bool(cond))
        stampa(f"  {'OK ' if cond else 'NO '} {testo}")

    # 1. manifesti sintetici
    cat_dir = cart / "cataloghi"
    cat_dir.mkdir(exist_ok=True)
    with open(cat_dir / "hlwas_manifest.ecsv", "w") as f:
        f.write("# %ECSV 1.0\n# ---\n# schema: astropy-2.0\n")
        f.write("wfi_ra wfi_dec wfi_pa detector_ra detector_dec detector optical_element start_time end_time "
                "ma_table_id exptime pass segment observation visit exposure l1_s3_uri l2_s3_uri\n")
        for k, (ra, dec) in enumerate([(10.0, -40.0), (10.1, -40.05), (12.0, -41.0)]):
            for riv in ("WFI01", "WFI02"):
                g = f"r00342010100010050{k:02d}_0003"
                f.write(f"{ra} {dec} 0 {ra} {dec} {riv} F158 2027-07-13T12:59:05.000 2027-07-13T13:03:59.110 "
                        f"SCI1018 294.1 10 1 5 7 3 s3://stpubdata/roman/nexus/soc_simulations/r00342/l1/{g}_{riv.lower()}_f158_uncal.asdf "
                        f"s3://stpubdata/roman/nexus/soc_simulations/r00342/l2/{g}_{riv.lower()}_f158_cal.asdf\n")
    cat = Catalogo.carica(cat_dir)
    v(len(cat) == 6, f"manifesto letto: {len(cat)} righe (attese 6)")
    cat2 = Catalogo.carica(cat_dir)
    v(len(cat2) == 6 and (cat_dir / "hlwas_manifest.npz").exists(), "cache .npz scritta e riletta")
    idx, dist = cat.cerca(10.0, -40.0, 0.2, filtri=["F158"], livello="L2")
    v(len(idx) == 4 and dist[idx[0]] < 1e-6, f"ricerca a cono: {len(idx)} file entro 0,2° (attesi 4)")
    idx, _ = cat.cerca(10.0, -40.0, 5, rivelatore="WFI02", una_esposizione=True)
    v(len(idx) == 2, f"esposizione intera: {len(idx)} rivelatori (attesi 2)")
    r = cat.riga(idx[0])
    v(r["url"].startswith(S3_BASE) and r["url"].endswith("_cal.asdf"), "indirizzo S3 pubblico dal manifesto")
    v(url_miniatura(r).endswith("_thumb.png"), "indirizzo della miniatura")
    # 2. coordinate
    c1 = leggi_coordinate("03:30:24 -52:33:00")
    c2 = leggi_coordinate("52.6, -52.5")
    v(c1 and abs(c1[0] - 52.6) < 1e-6 and abs(c1[1] + 52.55) < 1e-6 and c2 == (52.6, -52.5)
      and leggi_coordinate("M 31") is None, "coordinate decimali e sessagesimali")
    v(abs(float(distanza_gradi(0, 0, 0, 1)) - 1) < 1e-9 and abs(float(distanza_gradi(10, 80, 190, 80)) - 20) < 1e-6,
      "distanza angolare")
    # 3. file ASDF sintetico e analisi
    p = cart / "r0099901001001001001_0001_wfi07_f158_cal.asdf"
    stelle = crea_asdf_prova(p)
    a = Analisi(p)
    v(a.img.shape == (512, 512) and np.isnan(a.img[6, 6]), "file ASDF sintetico letto, pixel DO_NOT_USE = NaN")
    v(a.fattore_mjysr == 0.5 and a.unita_originale == "DN/s", f"unità: {a.unita_originale}, fattore MJy/sr {a.fattore_mjysr}")
    s = abs(scala_pixel_arcsec(a.wcs) - 0.11)
    v(a.wcs is not None and s < 0.002, f"WCS dal contorno del campo, pixel {scala_pixel_arcsec(a.wcs):.4f}″")
    sorg = a.trova_sorgenti(soglia=5)
    trovate, scarti_mag, scarti_pos = 0, [], []
    for x, y, fl in stelle:
        d = [math.hypot(q["x"] - x, q["y"] - y) for q in sorg]
        if d and min(d) < 1.5:
            trovate += 1
            q = sorg[int(np.argmin(d))]
            m_vera = -2.5 * math.log10(fl * 0.5 * a.area_pixel * 1e6 / JANSKY_AB)
            scarti_mag.append(q["mag_ab"] - m_vera)
            scarti_pos.append(min(d))
    v(trovate >= 0.9 * len(stelle), f"sorgenti trovate: {trovate} su {len(stelle)} stelle ({len(sorg)} in tutto)")
    med = float(np.median(scarti_mag)) if scarti_mag else 99
    # apertura di 0,33″ = 3 px su una gaussiana σ=1: dentro c'è il 98,9 % del flusso → +0,012 mag
    v(abs(med - 0.012) < 0.03, f"magnitudini AB: scarto mediano {med:+.3f} mag (atteso +0,012 per l'apertura)")
    v(np.median(scarti_pos) < 0.3, f"posizioni: scarto mediano {np.median(scarti_pos):.2f} pixel")
    q = sorg[0]
    ra_v, dec_v = pixel_a_radec(a.wcs, q["x"], q["y"])
    xi_atteso = -(q["x"] - 255.5) * 0.11 / 3600
    ra_a, dec_a = RA._deproietta_tan(xi_atteso, (q["y"] - 255.5) * 0.11 / 3600, 10.0, -40.0)
    v(float(distanza_gradi(ra_v, dec_v, ra_a, dec_a)) * 3600 < 0.2, "coordinate delle sorgenti (< 0,2″)")
    csvp = a.salva_sorgenti(cart / "sorgenti.csv")
    righe = [r for r in open(csvp, encoding="utf-8") if not r.startswith("#")]
    v(len(righe) == len(sorg) + 1 and righe[0].startswith("id,ra,dec"), "CSV delle sorgenti (in inglese)")
    for nome, fun in (("anteprima", lambda f: disegna_anteprima(f, a)), ("magnitudini", lambda f: disegna_magnitudini(f, a)),
                      ("mosaico", lambda f: disegna_mosaico(f, [Leggera(p)]))):
        out = salva_figura(fun, cart / f"prova_{nome}.png", 8, 6, 80)
        v(out.exists() and out.stat().st_size > 5000, f"figura «{nome}» salvata")
    # 1.1: mosaico L3 (dati già in MJy/sr) – prima le magnitudini non c'erano
    p3 = cart / "r00342_p_v01004001001009_999m00x00y00_f158_coadd.asdf"
    stelle3 = crea_asdf_prova(p3, seme=2, mosaico=True)
    a3 = Analisi(p3)
    s3 = a3.trova_sorgenti(soglia=5)
    sc3 = []
    for x, y, fl in stelle3:
        d = [math.hypot(q["x"] - x, q["y"] - y) for q in s3]
        if d and min(d) < 1.5:
            q = s3[int(np.argmin(d))]
            if q["mag_ab"] is not None:
                sc3.append(q["mag_ab"] + 2.5 * math.log10(fl * 0.5 * a3.area_pixel * 1e6 / JANSKY_AB))
    v(a3.info["livello"] == "L3" and a3.unita_originale == "MJy/sr" and a3.fattore_mjysr == 1.0
      and a3.info["inizio"].startswith("2027-07-05"), f"mosaico L3: unità {a3.unita_originale}, data {a3.info['inizio'][:10]}")
    v(len(sc3) >= 50 and abs(float(np.median(sc3)) - 0.012) < 0.03,
      f"mosaico L3: magnitudini AB per {len(sc3)} stelle, scarto mediano "
      f"{float(np.median(sc3)) if sc3 else float('nan'):+.3f} mag")
    # 1.2: mosaico con rumore correlato e NESSUNA stella → quasi nessuna sorgente finta
    p4 = cart / "r00342_p_v01004001001009_999m00x00y01_f158_coadd.asdf"
    crea_asdf_prova(p4, n_stelle=0, seme=3, mosaico=True, correlato=True)
    a4 = Analisi(p4)
    s4 = a4.trova_sorgenti(soglia=5)
    v(len(s4) <= 3 and a4.correlazione > 1.5,
      f"rumore correlato senza stelle: {len(s4)} finte sorgenti (al massimo 3), correlazione ×{a4.correlazione:.1f}")
    v(abs(a3.raggio_px - 6.0) < 0.1 and abs(a.raggio_px - 3.0) < 0.1,
      f"apertura di 0,33″: {a.raggio_px:.1f} px sui rivelatori, {a3.raggio_px:.1f} px sui mosaici")
    fp, ok_f, _ = converti_fits(p, cart / "fits")
    h = leggi_fits_sci(fp)
    v(ok_f and h[1][0]["EXTNAME"] == "SCI" and h[0][0]["FILTER"] == "F158" and "CD1_1" in h[1][0],
      f"conversione in FITS senza astropy ({fp.name}, pixel identici)")
    d = descrivi_file(p)
    v(d["filtro"] == "F158" and d["livello"] == "L2" and d["adatto"], "descrizione veloce del file")
    # 4. scarico (con ripresa) e MAST finto
    srv, base = _server_prova(cart)
    try:
        dest = cart / "scaricati" / "copia.asdf"
        parz = dest.with_name(dest.name + ".parziale")
        dest.parent.mkdir(exist_ok=True)
        parz.write_bytes(p.read_bytes()[:12345])
        visti = []
        scarica(base + p.name, dest, progresso=lambda f, t: visti.append((f, t)))
        v(dest.read_bytes() == p.read_bytes() and not parz.exists(), "scarico ripreso da un .parziale (Range)")
        v(dimensione_remota(base + p.name) == p.stat().st_size, "dimensione remota (HEAD)")
        fermo = threading.Event()
        fermo.set()
        try:
            scarica(base + p.name, cart / "scaricati" / "fermato.asdf", fermo=fermo)
            v(False, "scarico fermato")
        except InterruptedError:
            v(True, "scarico fermato dal pulsante")
        mb = base + "search/{m}/api/v0.1/{servizio}"
        req = urllib.request.Request(mb.format(m="roman_wfi", servizio="search"), data=b'{"conditions":[]}',
                                     headers={"Content-Type": "application/json", "Accept": "application/json, */*"})
        with urllib.request.urlopen(req, timeout=10) as r:
            v(r.status == 204, "server di prova come MAST: con «Accept: application/json» risponde 204 vuoto")
        mast = Mast(base=mb)
        righe = mast.cerca(programma="1060", livello="L2", filtri=["F158"])
        ult = srv.richieste[-1]
        v(len(righe) == 2 and all(r["livello"] == "L2" and r["mast"] for r in righe) and ult["accept"] is None
          and ult["token"] is None and mast.missione == "roman_wfi",
          f"MAST (formato del sito): {len(righe)} rivelatori L2, niente Accept né token, missione {mast.missione}")
        cond = {k: v_ for c in ult["corpo"]["conditions"] for k, v_ in c.items()}
        v(cond == {"program_category": "COM", "program": "1060", "productLevel": "2", "optical_element": "F158"},
          f"condizioni inviate: {cond}")
        righe3 = mast.cerca(10.0, -40.0, 5.0, livello="L3")
        v(len(righe3) == 1 and righe3[0]["livello"] == "L3" and srv.richieste[-1]["corpo"]["radius"] == 1800,
          "MAST: mosaico L3 a cono, raggio ridotto a 30′ (1800″)")
        try:
            mast.cerca(programma="500")
            v(False, "MAST sovraccarico")
        except MastLento as e:
            v("sovraccarico" in str(e), "MAST sovraccarico (500): messaggio chiaro")
        nome, mbyte = mast.scegli_file(righe[0], con_dimensione=True)
        v(nome.endswith("_wfi07_f158_cal.asdf") and abs(mbyte - 214.4) < 0.1,
          f"MAST: scelto {nome} ({mbyte:.0f} MB), non i file di riferimento")
        MAST_FILE_PROVA[nome] = p.name
        dest = cart / "scaricati" / nome
        scarica(mast.url_prodotto(nome), dest)
        v(dest.read_bytes() == p.read_bytes(), "MAST: scarico tramite retrieve_product (rimando a S3)")
        v(url_miniatura(righe[0], mast).endswith("retrieve_product?product_name=r0099901001001001001_0001_wfi07_f158_thumb.png"),
          "MAST: indirizzo della miniatura")
    finally:
        srv.shutdown()
    return sum(esiti), len(esiti)
