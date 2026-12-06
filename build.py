#!/usr/bin/env python3
"""
Génère docs/data.enc (données chiffrées) à partir des fichiers Excel du dossier donnees/.

Fichiers reconnus automatiquement (d'après leurs colonnes) :
  - Référentiel / stock   : colonne "Qté Stock (pr4)"       -> type MED ou DM selon le nom (DM_*.xlsx = DM)
  - Mouvements de sortie  : colonne "Date Mouvement (mvs)"
  - Dotations de service  : colonne "Prévision Conso (cat)"

Usage :
  python build.py                  (le mot de passe est demandé)
  MEDAPP_PASSWORD=xxx python build.py
"""
import base64
import getpass
import gzip
import json
import os
import re
import sys
from datetime import datetime, date
from pathlib import Path

import pandas as pd
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "donnees"
OUT = ROOT / "docs" / "data.enc"
PBKDF2_ITER = 250_000
KEY = "No Produit (pr)"
LIB = "Libelle1 Produit (pr)"


def clean_header(h):
    """'Qté Stock (pr4)' -> 'Qté Stock'"""
    return re.sub(r"\s*\((pr\d*|cat|uf|mvs|mvt|fr|ma\d*)\)\s*$", "", str(h)).strip()


MARKERS = (KEY, "UCD13")   # colonne repère de la ligne d'en-tête (exports BO / tableau des ruptures)


def read_report(path):
    """Lit un export : trouve la ligne d'en-tête (contenant 'No Produit (pr)' ou 'UCD13')."""
    raw = pd.read_excel(path, header=None, dtype=object)
    hdr = key = None
    for i in range(min(20, len(raw))):
        cells = [str(v).strip() for v in raw.iloc[i].tolist()]
        key = next((m for m in MARKERS if m in cells), None)
        if key:
            hdr = i
            break
    if hdr is None:
        raise ValueError(f"{path.name} : ligne d'en-tête introuvable ({' / '.join(MARKERS)})")
    cols = [str(v).strip() if pd.notna(v) else None for v in raw.iloc[hdr].tolist()]
    df = raw.iloc[hdr + 1:].copy()
    df.columns = [c if c else f"_vide{i}" for i, c in enumerate(cols)]
    df = df[[c for c in df.columns if not c.startswith("_vide")]]
    if key == KEY:
        df = df[df[KEY].notna()]
    else:
        df = df.dropna(how="all")
    return df


def fix_text(v):
    """Répare les accents abîmés des exports (« acceptÃ©e », « marchï¿½ »)."""
    if not isinstance(v, str):
        return v
    if "Ã" in v or "Â" in v:
        try:
            v = v.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return v.replace("ï¿½", "é").replace("\ufffd", "é")


def ucd7_of(code):
    """UCD13 (34008 + UCD7 + clé) -> UCD7 ; UCD7 -> UCD7 ; sinon None."""
    c = re.sub(r"\D", "", str(code or ""))
    if len(c) == 13 and c.startswith("34008"):
        return c[5:12]
    if len(c) == 7:
        return c
    return None


def val(v):
    """Convertit une cellule en valeur JSON compacte."""
    if v is None or (isinstance(v, float) and pd.isna(v)) or v is pd.NaT:
        return None
    if isinstance(v, (pd.Timestamp, datetime)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float):
        if v.is_integer():
            return int(v)
        return round(v, 4)
    if hasattr(v, "item"):  # numpy
        return val(v.item())
    if isinstance(v, str):
        s = v.strip()
        return s if s else None
    return v


def pid(v):
    v = val(v)
    if isinstance(v, float):
        v = int(v)
    return str(v)


