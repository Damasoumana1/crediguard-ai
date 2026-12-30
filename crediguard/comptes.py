"""Comptes des agents. Créer un compte ou changer un mot de passe :

    python -m crediguard.comptes awa
    python -m crediguard.comptes fatou --role responsable
"""

import argparse
import base64
import binascii
import getpass
import hashlib
import hmac
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

ROLES = ("agent", "responsable")
LONGUEUR_MINIMALE = 10
SCHEMA = """CREATE TABLE IF NOT EXISTS comptes (
    nom TEXT PRIMARY KEY, role TEXT NOT NULL, sel BLOB NOT NULL, empreinte BLOB NOT NULL)"""


def _empreinte(mot_de_passe: str, sel: bytes) -> bytes:
    return hashlib.scrypt(mot_de_passe.encode(), salt=sel, n=2**14, r=8, p=1)


class Comptes:
    def __init__(self, chemin: Path | str):
        self.chemin = str(chemin)
        with closing(sqlite3.connect(self.chemin)) as c, c:
            c.execute(SCHEMA)

    def enregistrer(self, nom: str, mot_de_passe: str, role: str = "agent") -> None:
        if not re.fullmatch(r"[a-z0-9._-]{2,40}", nom):
            raise ValueError("Identifiant : 2 à 40 caractères parmi a-z, 0-9, point, tiret et souligné.")
        if len(mot_de_passe) < LONGUEUR_MINIMALE:
            raise ValueError(f"Mot de passe : {LONGUEUR_MINIMALE} caractères au moins.")
        if role not in ROLES:
            raise ValueError("Rôle inconnu.")
        sel = os.urandom(16)
        with closing(sqlite3.connect(self.chemin)) as c, c:
            c.execute("INSERT OR REPLACE INTO comptes VALUES (?, ?, ?, ?)", (nom, role, sel, _empreinte(mot_de_passe, sel)))

    def verifier(self, nom: str, mot_de_passe: str) -> dict | None:
        with closing(sqlite3.connect(self.chemin)) as c:
            ligne = c.execute("SELECT role, sel, empreinte FROM comptes WHERE nom = ?", (nom,)).fetchone()
        # Même calcul pour un compte inconnu : la durée ne révèle pas quels comptes existent.
        role, sel, attendue = ligne or (None, b"\0" * 16, b"")
        valide = hmac.compare_digest(_empreinte(mot_de_passe, sel), attendue)
        return {"nom": nom, "role": role} if valide else None

    def depuis_entete(self, entete: str | None) -> dict | None:
        """Compte désigné par un en-tête « Authorization: Basic … », ou None."""
        genre, _, valeur = (entete or "").partition(" ")
        if genre.lower() != "basic":
            return None
        try:
            nom, separateur, mot_de_passe = base64.b64decode(valeur, validate=True).decode("utf-8").partition(":")
        except (binascii.Error, UnicodeDecodeError):
            return None
        return self.verifier(nom, mot_de_passe) if separateur else None


def main() -> None:
    from .journal import chemin_base

    p = argparse.ArgumentParser(description="Crée un compte, ou remplace son mot de passe et son rôle.")
    p.add_argument("nom")
    p.add_argument("--role", choices=ROLES, default="agent")
    a = p.parse_args()
    mot_de_passe = getpass.getpass("Mot de passe : ")
    if mot_de_passe != getpass.getpass("Confirmer : "):
        raise SystemExit("Les deux saisies diffèrent.")
    try:
        Comptes(chemin_base()).enregistrer(a.nom, mot_de_passe, a.role)
    except ValueError as e:
        raise SystemExit(str(e))
    print(f"Compte « {a.nom} » enregistré ({a.role}).")


if __name__ == "__main__":
    main()
