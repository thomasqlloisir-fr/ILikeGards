#!/usr/bin/env python3
"""
Mise à jour automatique du site « Fiche produit ».

À lancer par le Planificateur de tâches Windows. À chaque exécution :
  1. repère dans le dossier réseau le dernier export de chaque type ;
  2. s'arrête si rien n'a changé depuis le dernier envoi ;
  3. génère data.enc (chiffré sur ce poste, avec build.py) ;
  4. l'envoie dans le dépôt GitHub (docs/data.enc) via l'API GitHub.

Les fichiers Excel ne quittent jamais le poste : seul data.enc (chiffré) est envoyé.

Usage :
  python maj_auto.py --configurer   enregistre le jeton GitHub et le mot de passe (coffre Windows)
  python maj_auto.py --test         vérifie la config, les fichiers et l'accès GitHub, sans rien envoyer
  python maj_auto.py                mise à jour normale (utilisé par la tâche planifiée)
  python maj_auto.py --forcer       envoie même si les fichiers n'ont pas changé
"""
import argparse
import base64
import configparser
import getpass
import hashlib
import json
import logging
import os
import sys
import time
import warnings
from logging.handlers import RotatingFileHandler
from pathlib import Path

warnings.filterwarnings("ignore", module="openpyxl")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))          # pour importer build.py
import build  # noqa: E402

try:                                           # certificats de l'hôpital (proxy qui inspecte le HTTPS)
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass
import requests  # noqa: E402

CONFIG = HERE / "config.ini"
STATE = HERE / "etat.json"
LOG = HERE / "maj_auto.log"
SERVICE = "fiche-produit"                      # nom dans le Gestionnaire d'identifiants Windows
API = os.environ.get("FICHE_GITHUB_API", "https://api.github.com")

log = logging.getLogger("maj")