def collect(files, log=print):
    """Lit les fichiers Excel et renvoie le dictionnaire de données (non chiffré)."""

    products = {}   # id -> {l, t, a, s:[[...]], m:[[date, qty, uf]], d:[[cat, uf, prev, emp]]}
    stock_cols = {}  # type -> [colonnes]
    ufs, cats = {}, {}
    sources = []
    mv_dates = []
    ruptures, rupt_cols = [], []
    months = []      # numéros de mois présents dans le fichier de consommations

    def prod(i, lib=None, atc=None):
        p = products.setdefault(i, {"l": None, "t": [], "a": None, "s": [], "m": [], "d": []})
        if lib and not p["l"]:
            p["l"] = lib
        if atc and not p["a"]:
            p["a"] = atc
        return p

    for f in files:
        df = read_report(f)
        cols = list(df.columns)
        kind = None
        if "Qté Stock (pr4)" in cols:
            kind = "DM" if f.name.upper().startswith("DM") else "MED"
            keep = [c for c in cols if c not in (KEY, LIB)]
            stock_cols[kind] = [clean_header(c) for c in keep]
            for _, r in df.iterrows():
                p = prod(pid(r[KEY]), val(r.get(LIB)), val(r.get("Code ATC (pr1)")))
                if kind not in p["t"]:
                    p["t"].append(kind)
                p["s"].append([kind] + [val(r[c]) for c in keep])
        elif "Date Mouvement (mvs)" in cols:
            kind = "MVTS"
            for _, r in df.iterrows():
                d = val(r["Date Mouvement (mvs)"])
                uf = pid(r.get("No UF (mvs)"))
                ufs.setdefault(uf, val(r.get("Libellé UF (uf)")))
                p = prod(pid(r[KEY]), val(r.get(LIB)), val(r.get("Code ATC (pr1)")))
                p["m"].append([d, val(r.get("Qté Mvt (mvs)")) or 0, uf])
                if d:
                    mv_dates.append(d)
        elif "Prévision Conso (cat)" in cols:
            kind = "DOT"
            for _, r in df.iterrows():
                uf = pid(r.get("No UF (uf)"))
                ufs.setdefault(uf, val(r.get("Libellé UF (uf)")))
                cat = val(r.get("No Cat (cat)"))
                cats.setdefault(cat, val(r.get("Libellé catalogue (cat)")))
                p = prod(pid(r[KEY]), val(r.get(LIB)), val(r.get("Code ATC (pr1)")))
                p["d"].append([cat, uf, val(r.get("Prévision Conso (cat)")),
                               val(r.get("Autre Emplacement (cat)")), val(r.get("Code Ucd (pr1)"))])
        elif any(re.match(r"Qtcnm\d\d", c) for c in cols):
            kind = "CONSO"
            mcols = sorted((c for c in cols if re.match(r"Qtcnm\d\d", c)), key=lambda c: int(c[5:7]))
            months = [int(c[5:7]) for c in mcols]
            for _, r in df.iterrows():
                p = prod(pid(r[KEY]), val(r.get(LIB)))
                p["c"] = [val(r.get("Qte Conso EXC (pr5)"))] + [val(r[c]) or 0 for c in mcols]
        elif "UCD13" in cols and "type d'information" in cols:
            kind = "RUPT"
            rupt_cols = [fix_text(c) for c in cols]
            for _, r in df.iterrows():
                row = [fix_text(val(r[c])) for c in cols]
                ruptures.append(row)
        else:
            log(f"  ! {f.name} : format non reconnu, ignoré")
            continue
        sources.append({"fichier": f.name, "type": kind, "lignes": len(df)})
        log(f"  {f.name:30s} {kind:5s} {len(df):6d} lignes")

    for p in products.values():
        p["m"].sort(key=lambda x: x[0] or "", reverse=True)

    # ---- Codes UCD de chaque produit (Réf. fournisseur = UCD13 ; Code Ucd des dotations) ----
    ucd_idx = {}
    for i, p in products.items():
        ucds = set()
        for row in p["s"]:
            cols = stock_cols.get(row[0], [])
            if "Réf. Fournisseur" in cols:
                u = ucd7_of(row[1 + cols.index("Réf. Fournisseur")])
                if u:
                    ucds.add(u)
        for d in p["d"]:
            u = ucd7_of(d[4])
            if u:
                ucds.add(u)
        if ucds:
            p["u"] = sorted(ucds)
            for u in ucds:
                ucd_idx.setdefault(u, []).append(i)

    # ---- Rattachement des ruptures aux produits (UCD), et de l'UCD de substitution ----
    linked = 0
    if ruptures:
        ci = {c: k for k, c in enumerate(rupt_cols)}
        for n, row in enumerate(ruptures):
            u = ucd7_of(row[ci["UCD13"]]) or ucd7_of(row[ci.get("UCD7", ci["UCD13"])])
            pids = ucd_idx.get(u, []) if u else []
            alt = ucd_idx.get(ucd7_of(row[ci["UCD choisie"]]), []) if "UCD choisie" in ci else []
            row.append(pids)
            row.append(alt)
            for i in pids:
                products[i].setdefault("r", []).append(n)
            linked += bool(pids)
        rupt_cols += ["_produits", "_alternative"]
        log(f"  -> {linked} rupture(s) sur {len(ruptures)} rattachée(s) à vos produits par le code UCD")

    data = {
        "meta": {
            "genere": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "sources": sources,
            "mvts_du": min(mv_dates) if mv_dates else None,
            "mvts_au": max(mv_dates) if mv_dates else None,
            "stock_cols": stock_cols,
            "mois": months,
            # mois sans aucune consommation (ex. mois de l'exercice précédent remis à zéro)
            "mois_vides": [m for k, m in enumerate(months)
                           if not any((p.get("c") or [0] * 13)[k + 1] for p in products.values())],
            "rupt_cols": rupt_cols,
        },
        "r": ruptures,
        "uf": ufs,
        "cat": cats,
        "p": products,
    }

    return data


def encrypt(data, pwd):
    """Compresse + chiffre (AES-256-GCM, PBKDF2-SHA256). Renvoie le contenu de data.enc (str)."""
    if len(pwd) < 8:
        raise ValueError("Mot de passe trop court (8 caractères minimum).")
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    packed = gzip.compress(raw, 9)
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(hashes.SHA256(), 32, salt, PBKDF2_ITER).derive(pwd.encode("utf-8"))
    ct = AESGCM(key).encrypt(iv, packed, None)
    return json.dumps({
        "v": 1, "iter": PBKDF2_ITER,
        "salt": base64.b64encode(salt).decode(),
        "iv": base64.b64encode(iv).decode(),
        "data": base64.b64encode(ct).decode(),
    })


def main():
    files = sorted(p for p in SRC.glob("*.xlsx") if not p.name.startswith("~$"))
    if not files:
        sys.exit(f"Aucun fichier .xlsx dans {SRC}")
    data = collect(files)
    pwd = os.environ.get("MEDAPP_PASSWORD") or getpass.getpass("Mot de passe de chiffrement : ")
    try:
        OUT.write_text(encrypt(data, pwd))
    except ValueError as e:
        sys.exit(str(e))
    print(f"\n{len(data['p'])} produits -> {OUT.relative_to(ROOT)} ({OUT.stat().st_size/1e6:.2f} Mo)")


if __name__ == "__main__":
    main()
