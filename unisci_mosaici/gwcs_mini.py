"""
gwcs_mini – valuta il gwcs dei file L2 di Roman (rivelatore -> cielo) senza astropy/gwcs.

Il gwcs è salvato nell'ASDF come catena di trasformazioni di astropy.modeling. I file _cal.asdf
di Roman (romancal 1.2, dicembre 2026) usano solo: compose, concatenate, shift, scale,
polynomial (2D), remap_axes, affine, spherical_cartesian, rotate_sequence_3d, divide, constant,
identity. Qui c'è un interprete per questi tipi; per tutto il resto si ferma con un errore chiaro.

Convenzioni (come astropy):
  polynomial-1.3.0 2D: coefficients[i][j] moltiplica x**i * y**j
  rotate_sequence_3d (cartesiana): M = R_n ... R_1 (la prima rotazione si applica per prima),
      R_z(a) = [[c, s, 0], [-s, c, 0], [0, 0, 1]], R_x(a) = [[1,0,0],[0,c,s],[0,-s,c]],
      R_y(a) = [[c,0,-s],[0,1,0],[s,0,c]]   (rotation_matrix di astropy, gradi)
  spherical_cartesian: lon/lat in gradi; c2s con wrap_lon_at 180 -> lon in [-180, 180)
"""
import numpy as np


class GwcsNonSupportato(Exception):
    pass


def _tag(n):
    t = getattr(n, "tag", "") or ""
    t = t.rstrip(">").split(":")[-1].split("/")[-1]
    return t.rsplit("-", 1)[0]          # «polynomial-1.3.0» -> «polynomial»


def _arr(n):
    if isinstance(n, dict) and "data" in n:
        return np.array(n["data"], dtype=float)
    return np.array(n, dtype=float)


def n_ingressi(m):
    t = _tag(m)
    if t in ("compose",):
        return n_ingressi(m["forward"][0])
    if t == "concatenate":
        return sum(n_ingressi(f) for f in m["forward"])
    if t in ("shift", "scale", "constant"):
        return 1
    if t == "polynomial":
        c = _arr(m["coefficients"])
        return c.ndim
    if t == "remap_axes":
        return int(m.get("n_inputs") or (max(m["mapping"]) + 1))
    if t == "affine":
        return 2
    if t == "spherical_cartesian":
        return 2 if m.get("transform_type") == "spherical_to_cartesian" else 3
    if t == "rotate_sequence_3d":
        return 3
    if t == "divide":
        return n_ingressi(m["forward"][0])
    if t == "identity":
        return int(m.get("n_dims", 1))
    raise GwcsNonSupportato(f"trasformazione non supportata: {t}")


def _matrice_rot(angolo, asse):
    a = np.radians(angolo)
    c, s = np.cos(a), np.sin(a)
    if asse == "x":
        return np.array([[1, 0, 0], [0, c, s], [0, -s, c]])
    if asse == "y":
        return np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]])
    return np.array([[c, s, 0], [-s, c, 0], [0, 0, 1]])


def valuta(m, ingressi):
    """ingressi: lista di array; restituisce la lista delle uscite."""
    t = _tag(m)
    if t == "compose":
        v = ingressi
        for f in m["forward"]:
            v = valuta(f, v)
        return v
    if t == "concatenate":
        out, i = [], 0
        for f in m["forward"]:
            k = n_ingressi(f)
            out += valuta(f, ingressi[i:i + k])
            i += k
        return out
    if t == "shift":
        return [ingressi[0] + float(m["offset"])]
    if t == "scale":
        return [ingressi[0] * float(m["factor"])]
    if t == "constant":
        return [np.zeros_like(np.asarray(ingressi[0], dtype=float)) + float(m["value"])]
    if t == "identity":
        return list(ingressi)
    if t == "remap_axes":
        return [ingressi[k] for k in m["mapping"]]
    if t == "polynomial":
        c = _arr(m["coefficients"])
        if c.ndim == 1:
            x = ingressi[0]
            r = np.zeros_like(x, dtype=float)
            for a in c[::-1]:
                r = r * x + a
            return [r]
        x, y = ingressi
        r = np.zeros(np.broadcast(x, y).shape)
        # Horner su y per ogni potenza di x
        n = c.shape[0]
        for i in range(n - 1, -1, -1):
            riga = np.zeros_like(r)
            for j in range(c.shape[1] - 1, -1, -1):
                riga = riga * y + c[i, j]
            r = r * x + riga
        return [r]
    if t == "affine":
        M = _arr(m["matrix"])
        tr = _arr(m.get("translation", [0, 0]))
        x, y = ingressi
        return [M[0, 0] * x + M[0, 1] * y + tr[0], M[1, 0] * x + M[1, 1] * y + tr[1]]
    if t == "divide":
        a = valuta(m["forward"][0], ingressi)
        b = valuta(m["forward"][1], ingressi)
        return [p / q for p, q in zip(a, b)]
    if t == "spherical_cartesian":
        if m.get("transform_type") == "spherical_to_cartesian":
            lon, lat = np.radians(ingressi[0]), np.radians(ingressi[1])
            cl = np.cos(lat)
            return [cl * np.cos(lon), cl * np.sin(lon), np.sin(lat)]
        x, y, z = ingressi
        lon = np.degrees(np.arctan2(y, x))
        lat = np.degrees(np.arctan2(z, np.hypot(x, y)))
        w = float(m.get("wrap_lon_at", 360))
        if w == 180:
            lon = np.where(lon >= 180, lon - 360, lon)
        else:
            lon = np.mod(lon, 360.0)
        return [lon, lat]
    if t == "rotate_sequence_3d":
        if m.get("rotation_type", "cartesian") != "cartesian":
            raise GwcsNonSupportato("rotate_sequence_3d sferica")
        M = np.eye(3)
        for ang, asse in zip(m["angles"], m["axes_order"]):
            M = _matrice_rot(float(ang), asse) @ M
        x, y, z = ingressi
        return [M[0, 0] * x + M[0, 1] * y + M[0, 2] * z,
                M[1, 0] * x + M[1, 1] * y + M[1, 2] * z,
                M[2, 0] * x + M[2, 1] * y + M[2, 2] * z]
    raise GwcsNonSupportato(f"trasformazione non supportata: {t}")


class Gwcs:
    """wcs: il nodo meta.wcs letto da roman_asdf. pixel(x, y) 0-based -> (RA, Dec) in gradi."""

    def __init__(self, nodo):
        if _tag(nodo) != "wcs":
            raise GwcsNonSupportato("meta.wcs non è un gwcs")
        self.nome = nodo.get("name", "")
        self.passi = nodo["steps"]
        bb = self.passi[0]["transform"].get("bounding_box")
        self.bbox = None
        if bb is not None:
            iv = bb["intervals"]
            self.bbox = (tuple(iv["x"]), tuple(iv["y"]))

    def cielo(self, x, y):
        v = [np.asarray(x, dtype=float), np.asarray(y, dtype=float)]
        for p in self.passi[:-1]:
            v = valuta(p["transform"], v)
        ra, dec = v
        return np.mod(ra, 360.0), dec
