# RomanPipe

Search, download and analyse data from the **Nancy Grace Roman Space Telescope** (Wide Field Instrument) in the MAST archive, with a simple Tkinter window in Italian. Modelled on AutoAstroPipe.

**Version 1.3 (2026-12-09)** · tools *Unisci mosaici 2.0* and *Unisci L2 2.0* (2026-12-13) · Status: **Beta** (Roman data are commissioning data, released by STScI on 2026-12-08).

## What it does

- **Search** the Roman archive on MAST: the real commissioning data (no account or token needed) and the official STScI simulations (HLWAS, GBTDS) in the public `stpubdata` bucket. A drop-down lists the datasets recommended by STScI (first images, Galactic Centre, Orion, NGC 1433, M13, LMC, COSMOS, …).
- **Download** detector files (L2, `_cal.asdf`, ~214 MB) and sky-cell mosaics (L3, `_coadd.asdf`, ~500 MB).
- **Read ASDF directly** (`roman_asdf.py`, no `roman_datamodels` needed): data, DQ, error, units, photometric conversion, WCS.
- **Analyse**: preview, source detection with *measured* (correlated) noise, aperture photometry in arcseconds, magnitudes, CSV export, conversion to FITS for AutoAstroPipe, FITS Lab or DS9.

## Mosaic tools (`unisci_mosaici/`)

Command-line tools that produce **one merged FITS per filter** (MJy/sr, WCS, `FILTER` keyword) plus a black-and-white check image. Colour processing is left to AutoAstroPipe.

- `unisci_mosaici.py` — joins L3 sky-cell tiles by integer pixel shifts (same projection, no resampling) and levels their backgrounds on the overlaps.
- `unisci_l2.py` — builds the mosaic from L2 detector files: each file is resampled with its own exact `gwcs` (already aligned to Gaia, interpreted by `gwcs_mini.py`) onto the L3 grid at 0.11″/pixel; per-file gain (Theil–Sen) and tilted background are matched on overlaps; cosmic rays rejected; the result is compared with the L3 mosaics (shift by high-pass cross-correlation, flux ratio).
- Both have `--autotest` (`prova_l2.py` builds synthetic L2 files with realistic gwcs, gains, tilted backgrounds, cosmic rays and a detector rotated by 180°).

```
python3 unisci_mosaici/unisci_mosaici.py  path/to/Object/L3
python3 unisci_mosaici/unisci_l2.py       path/to/Object/L2
```

Tested on Fornax A (program 1060): the L2 and L3 mosaics agree in position within 0.001–0.004″.

## Install

Python 3 with the packages in `requirements.txt`. Run `python3 romanpipe.py`, or build a standalone Ubuntu executable with `bash crea_eseguibile_ubuntu.sh` (PyInstaller; runs the self-test before and after building). See `LEGGIMI.txt` (Italian) for full details.

## Known limits

- MAST can be overloaded: a search may take 1–2 minutes; just retry.
- Commissioning calibration is still evolving: L3 mosaics made with romancal 1.0.3 and L2 files made with romancal 1.2.0 differ in flux by up to ~17% in some filters. STScI is reprocessing the data.

## Data and credits

Data: Nancy Grace Roman Space Telescope, NASA / STScI, via the Mikulski Archive for Space Telescopes (MAST). Simulations: STScI. Please credit them in any use of the data. This project is independent and not endorsed by NASA or STScI.

## License

Code: [BSD 3-Clause](LICENSE) © 2026 Edoardo Battistel. If you use it in research, see [`CITATION.cff`](CITATION.cff).

---
Part of a series of astronomy programs by Edoardo Battistel — see the other repositories on [this profile](https://github.com/EDOKILLER?tab=repositories).
