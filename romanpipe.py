#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ROMANPIPE 1.3 - i dati del Nancy Grace Roman Space Telescope
============================================================
(C) 2026 Edoardo Battistel - licenza BSD-3

Cerca i file del telescopio Roman, li fa scegliere, li scarica e li analizza.
  Cerca      simulazioni ufficiali STScI (subito, senza account) oppure MAST (dati veri,
             con il token personale: durante la messa in servizio MAST non li apre ancora)
  Scarica    coda con avanzamento, ripresa dei file interrotti, pulsante Ferma
  Analizza   anteprima, sorgenti con magnitudini AB e coordinate, mosaico dei 18
             rivelatori, conversione in FITS e apertura in AutoAstroPipe

Uso:
    python3 romanpipe.py                 la finestra
    python3 romanpipe.py --autotest      prove dei calcoli + finestra (controlla_finestra)
    python3 romanpipe.py --scala 200     testo al 200 %
"""
import argparse
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import tkinter as tk
from tkinter import ttk

import finestra_comune as fc
import motore_roman as M

NOME = "RomanPipe"
VERSIONE = M.VERSIONE
FONTI = ["Simulazioni ufficiali", "MAST: dati veri di Roman"]
PRODOTTI = {"Rivelatori (livello 2)": "L2", "Mosaici (livello 3)": "L3"}
MASSIMI = ["50", "100", "200", "500", "1000", "2000"]
CAMPI_PRONTI = {          # valori brevi (≤ 34 caratteri, regola 22b)
    "Scegli un campo…": None,
    "Simulato: centro della Via Lattea": (267.807, -29.237),
    "Simulato: campo di galassie": (9.223, -44.134),
    "Abell 3128 (prime immagini)": (52.47, -52.70),
    "Nebulosa della Carena": (161.27, -59.87),
    "Grande Nube di Magellano": (80.89, -69.76),
    "Centro galattico (Sgr A*)": (266.417, -29.008),
    "Fornax A (NGC 1316)": (50.674, -37.208),
}
BASE = {"gruppo": list(M.GRUPPI_MAST)[0], "fonte": FONTI[0], "raggio": "0.3", "filtro": "Tutti", "prodotti": "Rivelatori (livello 2)",
        "rivelatore": "Tutti", "massimo": "200", "oggetto": "267.807 -29.237", "cartella": ""}


class Programma:
    def __init__(self, autotest=False, scala=None, cartella_dati=None, cartella_cataloghi=None):
        self.autotest = autotest
        base = dict(BASE, cartella=str(cartella_dati or M.cartella_scarico_predefinita()))
        self.f = fc.Finestra(NOME, f"{NOME} {VERSIONE} – i dati del telescopio spaziale Roman",
                             programma="romanpipe", icona="romanpipe.png", versione=VERSIONE,
                             impostazioni_base=base, autotest=autotest, scala=scala)
        f = self.f
        self.imp = f.impostazioni
        if cartella_dati:
            self.imp["cartella"] = str(cartella_dati)
        self.cartella_cataloghi = Path(cartella_cataloghi or M.cartella_cataloghi())
        self.catalogo = None
        self.risultati = []
        self.centro = None              # (ra, dec, nome)
        self.miniatura = None           # (immagine, titolo)
        self.coda = []                  # dict: riga, stato, percorso
        self.lavoro_scarico = None
        self.lavoro = None
        self.lavoro_cerca = None
        self.analisi = None
        self.mosaico = None
        self.file_locali = []
        self.errori = []
        self.ultima_cartella_risultati = None
        self._avviato = False
        self.schede = fc.Schede(f.corpo)
        self.schede.pack(fill="both", expand=True)
        self._scheda_cerca()
        self._scheda_scarica()
        self._scheda_analizza()
        self._scheda_registro()
        f.barra.pulsante("Apri la cartella", self.apri_cartella)
        f.barra.pulsante("Esci", f.chiudi)
        f.alla_chiusura(self._ferma_tutto)
        f.radice.report_callback_exception = self._errore_tk
        f.radice.after(300, self._avvio)

    # ================================================================== utilità
    def scrivi(self, testo):
        self.registro.scrivi(time.strftime("%H:%M:%S ") + str(testo))

    def stato(self, testo):
        """Riga di stato corta (regola 22a); il testo intero va nel registro."""
        t = str(testo)
        self.scrivi(t)
        if len(t) > 90:
            t = t[:87] + "…"
        self.f.stato(t)

    def _errore_tk(self, tipo, valore, tb):
        testo = "".join(traceback.format_exception(tipo, valore, tb))
        self.errori.append(f"{tipo.__name__}: {valore}")
        self.scrivi(testo)
        if not self.autotest:
            self.f.errore("Errore", testo[-2500:])

    def _al_errore(self, testo):
        self.errori.append(testo.strip().splitlines()[-1] if testo else "errore")
        self.scrivi(testo)
        ultima = testo.strip().splitlines()[-1] if testo else ""
        self.stato("Errore: " + ultima)
        if not self.autotest:
            self.f.errore("Qualcosa non ha funzionato", ultima + "\n\nDettagli nella scheda Registro.")

    @property
    def cartella(self):
        return Path(self.imp.get("cartella") or M.cartella_scarico_predefinita())

    def _ferma_tutto(self):
        for l in (self.lavoro_scarico, self.lavoro, self.lavoro_cerca):
            if l is not None:
                l.ferma()

    def _occupato(self):
        if self.lavoro is not None and self.lavoro.attivo:
            self.f.messaggio("Un momento", "Sto ancora lavorando: aspetta che finisca.")
            return True
        return False

    # ================================================================== scheda «Cerca»
    def _scheda_cerca(self):
        f = self.f
        cornice = self.schede.aggiungi("Cerca")
        pan = fc.PannelloDiviso(cornice, f)
        pan.pack(fill="both", expand=True)
        col = fc.ColonnaScorrevole(pan, f)
        destra = ttk.Frame(pan, padding=(8, 8, 8, 4))
        pan.metti(col, destra)
        i = col.interno
        intro = fc.Etichetta(i, "Cerca i file del telescopio Roman, scegli quelli che ti interessano nella "
                                "tabella (clic, Ctrl+clic, Maiusc+clic; doppio clic = miniatura) e scaricali. Su MAST ci sono i dati "
                                "veri della messa in servizio (dicembre 2026): MAST è lento in questi giorni, una "
                                "ricerca può durare 1–2 minuti.", f)
        col.aggiungi(intro)
        f.nascondi_da_scala(intro)
        self.v_fonte = tk.StringVar(f.radice, value=self.imp.get("fonte", FONTI[0]))
        col.aggiungi(fc.RigaTendina(i, "Dove cercare", FONTI, self.v_fonte, larga=True, finestra=f,
                                    comando=lambda v: self.imp.imposta("fonte", v)))
        gruppo = self.imp.get("gruppo", BASE["gruppo"])
        self.v_gruppo = tk.StringVar(f.radice, value=gruppo if gruppo in M.GRUPPI_MAST else BASE["gruppo"])
        col.aggiungi(fc.RigaTendina(i, "Dati veri consigliati da STScI (programma)", list(M.GRUPPI_MAST), self.v_gruppo,
                                    larga=True, finestra=f, comando=self.scegli_gruppo))
        self.v_campo = tk.StringVar(f.radice, value=list(CAMPI_PRONTI)[0])
        col.aggiungi(fc.RigaTendina(i, "Campi pronti", list(CAMPI_PRONTI), self.v_campo, larga=True, finestra=f,
                                    comando=self.scegli_campo))
        self.v_oggetto = tk.StringVar(f.radice, value=self.imp.get("oggetto", BASE["oggetto"]))
        col.aggiungi(fc.RigaCampo(i, "Oggetto o coordinate (RA Dec in gradi)", self.v_oggetto, caratteri=18,
                                  finestra=f))
        rp = fc.RigaPulsanti(i, f)
        self.b_trova = rp.pulsante("Trova le coordinate", self.trova_coordinate)
        col.aggiungi(rp)
        self.e_coord = fc.Etichetta(i, "", f, style="Piccolo.TLabel")
        col.aggiungi(self.e_coord)
        self.v_raggio = tk.StringVar(f.radice, value=self.imp.get("raggio", BASE["raggio"]))
        col.aggiungi(fc.RigaCampo(i, "Raggio della ricerca (gradi)", self.v_raggio, caratteri=6, finestra=f))
        self.v_filtro = tk.StringVar(f.radice, value=self.imp.get("filtro", "Tutti"))
        col.aggiungi(fc.RigaTendina(i, "Filtro", ["Tutti"] + M.FILTRI, self.v_filtro, finestra=f))
        self.v_prodotti = tk.StringVar(f.radice, value=self.imp.get("prodotti", BASE["prodotti"]))
        col.aggiungi(fc.RigaTendina(i, "Che cosa", list(PRODOTTI), self.v_prodotti, larga=True, finestra=f))
        self.v_riv = tk.StringVar(f.radice, value=self.imp.get("rivelatore", "Tutti"))
        col.aggiungi(fc.RigaTendina(i, "Rivelatore", ["Tutti"] + M.RIVELATORI, self.v_riv, finestra=f))
        self.s_intera = fc.Spunta(i, "Solo un'esposizione intera (tutti i 18 rivelatori della più vicina)",
                                  finestra=f)
        col.aggiungi(self.s_intera)
        self.v_massimo = tk.StringVar(f.radice, value=self.imp.get("massimo", BASE["massimo"]))
        col.aggiungi(fc.RigaTendina(i, "Risultati al massimo", MASSIMI, self.v_massimo, finestra=f))
        rp2 = fc.RigaPulsanti(i, f)
        self.b_cerca = rp2.pulsante("Cerca", self.cerca, grande=True)
        col.aggiungi(rp2)
        self.sugg_cerca = fc.Suggerimento(i, f)
        col.aggiungi(self.sugg_cerca)
        col.aggiungi(ttk.Separator(i, orient="horizontal"), pady=(6, 8))
        col.aggiungi(ttk.Label(i, text="Tabelle delle simulazioni", style="Titolo.TLabel"))
        self.e_cataloghi = fc.Etichetta(i, "", f)
        col.aggiungi(self.e_cataloghi)
        rp3 = fc.RigaPulsanti(i, f)
        rp3.pulsante("Importa le tabelle", self.importa_tabelle)
        col.aggiungi(rp3)
        col.aggiungi(f.tendina_scala(i))
        # ---- destra: tabella, pulsanti, mappa
        destra.columnconfigure(0, weight=1)
        r = f.altezza_riga()
        destra.rowconfigure(0, weight=3, minsize=r * 3)
        destra.rowconfigure(4, weight=2, minsize=r * 2)
        self.tab_ris = fc.Tabella(destra, [("nome", "File", "r0034201010001005007_0003_wfi15_f129_cal"),
                                           ("filtro", "Filtro", "F129"), ("riv", "Rivelatore", "WFI15"),
                                           ("liv", "Liv.", "L2"), ("dist", "Distanza", "123.4′"),
                                           ("data", "Data", "2027-07-13 12:59"), ("mb", "MB", "385")], f, altezza=8)
        self.tab_ris.configure(width=200, height=120)
        self.tab_ris.grid_propagate(False)                       # regola 22c
        self.tab_ris.albero.configure(selectmode="extended")
        self.tab_ris.albero.bind("<<TreeviewSelect>>", lambda e: self._selezione_cambiata(), add="+")
        self.tab_ris.albero.bind("<Double-1>", lambda e: self.mostra_miniatura(), add="+")
        self.tab_ris.grid(row=0, column=0, sticky="nsew")
        # due file separate: in una RigaACapo le colonne sono allineate fra le righe, e un pulsante grande
        # nella seconda fila allargava la prima oltre il bordo (200 %, 8/12)
        riga = fc.RigaACapo(destra, f)
        riga.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        riga.pulsante("Seleziona tutti", self.seleziona_tutti)
        riga.pulsante("Nessuno", self.seleziona_nessuno)
        self.b_miniatura = riga.pulsante("Miniatura", self.mostra_miniatura)
        riga2 = fc.RigaACapo(destra, f)
        riga2.grid(row=2, column=0, sticky="ew")
        self.b_scarica = riga2.pulsante("Scarica i selezionati", self.scarica_selezionati, grande=True)
        self.e_sel = fc.Etichetta(destra, "Nessuna ricerca ancora.", f)
        self.e_sel.grid(row=3, column=0, sticky="ew", pady=(2, 4))
        self.g_cerca = fc.Grafico(destra, f, pulsanti=False, nome_file="roman_ricerca")   # regola 22d
        self.g_cerca.grid(row=4, column=0, sticky="nsew")
        self.g_cerca.disegna(self._disegna_mappa)

    def scegli_gruppo(self, valore):
        self.imp.imposta("gruppo", valore)
        if M.GRUPPI_MAST.get(valore):
            self.v_fonte.set(FONTI[1])
            self.imp.imposta("fonte", FONTI[1])
            self.e_coord.configure(text=f"Programma {M.GRUPPI_MAST[valore]}: si cerca tutto il programma, "
                                        f"senza guardare la zona del cielo.")

    def programma_mast(self):
        """Il numero di programma scelto, solo se la fonte è MAST."""
        return M.GRUPPI_MAST.get(self.v_gruppo.get()) if self.v_fonte.get() == FONTI[1] else None

    def scegli_campo(self, valore):
        c = CAMPI_PRONTI.get(valore)
        if c:
            self.v_oggetto.set(f"{c[0]:.3f} {c[1]:+.3f}")
            self.centro = (c[0], c[1], valore)
            self.e_coord.configure(text=f"{valore}: RA {c[0]:.3f}°, Dec {c[1]:+.3f}°")
            if valore.startswith("Simulato"):
                self.v_fonte.set(FONTI[0])
            self.v_gruppo.set(list(M.GRUPPI_MAST)[0])

    def trova_coordinate(self, poi=None):
        testo = self.v_oggetto.get().strip()
        if not testo:
            self.f.messaggio("Coordinate", "Scrivi il nome di un oggetto (es. M 31, NGC 1316) oppure RA e Dec in gradi.")
            return
        c = M.leggi_coordinate(testo)
        if c:
            self.centro = (c[0], c[1], testo)
            self.e_coord.configure(text=f"RA {c[0]:.4f}°, Dec {c[1]:+.4f}°")
            if poi:
                poi()
            return
        self.stato(f"Cerco «{testo}» su NED…")

        def fatto(r):
            ra, dec, nome = r
            self.centro = (ra, dec, nome)
            self.e_coord.configure(text=f"{nome}: RA {ra:.4f}°, Dec {dec:+.4f}° (da NED)")
            self.stato(f"{nome}: RA {ra:.4f}°, Dec {dec:+.4f}°")
            if poi:
                poi()
        self.lavoro_cerca = fc.Lavoro(self.f, lambda avvisa, fermo: M.risolvi_nome(testo), al_termine=fatto,
                                      al_errore=self._al_errore, pulsanti=[self.b_trova, self.b_cerca])

    def _criteri(self):
        try:
            raggio = float(self.v_raggio.get().replace(",", "."))
        except ValueError:
            raggio = 0.3
        raggio = min(max(raggio, 0.01), 10.0)
        filtro = self.v_filtro.get()
        riv = self.v_riv.get()
        for k, v in (("raggio", self.v_raggio.get()), ("filtro", filtro), ("prodotti", self.v_prodotti.get()),
                     ("rivelatore", riv), ("massimo", self.v_massimo.get()), ("oggetto", self.v_oggetto.get())):
            self.imp[k] = v
        self.imp.salva()
        return {"raggio": raggio, "filtri": None if filtro == "Tutti" else [filtro],
                "livello": PRODOTTI.get(self.v_prodotti.get(), "L2"), "rivelatore": None if riv == "Tutti" else riv,
                "limite": int(self.v_massimo.get()), "una_esposizione": self.s_intera.get()}

    def cerca(self):
        if self.lavoro_cerca is not None and self.lavoro_cerca.attivo:
            return
        testo = self.v_oggetto.get().strip()
        programma = self.programma_mast()
        if programma:
            ra = dec = None
            nome = f"programma {programma}"
            self.centro = None
        else:
            c = M.leggi_coordinate(testo)
            if c is None or self.centro is None or (self.centro[0], self.centro[1]) != c:
                if c is None and (self.centro is None or self.centro[2] != testo):
                    self.trova_coordinate(poi=self.cerca)
                    return
                if c is not None:
                    self.centro = (c[0], c[1], testo)
            ra, dec, nome = self.centro
        cr = self._criteri()
        fonte = self.v_fonte.get()
        self.miniatura = None
        if fonte == FONTI[0]:
            if self.catalogo is None or len(self.catalogo) == 0:
                self.f.messaggio("Mancano le tabelle delle simulazioni",
                                 "Per cercare fra le simulazioni servono le tre tabelle «manifest» del Roman Research "
                                 "Nexus (hlwas_manifest.ecsv, gbtds_manifest.ecsv, hlwas_coadd_manifest.ecsv).\n\n"
                                 "Scaricale dal Nexus (references → roman_notebooks → notebooks → ccs_simulations, "
                                 "tasto destro → Download) e premi «Importa le tabelle».")
                return

            def lavoro(avvisa, fermo):
                idx, dist = self.catalogo.cerca(ra, dec, cr["raggio"], cr["filtri"], cr["livello"], cr["rivelatore"],
                                                cr["limite"], cr["una_esposizione"])
                return [self.catalogo.riga(i, dist) for i in idx]
        else:
            mast = M.Mast()
            if ra is not None and cr["raggio"] > M.MAST_RAGGIO_MAX:
                cr["raggio"] = M.MAST_RAGGIO_MAX
                self.scrivi("MAST accetta al massimo 30′ di raggio: uso 0,5°")

            def lavoro(avvisa, fermo):
                avvisa("Chiedo a MAST… (in questi giorni può volerci 1–2 minuti)")
                righe = mast.cerca(ra, dec, cr["raggio"], cr["filtri"], cr["livello"], cr["rivelatore"], cr["limite"],
                                   programma=programma)
                righe.sort(key=lambda r: (r["distanza"] if r["distanza"] is not None else 1e9, r["nome"]))
                if mast.ultimo_totale is not None and mast.ultimo_totale > len(righe):
                    avvisa(f"MAST ne ha {mast.ultimo_totale}: mostro i primi {len(righe)} "
                           f"(restringi con filtro, rivelatore o «Risultati al massimo»)")
                return righe

        def fatto(righe):
            self.mostra_risultati(righe)
            if not righe:
                self._suggerisci_campi()
            else:
                self.sugg_cerca.nascondi()

        def errore(testo):
            ultima = testo.strip().splitlines()[-1]
            if "MastNonAperto" in ultima or "MastLento" in ultima:
                messaggio = ultima.split(":", 1)[1].strip()
                lento = "MastLento" in ultima
                self.stato("MAST è sovraccarico: riprova tra qualche minuto" if lento else "MAST non mostra questi dati")
                self.sugg_cerca.mostra("MAST è molto lento in questi giorni: riprova tra poco, oppure cerca un "
                                       "programma con un filtro solo." if lento else messaggio)
                if not self.autotest:
                    self.f.messaggio("MAST" + (" è sovraccarico" if lento else ""), messaggio)
                return
            self._al_errore(testo)
        self.stato(f"Cerco: {nome}…" if programma else f"Cerco attorno a {nome} (raggio {cr['raggio']}°)…")
        self.lavoro_cerca = fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=errore,
                                      pulsanti=[self.b_cerca, self.b_trova])

    def _suggerisci_campi(self):
        if self.catalogo is None or self.v_fonte.get() != FONTI[0]:
            return
        campi = self.catalogo.campi()
        testo = "Niente qui. Le simulazioni coprono: " + "; ".join(
            f"{n.replace('Simulazione ', '')} RA {ra:.1f} Dec {dec:+.1f}" for n, ra, dec, r, k in campi[:2])
        self.sugg_cerca.mostra(testo + " (vedi «Campi pronti»).")

    def mostra_risultati(self, righe):
        self.risultati = righe
        t = self.tab_ris
        t.svuota()
        for k, r in enumerate(righe):
            dist = f"{r['distanza'] * 60:.1f}′" if r.get("distanza") is not None else ""
            t.albero.insert("", "end", iid=str(k), values=[r["nome"].replace(".asdf", ""), r["filtro"],
                                                           r["rivelatore"] or "-", r["livello"], dist,
                                                           r["data"].replace("T", " ")[:16],
                                                           f"{r['mb']:.0f}" if r.get("mb") else "?"])
        self.stato(f"{len(righe)} file trovati")
        self._selezione_cambiata()
        self.g_cerca.disegna(self._disegna_mappa)

    def righe_selezionate(self):
        return [self.risultati[int(i)] for i in self.tab_ris.albero.selection() if int(i) < len(self.risultati)]

    def seleziona_tutti(self):
        self.tab_ris.albero.selection_set(self.tab_ris.albero.get_children())

    def seleziona_nessuno(self):
        self.tab_ris.albero.selection_remove(self.tab_ris.albero.selection())

    def _selezione_cambiata(self):
        sel = self.righe_selezionate()
        if not self.risultati:
            self.e_sel.configure(text="Nessun risultato.")
        else:
            mb = sum(r.get("mb") or 0 for r in sel)
            self.e_sel.configure(text=f"{len(self.risultati)} trovati, {len(sel)} scelti (circa {mb / 1000:.1f} GB)")
        if self.miniatura is None:
            self.g_cerca.disegna(self._disegna_mappa)

    def _disegna_mappa(self, fig):
        ax = fig.add_subplot(111)
        if self.miniatura is not None:
            img, titolo = self.miniatura
            ax.imshow(img, origin="upper")
            ax.set_axis_off()
            ax.set_title(titolo, fontsize="small")
            return
        if not self.risultati:
            ax.text(0.5, 0.5, "Search results will be shown here on the sky", ha="center", va="center",
                    transform=ax.transAxes, color="#6b7280")
            ax.set_axis_off()
            return
        import numpy as np
        ra = np.array([r["ra"] for r in self.risultati])
        dec = np.array([r["dec"] for r in self.risultati])
        ra0, dec0 = (self.centro[0], self.centro[1]) if self.centro else (float(np.nanmean(ra)), float(np.nanmean(dec)))
        xi, eta = M.RA._proietta_tan(ra, dec, ra0, dec0)
        sel = set(int(i) for i in self.tab_ris.albero.selection())
        colori = ["#f59e0b" if k in sel else "#1d4ed8" for k in range(len(ra))]
        ax.scatter(-xi * 60, eta * 60, s=18, c=colori, alpha=0.7, linewidths=0)
        ax.plot([0], [0], marker="+", ms=14, color="#b91c1c", mew=2)
        ax.set_aspect("equal", adjustable="datalim")
        ax.set_xlabel("ΔRA·cos(Dec) (arcmin, east to the left)")
        ax.set_ylabel("ΔDec (arcmin)")
        ticks = ax.get_xticks()
        ax.set_xticks(ticks)
        ax.set_xticklabels([f"{-t:g}" for t in ticks])
        nome = self.centro[2] if self.centro else ""
        ax.set_title(f"{len(ra)} files around {nome} (orange = selected)", fontsize="small")

    def mostra_miniatura(self):
        sel = self.righe_selezionate()
        if not sel:
            self.f.messaggio("Miniatura", "Seleziona prima una riga della tabella.")
            return
        r = sel[0]
        url = M.url_miniatura(r) if (r.get("url") or r.get("mast")) else None
        if not url:
            self.f.messaggio("Miniatura", "Per questo file non c'è una miniatura.")
            return
        nome_cache = (r["uri"] + "_thumb.png") if r.get("mast") else Path(url).name
        cache = M.cartella_dati() / "miniature" / nome_cache

        def lavoro(avvisa, fermo):
            M.scarica(url, cache, fermo=fermo)
            import matplotlib.image as mpimg
            return mpimg.imread(str(cache))

        def fatto(img):
            self.miniatura = (img, f"{r['nome']} ({r['filtro']} {r['rivelatore']})")
            self.g_cerca.disegna(self._disegna_mappa)
            self.stato("Miniatura: " + Path(url).name)

        def errore(testo):
            self.miniatura = None
            self.stato("Miniatura non disponibile per questo file")
            self.scrivi(testo)
        self.stato("Scarico la miniatura…")
        self.lavoro_cerca = fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=errore, pulsanti=[self.b_miniatura])

    def importa_tabelle(self, silenzioso=False):
        copiati = M.importa_manifesti(destinazione=self.cartella_cataloghi, log=self.scrivi)
        if copiati:
            self.stato(f"Tabelle importate: {', '.join(copiati)}")
        elif not silenzioso:
            scelti = self.f.scegli_file("Scegli le tabelle delle simulazioni (manifest .ecsv)",
                                        str(Path.home() / "Scaricati"), [("Tabelle ECSV", "*.ecsv")], multipli=True)
            for p in scelti or []:
                if Path(p).name in M.MANIFESTI:
                    self.cartella_cataloghi.mkdir(parents=True, exist_ok=True)
                    import shutil
                    shutil.copy2(p, self.cartella_cataloghi / Path(p).name)
                    copiati.append(Path(p).name)
        self.carica_catalogo()

    def carica_catalogo(self, al_termine=None):
        def lavoro(avvisa, fermo):
            avvisa("Leggo le tabelle delle simulazioni…")
            return M.Catalogo.carica(self.cartella_cataloghi, log=avvisa)

        def fatto(cat):
            self.catalogo = cat
            mancano = M.manifesti_mancanti(self.cartella_cataloghi)
            testo = (f"{len(cat):,} file simulati".replace(",", ".") + " pronti per la ricerca."
                     if len(cat) else "Nessuna tabella ancora.")
            if mancano:
                testo += " Mancano: " + ", ".join(mancano) + " (dal Roman Research Nexus)."
            self.e_cataloghi.configure(text=testo)
            self.stato(testo)
            if al_termine:
                al_termine()
        self.lavoro_cerca = fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=self._al_errore)

    def token_mast(self):
        t = M.leggi_token()
        stato = "C'è già un token salvato." if t else "Non c'è ancora un token."
        if not self.f.domanda("Token MAST",
                              f"{stato}\n\nIl token si crea su https://auth.mast.stsci.edu/token (account MyST "
                              f"gratuito). Va trattato come una password: non incollarlo in chat o in email.\n\n"
                              f"Vuoi incollarne uno nuovo?", si="Incolla", no="Annulla"):
            return
        w = tk.Toplevel(self.f.radice)
        w.title("Token MAST")
        w.transient(self.f.radice)
        cornice = ttk.Frame(w, padding=16)
        cornice.pack(fill="both", expand=True)
        fc.Etichetta(cornice, "Incolla il token (non si vede) e premi Salva.", self.f).pack(fill="x")
        var = tk.StringVar(w)
        campo = ttk.Entry(cornice, textvariable=var, show="•", width=40, font="TkDefaultFont")
        campo.pack(fill="x", pady=8)
        campo.focus_set()

        def salva():
            if var.get().strip():
                p = M.salva_token(var.get())
                self.stato(f"Token salvato in {p.name} (leggibile solo da te)")
            w.destroy()
        riga = ttk.Frame(cornice)
        riga.pack(fill="x")
        ttk.Button(riga, text="Salva", command=salva, style="Grande.TButton").pack(side="right")
        ttk.Button(riga, text="Annulla", command=w.destroy).pack(side="right", padx=8)
        w.bind("<Return>", lambda e: salva())

    # ================================================================== scheda «Scarica»
    def _scheda_scarica(self):
        f = self.f
        cornice = self.schede.aggiungi("Scarica")
        pan = fc.PannelloDiviso(cornice, f)
        pan.pack(fill="both", expand=True)
        col = fc.ColonnaScorrevole(pan, f)
        destra = ttk.Frame(pan, padding=(8, 8, 8, 4))
        pan.metti(col, destra)
        i = col.interno
        col.aggiungi(ttk.Label(i, text="Cartella dei file", style="Titolo.TLabel"))
        self.e_cartella = fc.Etichetta(i, str(self.cartella), f)
        col.aggiungi(self.e_cartella)
        rp = fc.RigaPulsanti(i, f)
        rp.pulsante("Cambia…", self.cambia_cartella)
        rp.pulsante("Apri", self.apri_cartella)
        col.aggiungi(rp)
        col.aggiungi(fc.Etichetta(i, "Ogni file di un rivelatore pesa circa 205 MB, un mosaico circa 500 MB. "
                                     "Un file interrotto riparte da dove si era fermato.", f, style="Piccolo.TLabel"))
        rp2 = fc.RigaPulsanti(i, f)
        self.b_ferma = rp2.pulsante("Ferma", self.ferma_scarico)
        self.b_riprendi = rp2.pulsante("Riprendi", self.avvia_scarico)
        col.aggiungi(rp2)
        rp3 = fc.RigaPulsanti(i, f)
        rp3.pulsante("Togli i finiti", self.togli_finiti)
        rp3.pulsante("Svuota", self.svuota_coda)
        col.aggiungi(rp3)
        destra.columnconfigure(0, weight=1)
        destra.rowconfigure(0, weight=1)
        self.tab_coda = fc.Tabella(destra, [("nome", "File", "r0034201010001005007_0003_wfi15_f129_cal.asdf"),
                                            ("mb", "MB", "385.0"), ("stato", "Stato", "scaricato 100 % (12 MB/s)")],
                                   f, altezza=10)
        self.tab_coda.configure(width=200, height=120)
        self.tab_coda.grid_propagate(False)
        self.tab_coda.grid(row=0, column=0, sticky="nsew")
        self.e_scarico = fc.Etichetta(destra, "Coda vuota.", f)
        self.e_scarico.grid(row=1, column=0, sticky="ew", pady=(6, 0))

    def cambia_cartella(self):
        c = self.f.scegli_cartella("Cartella per i file Roman", str(self.cartella))
        if c:
            self.imp.imposta("cartella", c)
            self.e_cartella.configure(text=c)
            self.aggiorna_file()

    def apri_cartella(self):
        self.cartella.mkdir(parents=True, exist_ok=True)
        if not self.autotest:
            fc.apri_con_sistema(self.cartella)

    def scarica_selezionati(self):
        sel = self.righe_selezionate()
        if not sel:
            self.f.messaggio("Scarica", "Seleziona prima i file nella tabella (clic, Ctrl+clic, Maiusc+clic, "
                                        "oppure «Seleziona tutti»).")
            return
        gia = {q["riga"]["nome"] for q in self.coda}
        nuovi = [r for r in sel if r["nome"] not in gia]
        gb = sum(r.get("mb") or 0 for r in nuovi) / 1000
        if gb > 2 and not self.f.domanda("Tanti dati", f"Stai per scaricare {len(nuovi)} file, circa {gb:.1f} GB. "
                                                         f"Vuoi continuare?"):
            return
        for r in nuovi:
            sotto = "mast" if r.get("mast") else "simulazioni"
            q = {"riga": r, "stato": "in attesa", "percorso": self.cartella / sotto / r["nome"]}
            if q["percorso"].exists():
                q["stato"] = "già scaricato"
            self.coda.append(q)
        self._aggiorna_coda()
        self.schede.select(1)
        self.avvia_scarico()

    def _aggiorna_coda(self):
        t = self.tab_coda
        t.svuota()
        for k, q in enumerate(self.coda):
            mb = q.get("mb_veri") or q["riga"].get("mb")
            t.albero.insert("", "end", iid=str(k), values=[q["riga"]["nome"], f"{mb:.1f}" if mb else "?", q["stato"]])
        finiti = sum(q["stato"] in ("scaricato", "già scaricato") for q in self.coda)
        self.e_scarico.configure(text=f"{len(self.coda)} file in coda, {finiti} pronti in {self.cartella}.")

    def _stato_coda(self, k, testo):
        if k < len(self.coda):
            self.coda[k]["stato"] = testo
            try:
                self.tab_coda.albero.set(str(k), "stato", testo)
            except tk.TclError:
                pass

    def avvia_scarico(self):
        if self.lavoro_scarico is not None and self.lavoro_scarico.attivo:
            return
        da_fare = [k for k, q in enumerate(self.coda) if q["stato"] not in ("scaricato", "già scaricato")]
        if not da_fare:
            return
        mast = M.Mast()

        def lavoro(avvisa, fermo):
            fatti = 0
            for k in da_fare:
                if fermo.is_set():
                    break
                q = self.coda[k]
                r = q["riga"]
                try:
                    intest = {}
                    url = r.get("url")
                    if r.get("mast"):
                        avvisa(("stato", k, "chiedo a MAST l'elenco dei file…", None))
                        nome, mb_veri = mast.scegli_file(r, con_dimensione=True)
                        q["percorso"] = q["percorso"].with_name(nome)
                        url = mast.url_prodotto(nome)
                        if mb_veri:
                            avvisa(("stato", k, "inizio…", mb_veri))
                    t0 = [time.time(), 0]

                    def progresso(f_, tot, k=k):
                        dt = max(time.time() - t0[0], 0.1)
                        vel = (f_ - t0[1]) / dt / 1e6 if t0[1] else 0
                        t0[0], t0[1] = time.time(), f_
                        pct = f"{100 * f_ / tot:.0f} %" if tot else f"{f_ / 1e6:.0f} MB"
                        avvisa(("stato", k, f"scarico {pct}" + (f" ({vel:.1f} MB/s)" if vel else ""), (tot or 0) / 1e6))
                    avvisa(("stato", k, "inizio…", None))
                    M.scarica(url, q["percorso"], progresso=progresso, fermo=fermo, intestazioni=intest)
                    avvisa(("stato", k, "scaricato", q["percorso"].stat().st_size / 1e6))
                    fatti += 1
                except InterruptedError:
                    avvisa(("stato", k, "fermato (riprende da qui)", None))
                    break
                except Exception as e:
                    avvisa(("stato", k, f"errore: {type(e).__name__}", None))
                    avvisa(("log", f"{r['nome']}: {type(e).__name__}: {e}"))
            return fatti

        def messaggio(v):
            if isinstance(v, tuple) and v[0] == "stato":
                _, k, testo, mb = v
                if mb:
                    self.coda[k]["mb_veri"] = mb
                    try:
                        self.tab_coda.albero.set(str(k), "mb", f"{mb:.1f}")
                    except tk.TclError:
                        pass
                self._stato_coda(k, testo)
                self.f.stato(f"{self.coda[k]['riga']['nome'][:60]}: {testo}")
            elif isinstance(v, tuple) and v[0] == "log":
                self.scrivi(v[1])
            else:
                self.stato(v)

        def fatto(n):
            self._aggiorna_coda()
            self.stato(f"Scaricati {n} file")
            self.aggiorna_file()
        self.lavoro_scarico = fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=self._al_errore,
                                        al_messaggio=messaggio, pulsanti=[self.b_riprendi])

    def ferma_scarico(self):
        if self.lavoro_scarico is not None and self.lavoro_scarico.attivo:
            self.lavoro_scarico.ferma()
            self.stato("Fermo lo scarico…")

    def togli_finiti(self):
        if self.lavoro_scarico is not None and self.lavoro_scarico.attivo:
            return
        self.coda = [q for q in self.coda if q["stato"] not in ("scaricato", "già scaricato")]
        self._aggiorna_coda()

    def svuota_coda(self):
        if self.lavoro_scarico is not None and self.lavoro_scarico.attivo:
            self.f.messaggio("Svuota", "Prima ferma lo scarico.")
            return
        self.coda = []
        self._aggiorna_coda()

    # ================================================================== scheda «Analizza»
    def _scheda_analizza(self):
        f = self.f
        cornice = self.schede.aggiungi("Analizza")
        pan = fc.PannelloDiviso(cornice, f)
        pan.pack(fill="both", expand=True)
        col = fc.ColonnaScorrevole(pan, f)
        destra = ttk.Frame(pan, padding=(8, 8, 8, 4))
        pan.metti(col, destra)
        i = col.interno
        intro = fc.Etichetta(i, "Scegli un file .asdf nella scheda «File» (quelli scaricati e quelli della "
                                "cartella), poi un'analisi.", f)
        col.aggiungi(intro)
        f.nascondi_da_scala(intro)
        rp = fc.RigaPulsanti(i, f)
        rp.pulsante("Aggiorna elenco", self.aggiorna_file)
        rp.pulsante("Apri un file…", self.apri_file)
        col.aggiungi(rp)
        for coppia in ((("Anteprima", self.anteprima), ("Sorgenti", self.sorgenti)),
                       (("Mosaico", self.mosaico_esposizione), ("Salva risultati", self.salva_risultati)),
                       (("Converti in FITS", self.converti), ("AutoAstroPipe", self.apri_aap))):
            r = fc.RigaPulsanti(i, f)
            for testo, comando in coppia:
                b = r.pulsante(testo, comando, grande=testo in ("Anteprima", "Sorgenti"))
                setattr(self, "b_" + testo.split()[0].lower(), b)
            col.aggiungi(r)
        self.v_soglia = tk.StringVar(f.radice, value="5")
        col.aggiungi(fc.RigaCampo(i, "Soglia delle sorgenti (volte il rumore)", self.v_soglia, caratteri=4, finestra=f))
        self.e_file = fc.Etichetta(i, "Nessun file aperto.", f, style="Piccolo.TLabel")
        col.aggiungi(self.e_file)
        destra.columnconfigure(0, weight=1)
        destra.rowconfigure(0, weight=1)
        self.sch_an = fc.Schede(destra, f)
        self.sch_an.grid(row=0, column=0, sticky="nsew")
        c = self.sch_an.aggiungi("File")
        c.columnconfigure(0, weight=1)
        c.rowconfigure(0, weight=1)
        self.tab_file = fc.Tabella(c, [("nome", "File", "r0034201010001005007_0003_wfi15_f129_cal.asdf"),
                                       ("filtro", "Filtro", "F129"), ("riv", "Rivelatore", "WFI15"),
                                       ("liv", "Liv.", "L2"), ("data", "Data", "2027-07-13 12:59"),
                                       ("mb", "MB", "385")], f, altezza=10)
        self.tab_file.configure(width=200, height=120)
        self.tab_file.grid_propagate(False)
        self.tab_file.albero.configure(selectmode="extended")
        self.tab_file.albero.bind("<Double-1>", lambda e: self.anteprima(), add="+")
        self.tab_file.grid(row=0, column=0, sticky="nsew")
        self.g_img = fc.Grafico(self.sch_an.aggiungi("Immagine"), f, nome_file="roman_immagine")
        self.g_img.pack(fill="both", expand=True)
        self.g_img.disegna(lambda fig: self._vuoto(fig, "Choose a file and press «Anteprima»"))
        self.g_mag = fc.Grafico(self.sch_an.aggiungi("Magnitudini"), f, nome_file="roman_magnitudini")
        self.g_mag.pack(fill="both", expand=True)
        self.g_mag.disegna(lambda fig: self._vuoto(fig, "Press «Sorgenti» to measure the sources"))
        self.g_mos = fc.Grafico(self.sch_an.aggiungi("Mosaico"), f, nome_file="roman_mosaico")
        self.g_mos.pack(fill="both", expand=True)
        self.g_mos.disegna(lambda fig: self._vuoto(fig, "Press «Mosaico» to place the detectors of an exposure on the sky"))
        c = self.sch_an.aggiungi("Dati")
        self.testo = tk.Text(c, wrap="word", font="TkDefaultFont", width=1, height=1, state="disabled",
                             relief="flat", padx=10, pady=8)                   # regola 23b
        sb = ttk.Scrollbar(c, orient="vertical", command=self.testo.yview)
        self.testo.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.testo.pack(side="left", fill="both", expand=True)

    @staticmethod
    def _vuoto(fig, testo):
        ax = fig.add_subplot(111)
        ax.text(0.5, 0.5, testo, ha="center", va="center", transform=ax.transAxes, color="#6b7280")
        ax.set_axis_off()

    def _scrivi_dati(self, testo):
        self.testo.configure(state="normal")
        self.testo.delete("1.0", "end")
        self.testo.insert("1.0", testo)
        self.testo.configure(state="disabled")

    def aggiorna_file(self, al_termine=None):
        cartella = self.cartella
        extra = [Path(p) for p in self.imp.get("file_aperti", []) if Path(p).exists()]

        def lavoro(avvisa, fermo):
            visti = {}
            for p in M.elenca_asdf(cartella) + extra:
                visti[str(p)] = M.descrivi_file(p)
            return list(visti.values())

        def fatto(righe):
            self.file_locali = righe
            t = self.tab_file
            t.svuota()
            for k, d in enumerate(righe):
                t.albero.insert("", "end", iid=str(k), values=[d["nome"], d["filtro"], d["rivelatore"] or "-",
                                                               d["livello"] + ("" if d["adatto"] else " (no)"),
                                                               d["data"].replace("T", " ")[:16], f"{d['mb']:.0f}"])
            if righe and not t.albero.selection():
                t.albero.selection_set("0")
            if al_termine:
                al_termine()
        fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=self._al_errore)

    def apri_file(self):
        scelti = self.f.scegli_file("Scegli file Roman (.asdf)", str(self.cartella), [("Roman ASDF", "*.asdf")],
                                    multipli=True)
        if scelti:
            aperti = list(dict.fromkeys(self.imp.get("file_aperti", []) + list(scelti)))[-50:]
            self.imp.imposta("file_aperti", aperti)
            self.aggiorna_file()

    def file_selezionati(self):
        uscita = []
        for i in self.tab_file.albero.selection():
            k = int(i)
            if k < len(self.file_locali):
                uscita.append(self.file_locali[k])
        return uscita

    def _file_scelto(self):
        sel = self.file_selezionati()
        if not sel:
            self.f.messaggio("Analisi", "Scegli prima un file nella scheda «File».")
            return None
        d = sel[0]
        if not d["adatto"]:
            self.f.messaggio("Analisi", f"{d['nome']} non è un'immagine adatta: "
                                        f"{d.get('errore') or 'rampe grezze (_uncal) o spettri; usa i file _cal o _coadd'}.")
            return None
        return Path(d["percorso"])

    def _pulsanti_analisi(self):
        return [self.b_anteprima, self.b_sorgenti, self.b_mosaico, self.b_salva, self.b_converti, self.b_autoastropipe]

    def anteprima(self, al_termine=None):
        if self._occupato():
            return
        p = self._file_scelto()
        if p is None:
            return

        def lavoro(avvisa, fermo):
            avvisa(f"Apro {p.name}…")
            return M.Analisi(p, log=self.scrivi)

        def fatto(an):
            self.analisi = an
            self.g_img.disegna(lambda fig: M.disegna_anteprima(fig, an))
            self.sch_an.select(1)
            self._riassunto()
            self.stato(f"{an.info['filtro']} {an.info['rivelatore']} {an.info['livello']}: {p.name}")
            if al_termine:
                al_termine()
        self.lavoro = fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=self._al_errore,
                                pulsanti=self._pulsanti_analisi())

    def sorgenti(self, al_termine=None):
        if self._occupato():
            return
        p = self._file_scelto()
        if p is None:
            return
        try:
            soglia = max(2.0, float(self.v_soglia.get().replace(",", ".")))
        except ValueError:
            soglia = 5.0
        an = self.analisi if self.analisi is not None and self.analisi.percorso == p else None

        def lavoro(avvisa, fermo):
            a = an or M.Analisi(p, log=self.scrivi)
            a.trova_sorgenti(soglia=soglia, fermo=fermo, avvisa=avvisa)
            return a

        def fatto(a):
            self.analisi = a
            self.g_img.disegna(lambda fig: M.disegna_anteprima(fig, a))
            self.g_mag.disegna(lambda fig: M.disegna_magnitudini(fig, a))
            self.sch_an.select(2)
            self._riassunto()
            self.stato(f"{len(a.sorgenti)} sorgenti in {p.name}")
            if al_termine:
                al_termine()
        self.lavoro = fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=self._al_errore,
                                pulsanti=self._pulsanti_analisi())

    def _riassunto(self):
        a = self.analisi
        if a is None:
            return
        i = a.info
        st = a.statistiche()
        righe = [f"File: {a.percorso.name}",
                 f"Filtro {i['filtro']} ({i['lambda_um'] or '?'} micron), rivelatore {i['rivelatore'] or '-'}, "
                 f"livello {i['livello']}",
                 f"Esposizione {i['esposizione']:.1f} s, inizio {i['inizio']}",
                 f"Immagine {i['forma'][1]} × {i['forma'][0]} pixel, validi {st['validi'] * 100:.2f} %",
                 f"Unità {a.unita_originale}; fattore per MJy/sr {a.fattore_mjysr}; area del pixel {a.area_pixel} sr",
                 f"Cielo (mediana) {st['mediana']:.4g}, rumore {st['rumore']:.3g} {a.unita_originale}",
                 f"Coordinate: {a.wcs_descr}",
                 f"Scala del pixel {M.scala_pixel_arcsec(a.wcs):.4f}″" if a.wcs is not None else "",
                 f"Lettore: {i['lettore']}"]
        if a.sorgenti is not None:
            import numpy as np
            m = [q["mag_ab"] for q in a.sorgenti if q.get("mag_ab") is not None]
            righe.append("")
            righe.append(f"Sorgenti: {len(a.sorgenti)} sopra {self.v_soglia.get()} volte il rumore")
            righe.append(f"Apertura {a.raggio_arcsec:.2f}″ = {a.raggio_px:.1f} pixel; rumore dell'immagine lisciata "
                         f"misurato = {a.correlazione:.1f} volte quello di pixel indipendenti"
                         + (" (rumore correlato del mosaico o fondo di stelle non risolte)" if a.correlazione > 1.3 else ""))
            if m:
                e = [q["mag_err"] for q in a.sorgenti if q.get("mag_ab") is not None]
                lim = M.limite_5sigma(m, e)
                righe.append(f"Magnitudini AB {i['filtro']}: dalla {min(m):.2f} alla {max(m):.2f}, mediana "
                             f"{float(np.median(m)):.2f}" + (f"; limite a 5 sigma circa {lim:.2f}" if lim else ""))
            if len(a.sorgenti) >= 150000:
                righe.append("(campo affollato: tenute le 150 000 sorgenti più brillanti)")
            righe.append("Attenzione: con il lettore interno le coordinate vengono dal contorno del campo "
                         "(errore di qualche pixel ai bordi). Nelle simulazioni GBTDS il WCS può essere spostato "
                         "fino a qualche decina di secondi d'arco (problema noto della simulazione).")
        self._scrivi_dati("\n".join(r for r in righe if r is not None))
        self.e_file.configure(text=f"Aperto: {a.percorso.name}")

    def mosaico_esposizione(self, al_termine=None):
        if self._occupato():
            return
        sel = [d for d in self.file_selezionati() if d["adatto"]]
        if not sel:
            self.f.messaggio("Mosaico", "Scegli un file (o più file) nella scheda «File».")
            return
        import re
        if len(sel) == 1:
            m = re.match(r"(r\d+_\d{4})_wfi\d\d_(f\d{3})", sel[0]["nome"])
            if m:
                sel = [d for d in self.file_locali if d["adatto"] and d["nome"].startswith(m.group(1) + "_wfi")
                       and m.group(2) in d["nome"]]
        percorsi = [Path(d["percorso"]) for d in sel][:18]

        def lavoro(avvisa, fermo):
            pezzi = []
            for k, p in enumerate(percorsi):
                if fermo.is_set():
                    break
                avvisa(f"Mosaico: rivelatore {k + 1} di {len(percorsi)}")
                pezzi.append(M.Leggera(p))
            return pezzi

        def fatto(pezzi):
            self.mosaico = pezzi
            self.g_mos.disegna(lambda fig: M.disegna_mosaico(fig, pezzi))
            self.sch_an.select(3)
            self.stato(f"Mosaico di {len(pezzi)} rivelatori" + ("" if len(pezzi) == 18 else
                                                                  " (scarica tutti i 18 per l'esposizione intera)"))
            if al_termine:
                al_termine()
        self.lavoro = fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=self._al_errore,
                                pulsanti=self._pulsanti_analisi())

    def salva_risultati(self, al_termine=None):
        if self._occupato():
            return
        a, mos = self.analisi, self.mosaico
        if a is None and not mos:
            self.f.messaggio("Salva risultati", "Prima fai un'anteprima, le sorgenti o un mosaico.")
            return
        nome = a.percorso.stem if a is not None else mos[0].percorso.stem
        cartella = self.cartella / "risultati" / f"{time.strftime('%Y-%m-%d_%H%M')}_{nome[:40]}"
        riassunto = self.testo.get("1.0", "end")          # Tk solo nel thread principale

        def lavoro(avvisa, fermo):
            cartella.mkdir(parents=True, exist_ok=True)
            fatti = []
            if a is not None:
                fatti.append(M.salva_figura(lambda fig: M.disegna_anteprima(fig, a), cartella / "image.png", 11, 10))
                if a.sorgenti is not None:
                    fatti.append(a.salva_sorgenti(cartella / "sources.csv"))
                    fatti.append(M.salva_figura(lambda fig: M.disegna_magnitudini(fig, a), cartella / "magnitudes.png"))
            if mos:
                fatti.append(M.salva_figura(lambda fig: M.disegna_mosaico(fig, mos), cartella / "mosaic.png", 11, 10))
            (cartella / "summary.txt").write_text(riassunto, encoding="utf-8")
            fatti.append(cartella / "summary.txt")
            return fatti

        def fatto(fatti):
            self.ultima_cartella_risultati = cartella
            self.stato(f"Salvati {len(fatti)} file in risultati/{cartella.name}")
            if not self.autotest:
                if self.f.domanda("Risultati salvati", f"Salvati {len(fatti)} file in\n{cartella}\n\nAprire la cartella?"):
                    fc.apri_con_sistema(cartella)
            if al_termine:
                al_termine()
        self.lavoro = fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=self._al_errore,
                                pulsanti=self._pulsanti_analisi())

    def converti(self, apri_aap=False, al_termine=None):
        if self._occupato():
            return
        sel = [Path(d["percorso"]) for d in self.file_selezionati() if d["adatto"]]
        if not sel:
            self.f.messaggio("Converti in FITS", "Scegli uno o più file nella scheda «File».")
            return
        cartella = self.cartella / "fits_per_autoastropipe"

        def lavoro(avvisa, fermo):
            fatti = []
            for k, p in enumerate(sel):
                if fermo.is_set():
                    break
                avvisa(f"Converto {k + 1} di {len(sel)}: {p.name}")
                dest, ok, descr = M.converti_fits(p, cartella, log=self.scrivi)
                self.scrivi(f"{p.name} -> {dest.name} ({'pixel identici' if ok else 'CONTROLLO NON RIUSCITO'}; {descr})")
                fatti.append((dest, ok))
            return fatti

        def fatto(fatti):
            buoni = sum(ok for _, ok in fatti)
            self.stato(f"{buoni} file FITS in fits_per_autoastropipe")
            if apri_aap and not self.autotest:
                prog = M.trova_autoastropipe()
                if prog:
                    fc.avvia_esterno([str(prog)])
                    self.f.messaggio("AutoAstroPipe", f"Ho aperto AutoAstroPipe. In «1. Cartella e file» scegli:\n{cartella}")
                else:
                    self.f.messaggio("AutoAstroPipe", f"AutoAstroPipe non è installato in ~/.local/bin. I file FITS sono in:\n{cartella}")
            elif not self.autotest:
                self.f.messaggio("Converti in FITS", f"{buoni} file FITS in\n{cartella}\n\nSi aprono anche con "
                                                     f"AutoAstroPipe, FITS Lab o DS9.")
            if al_termine:
                al_termine()
        self.lavoro = fc.Lavoro(self.f, lavoro, al_termine=fatto, al_errore=self._al_errore,
                                pulsanti=self._pulsanti_analisi())

    def apri_aap(self):
        self.converti(apri_aap=True)

    # ================================================================== scheda «Registro»
    def _scheda_registro(self):
        c = self.schede.aggiungi("Registro")
        self.registro = fc.Registro(c, self.f)
        self.registro.pack(fill="both", expand=True, padx=8, pady=8)
        self.scrivi(f"{NOME} {VERSIONE} – {fc.FIRMA}")

    # ================================================================== avvio
    def _avvio(self):
        if self._avviato:
            return
        self._avviato = True
        if not self.autotest:
            try:
                M.importa_manifesti(destinazione=self.cartella_cataloghi, log=self.scrivi)
            except Exception as e:
                self.scrivi(f"importazione delle tabelle: {e}")
        self.carica_catalogo()
        self.aggiorna_file()
        self.e_cartella.configure(text=str(self.cartella))
        if M.leggi_token():
            self.scrivi("Token MAST presente.")

    def avvia(self):
        self.f.avvia()


# =========================================================================== autotest
def autotest(scala=None):
    print(f"=== AUTOTEST {NOME} {VERSIONE} – {time.strftime('%d/%m/%Y %H:%M:%S')}")
    import numpy as np
    import matplotlib
    print(f"Python {sys.version.split()[0]}, numpy {np.__version__}, matplotlib {matplotlib.__version__}")
    esiti = []
    temp = Path(tempfile.mkdtemp(prefix="romanpipe_autotest_"))
    print("--- 1. Calcoli (dati sintetici, server locali)")
    ok, n = M.autotest_motore(temp / "motore")
    esiti.append(("calcoli su dati sintetici", ok == n, f"{ok}/{n}"))
    try:
        from astropy.io import fits
        with fits.open(next((temp / "motore" / "fits").glob("*.fits"))) as h:
            buono = h["SCI"].data.shape == (512, 512) and h[0].header["FILTER"] == "F158"
            from astropy.wcs import WCS
            w = WCS(h["SCI"].header)
            ra, dec = w.wcs_pix2world([[255.5, 255.5]], 0)[0]
            buono = buono and abs(ra - 10.0) < 1e-3 and abs(dec + 40.0) < 1e-3
        esiti.append(("FITS letto da astropy (WCS compreso)", buono, ""))
    except ImportError:
        print("  (astropy non c'è: salto la rilettura con astropy)")
    # dati veri sul PC (facoltativi)
    veri = sorted((Path.home() / "Claude" / "Astropy" / "prove_roman").glob("*_cal.asdf"))
    if veri:
        t0 = time.time()
        a = M.Analisi(veri[0])
        s = a.trova_sorgenti()
        m = [q["mag_ab"] for q in s if q.get("mag_ab")]
        esiti.append(("file simulato vero: sorgenti e magnitudini", len(s) > 1000 and len(m) > 1000 and
                      12 < float(np.median(m)) < 28 and abs(M.scala_pixel_arcsec(a.wcs) - 0.11) < 0.005,
                      f"{veri[0].name[:30]}…: {len(s)} sorgenti, mediana {float(np.median(m)):.2f} mag, "
                      f"{time.time() - t0:.1f} s"))
    cat_veri = M.cartella_cataloghi()
    if not M.manifesti_mancanti(cat_veri):
        t0 = time.time()
        c = M.Catalogo.carica(cat_veri)
        idx, _ = c.cerca(267.807, -29.237, 0.3, livello="L2", limite=50)
        esiti.append(("tabelle vere delle simulazioni", len(c) > 300000 and len(idx) == 50,
                      f"{len(c)} file, ricerca 50/50 in {time.time() - t0:.1f} s"))
    print("--- 2. Finestra")
    cat_prova = temp / "motore" / "cataloghi"
    p = Programma(autotest=True, scala=scala, cartella_dati=temp / "motore", cartella_cataloghi=cat_prova)
    r = p.f.radice
    r.deiconify()
    p._avvio()

    def attendi(condizione, secondi, nome):
        fine = time.time() + secondi
        while time.time() < fine:
            r.update()
            if condizione():
                return True
            time.sleep(0.03)
        print(f"  NO   tempo scaduto: {nome}")
        return False

    def libero(attr):
        return lambda: getattr(p, attr) is None or not getattr(p, attr).attivo

    attendi(lambda: p.catalogo is not None and p.file_locali, 60, "avvio")
    esiti.append(("tabelle e file all'avvio", p.catalogo is not None and len(p.catalogo) == 6 and len(p.file_locali) >= 1,
                  f"{len(p.catalogo or [])} righe, {len(p.file_locali)} file"))
    # ricerca fra le simulazioni
    p.v_oggetto.set("10 -40")
    p.v_raggio.set("0.2")
    p.v_filtro.set("F158")
    p.cerca()
    fc.aspetta(r, 0.3)
    attendi(libero("lavoro_cerca"), 30, "ricerca")
    esiti.append(("ricerca fra le simulazioni", len(p.risultati) == 4, f"{len(p.risultati)} file (attesi 4)"))
    p.seleziona_tutti()
    fc.aspetta(r, 0.5)
    esiti.append(("selezione", len(p.righe_selezionate()) == 4, ""))
    # MAST (server finto che si comporta come quello vero del 9/12/2026)
    srv, base = M._server_prova(temp / "motore")
    try:
        vecchio_init = M.Mast.__init__

        def init_prova(self, *a, **k):
            k["base"] = base + "search/{m}/api/v0.1/{servizio}"
            vecchio_init(self, *a, **k)
        M.Mast.__init__ = init_prova
        n_err = len(p.errori)
        p.scegli_gruppo("F · NGC 1316, Fornax A (1060)")
        p.v_gruppo.set("F · NGC 1316, Fornax A (1060)")
        p.v_filtro.set("Tutti")
        p.v_prodotti.set("Rivelatori (livello 2)")
        p.cerca()
        fc.aspetta(r, 0.3)
        attendi(libero("lavoro_cerca"), 30, "MAST")
        cond = {k_: v_ for c_ in srv.richieste[-1]["corpo"].get("conditions", []) for k_, v_ in c_.items()} if srv.richieste else {}
        esiti.append(("MAST: ricerca del programma 1060 (dati veri, formato del sito)",
                      p.v_fonte.get() == FONTI[1] and len(p.risultati) == 2 and all(x.get("mast") for x in p.risultati)
                      and cond.get("program") == "1060" and cond.get("program_category") == "COM"
                      and srv.richieste[-1]["accept"] is None and len(p.errori) == n_err,
                      f"{len(p.risultati)} righe, condizioni {cond}"))
        for nome_ in [x["nome"] for x in p.risultati]:
            M.MAST_FILE_PROVA[nome_ + "_cal.asdf"] = "r0099901001001001001_0001_wfi07_f158_cal.asdf"
        p.tab_ris.albero.selection_set("0")
        p.scarica_selezionati()
        fc.aspetta(r, 0.3)
        attendi(libero("lavoro_scarico"), 60, "scarico da MAST")
        dest = temp / "motore" / "mast" / (p.risultati[0]["nome"] + "_cal.asdf")
        esiti.append(("MAST: scarico del file _cal.asdf (retrieve_product)", dest.exists()
                      and p.coda[-1]["stato"] == "scaricato" and abs((p.coda[-1].get("mb_veri") or 0) - 214.4) < 300,
                      p.coda[-1]["stato"] if p.coda else "coda vuota"))
        p.mostra_miniatura()
        fc.aspetta(r, 0.3)
        attendi(libero("lavoro_cerca"), 30, "miniatura MAST")
        esiti.append(("MAST: indirizzo della miniatura", any("_thumb.png" in x["percorso"] for x in srv.richieste),
                      ""))
        M.GRUPPI_MAST["prova sovraccarico"] = "500"
        p.v_gruppo.set("prova sovraccarico")
        n_err = len(p.errori)
        p.cerca()
        fc.aspetta(r, 0.3)
        attendi(libero("lavoro_cerca"), 30, "MAST sovraccarico")
        esiti.append(("MAST sovraccarico: avviso chiaro, nessun errore", len(p.errori) == n_err and
                      "sovraccarico" in p.f.barra.var_stato.get(), p.f.barra.var_stato.get()))
        del M.GRUPPI_MAST["prova sovraccarico"]
        M.Mast.__init__ = vecchio_init
        p.v_gruppo.set(list(M.GRUPPI_MAST)[0])
        p.v_fonte.set(FONTI[0])
        p.coda = []
        p._aggiorna_coda()
        # scarico dal server locale
        p.risultati = [{"nome": "r0099901001001001001_0001_wfi07_f158_cal.asdf", "filtro": "F158", "rivelatore": "WFI07",
                        "livello": "L2", "ra": 10.0, "dec": -40.0, "data": "", "mb": 1.0, "distanza": 0.0,
                        "url": base + "r0099901001001001001_0001_wfi07_f158_cal.asdf"}]
        p.mostra_risultati(p.risultati)
        p.seleziona_tutti()
        p.scarica_selezionati()
        fc.aspetta(r, 0.3)
        attendi(libero("lavoro_scarico"), 60, "scarico")
        dest = temp / "motore" / "simulazioni" / "r0099901001001001001_0001_wfi07_f158_cal.asdf"
        esiti.append(("scarico in coda", dest.exists() and p.coda and p.coda[0]["stato"] == "scaricato",
                      p.coda[0]["stato"] if p.coda else "coda vuota"))
    finally:
        srv.shutdown()
    # analisi
    attendi(lambda: len(p.file_locali) >= 2, 20, "elenco dei file")
    k = next((j for j, d in enumerate(p.file_locali) if "simulazioni" in d["percorso"]), 0)
    p.tab_file.albero.selection_set(str(k))
    for nome, metodo, attr in (("anteprima", p.anteprima, None), ("sorgenti", p.sorgenti, None),
                               ("mosaico", p.mosaico_esposizione, None), ("salva risultati", p.salva_risultati, None),
                               ("conversione in FITS", p.converti, None)):
        fatto = []
        metodo(al_termine=lambda: fatto.append(1))
        attendi(lambda: bool(fatto) or (p.lavoro is not None and not p.lavoro.attivo and p.errori), 120, nome)
        esiti.append((nome, bool(fatto), ""))
    an = p.analisi
    esiti.append(("sorgenti nel file scaricato", an is not None and an.sorgenti is not None and len(an.sorgenti) >= 54,
                  f"{len(an.sorgenti) if an and an.sorgenti is not None else 0} sorgenti"))
    cr = p.ultima_cartella_risultati
    esiti.append(("file dei risultati", cr is not None and all((cr / n).exists() for n in
                                                              ("image.png", "sources.csv", "magnitudes.png", "mosaic.png", "summary.txt")),
                  str(cr.name) if cr else ""))
    esiti.append(("FITS per AutoAstroPipe", any((temp / "motore" / "fits_per_autoastropipe").glob("*.fits")), ""))
    for t in p.sch_an.tabs():
        p.schede.select(2)
        p.sch_an.select(t)
        fc.aspetta(r, 0.6)
    non = [n for n, g in (("immagine", p.g_img), ("magnitudini", p.g_mag), ("mosaico", p.g_mos)) if g.disegnato_a is None]
    esiti.append(("grafici dell'analisi disegnati", not non, ", ".join(non)))
    print("--- 3. Controllo della finestra (libreria comune)")
    p.schede.select(0)
    fc.aspetta(r, 0.5)
    try:
        r.attributes("-topmost", True)
        r.lift()
        r.focus_force()
    except Exception:  # noqa: BLE001
        pass
    controlli, problemi = fc.controlla_finestra(p.f)
    try:
        r.attributes("-topmost", False)
    except Exception:  # noqa: BLE001
        pass
    esiti.append(("finestra", not problemi, f"{controlli} controlli, {len(problemi)} problemi"))
    esiti.append(("nessun errore nella finestra", not p.errori, "; ".join(p.errori)[:300]))
    print("--- RIASSUNTO")
    for nome, ok, nota in esiti:
        print(f"  {'OK  ' if ok else 'NO  '} {nome}" + (f"  – {nota}" if nota else ""))
    tutti_ok = all(e[1] for e in esiti)
    print(f"{sum(e[1] for e in esiti)}/{len(esiti)} – " + ("AUTOTEST SUPERATO" if tutti_ok else "AUTOTEST NON SUPERATO"))
    try:
        p.f.chiudi()
    except Exception:  # noqa: BLE001
        pass
    return 0 if tutti_ok else 1


def main():
    ap = argparse.ArgumentParser(description=f"{NOME} {VERSIONE} – © 2026 Edoardo Battistel")
    ap.add_argument("--autotest", action="store_true", help="prove dei calcoli e della finestra")
    ap.add_argument("--scala", type=int, choices=(100, 125, 150, 175, 200))
    args = ap.parse_args()
    scala = args.scala / 100 if args.scala else None
    if args.autotest:
        try:
            return autotest(scala)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            print("AUTOTEST NON SUPERATO (eccezione)")
            return 1
    Programma(scala=scala).avvia()
    return 0


if __name__ == "__main__":
    sys.exit(main())