def setup_logging():
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(LOG, maxBytes=500_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    log.addHandler(sh)


# ---------- Secrets (coffre Windows via keyring ; variables d'environnement en secours) ----------
def get_secret(name, env):
    if os.environ.get(env):
        return os.environ[env]
    try:
        import keyring
        return keyring.get_password(SERVICE, name)
    except Exception:
        return None


def configurer():
    import keyring
    print("Les valeurs sont enregistrées dans le Gestionnaire d'identifiants Windows")
    print(f"(Panneau de configuration > Gestionnaire d'identifiants > Informations d'identification Windows > '{SERVICE}').\n")
    tok = getpass.getpass("Jeton GitHub (github_pat_...) [Entrée = inchangé] : ").strip()
    if tok:
        keyring.set_password(SERVICE, "github_token", tok)
    pwd = getpass.getpass("Mot de passe de chiffrement du site [Entrée = inchangé] : ")
    if pwd:
        if len(pwd) < 8:
            sys.exit("Mot de passe trop court (8 caractères minimum).")
        if getpass.getpass("Confirmez le mot de passe : ") != pwd:
            sys.exit("Les deux saisies diffèrent, rien n'a été enregistré.")
        keyring.set_password(SERVICE, "password", pwd)
    print("\nEnregistré. Lancez maintenant :  python maj_auto.py --test")


# ---------- Configuration ----------
def load_config():
    if not CONFIG.exists():
        sys.exit(f"Fichier de configuration absent : {CONFIG}\nCopiez config.exemple.ini en config.ini et complétez-le.")
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(CONFIG, encoding="utf-8")
    c = {
        "dossier": Path(cp.get("sources", "dossier")),
        "fichiers": [v.strip() for k, v in cp.items("fichiers") if v.strip()],
        "delai": cp.getint("sources", "attente_minutes", fallback=5),
        "depot": cp.get("github", "depot").strip(),
        "branche": cp.get("github", "branche", fallback="main").strip(),
        "chemin": cp.get("github", "chemin", fallback="docs/data.enc").strip(),
        "proxy": cp.get("reseau", "proxy", fallback="").strip(),
    }
    if "/" not in c["depot"]:
        sys.exit("config.ini : [github] depot doit être de la forme  compte/nom-du-depot")
    return c


def pick_files(c):
    """Pour chaque motif, le fichier le plus récent du dossier."""
    if not c["dossier"].is_dir():
        raise RuntimeError(f"Dossier source inaccessible : {c['dossier']}")
    files = []
    for pat in c["fichiers"]:
        optional = pat.startswith("?")          # « ?motif » = fichier facultatif
        pat = pat.lstrip("?").strip()
        cands = [p for p in c["dossier"].glob(pat) if p.is_file() and not p.name.startswith("~$")]
        if not cands:
            if optional:
                log.info(f"Fichier facultatif absent : « {pat} » (ignoré)")
                continue
            raise RuntimeError(f"Aucun fichier ne correspond à « {pat} » dans {c['dossier']}")
        files.append(max(cands, key=lambda p: p.stat().st_mtime))
    return files


def fingerprint(files):
    h = hashlib.sha256()
    for f in files:
        h.update(f.name.encode())
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


# ---------- GitHub ----------
def session(c, token):
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                      "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "fiche-produit-maj"})
    if c["proxy"]:
        s.proxies = {"https": c["proxy"], "http": c["proxy"]}
    return s


def gh_check(s, c):
    r = s.get(f"{API}/repos/{c['depot']}", timeout=30)
    if r.status_code == 401:
        raise RuntimeError("Jeton GitHub refusé (expiré ou invalide) : relancez --configurer.")
    if r.status_code == 404:
        raise RuntimeError(f"Dépôt {c['depot']} introuvable, ou le jeton n'y a pas accès.")
    r.raise_for_status()


def gh_upload(s, c, content, message):
    url = f"{API}/repos/{c['depot']}/contents/{c['chemin']}"
    for attempt in range(1, 5):
        try:
            r = s.get(url, params={"ref": c["branche"]}, timeout=30)
            sha = r.json().get("sha") if r.status_code == 200 else None
            body = {"message": message, "branch": c["branche"],
                    "content": base64.b64encode(content.encode("utf-8")).decode()}
            if sha:
                body["sha"] = sha
            r = s.put(url, json=body, timeout=120)
            if r.status_code in (200, 201):
                return r.json()["commit"]["sha"][:7]
            if r.status_code in (401, 403, 404):
                raise RuntimeError(f"GitHub a refusé l'envoi ({r.status_code}) : {r.json().get('message')}. "
                                   "Vérifiez que le jeton a le droit « Contents : Read and write » sur ce dépôt.")
            log.warning(f"Tentative {attempt} : GitHub {r.status_code} {r.text[:200]}")
        except requests.RequestException as e:
            log.warning(f"Tentative {attempt} : erreur réseau {e}")
        time.sleep(10 * attempt)
    raise RuntimeError("Envoi impossible après 4 tentatives.")


# ---------- Programme principal ----------
def run(forcer=False, test=False):
    c = load_config()
    token = get_secret("github_token", "GITHUB_TOKEN")
    pwd = get_secret("password", "MEDAPP_PASSWORD")
    if not token or not pwd:
        raise RuntimeError("Jeton GitHub ou mot de passe non enregistré : lancez  python maj_auto.py --configurer")

    files = pick_files(c)
    for f in files:
        log.info(f"Source : {f.name}  ({time.strftime('%d/%m/%Y %H:%M', time.localtime(f.stat().st_mtime))})")
    young = [f.name for f in files if time.time() - f.stat().st_mtime < c["delai"] * 60]
    if young and not test:
        log.info(f"Export peut-être en cours d'écriture ({', '.join(young)}) : nouvel essai au prochain passage.")
        return

    s = session(c, token)
    if test:
        gh_check(s, c)
        log.info(f"Accès GitHub OK au dépôt {c['depot']}.")
        data = build.collect(files, log=log.info)
        build.encrypt(data, pwd)
        log.info(f"TEST RÉUSSI : {len(data['p'])} produits lus et chiffrés. Rien n'a été envoyé.")
        return

    fp = fingerprint(files)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if state.get("empreinte") == fp and not forcer:
        log.info("Fichiers inchangés depuis le dernier envoi : rien à faire.")
        return

    data = build.collect(files, log=log.info)
    enc = build.encrypt(data, pwd)
    du, au = data["meta"]["mvts_du"], data["meta"]["mvts_au"]
    commit = gh_upload(s, c, enc, f"Mise à jour automatique des données ({len(data['p'])} produits, sorties {du} → {au})")
    STATE.write_text(json.dumps({"empreinte": fp, "envoye_le": time.strftime("%Y-%m-%d %H:%M:%S"),
                                 "commit": commit, "fichiers": [f.name for f in files]}, ensure_ascii=False, indent=1))
    log.info(f"ENVOYÉ : {len(data['p'])} produits, commit {commit}. Site à jour d'ici 1 à 2 minutes.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--configurer", action="store_true")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--forcer", action="store_true")
    a = ap.parse_args()
    if a.configurer:
        return configurer()
    setup_logging()
    try:
        run(forcer=a.forcer, test=a.test)
    except Exception as e:
        log.error(str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
