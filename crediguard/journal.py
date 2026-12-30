"""Journal des évaluations (SQLite). Rien n'y est modifié ni supprimé, seulement ajouté.

Des déclencheurs refusent toute modification, et chaque ligne contient l'empreinte de la
précédente : une altération se voit avec

    python -m crediguard.journal
"""

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .coherence import cle, cle_telephone

# Taille à partir de laquelle on cesse d'explorer un groupe de garants.
LIMITE_GROUPE = 200
COLONNES = {
    "evaluations": ("date", "auteur", "demande", "resultat", "piece", "garant", "telephone"),
    "avis": ("evaluation_id", "date", "agent", "role", "decision", "motif"),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY, date TEXT NOT NULL, auteur TEXT NOT NULL, demande TEXT NOT NULL, resultat TEXT NOT NULL,
    piece TEXT NOT NULL, garant TEXT NOT NULL, telephone TEXT NOT NULL, empreinte TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS avis (
    id INTEGER PRIMARY KEY, evaluation_id INTEGER NOT NULL REFERENCES evaluations(id), date TEXT NOT NULL,
    agent TEXT NOT NULL, role TEXT NOT NULL, decision TEXT NOT NULL, motif TEXT NOT NULL, empreinte TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS i_piece ON evaluations(piece);
CREATE INDEX IF NOT EXISTS i_garant ON evaluations(garant);
CREATE INDEX IF NOT EXISTS i_telephone ON evaluations(telephone);
CREATE INDEX IF NOT EXISTS i_avis ON avis(evaluation_id);
""" + "".join(
    f"CREATE TRIGGER IF NOT EXISTS {t}_{a} BEFORE {a} ON {t} BEGIN SELECT RAISE(ABORT, 'Le journal ne se modifie pas.'); END;\n"
    for t in COLONNES for a in ("UPDATE", "DELETE"))


def chemin_base() -> Path:
    return Path(os.environ.get("CREDIGUARD_DB") or Path(__file__).resolve().parent.parent / "crediguard.db")


def maintenant() -> datetime:
    return datetime.now(timezone.utc)


def statut_dossier(recommandation: str, decision: str | None, date_decision: str | None, duree_mois: int) -> str:
    """approuve : crédit accordé et non échu. en_attente : à décider. clos : sans engagement.

    Les remboursements ne sont pas suivis : un crédit accordé compte jusqu'à son échéance.
    """
    if decision == "ANNULATION":
        return "annule"
    if decision == "APPROBATION":
        echeance = datetime.fromisoformat(date_decision) + timedelta(days=30.44 * duree_mois)
        return "approuve" if echeance > maintenant() else "clos"
    return "clos" if decision == "REJET" or recommandation == "REJET" else "en_attente"


class Journal:
    def __init__(self, chemin: Path | str):
        self.chemin = str(chemin)
        with closing(self._connexion()) as c:
            existantes = {r["name"] for r in c.execute("PRAGMA table_info(evaluations)")}
            if existantes and "empreinte" not in existantes:
                raise RuntimeError(f"{self.chemin} vient d'une ancienne version. Déplacez ce fichier ou "
                                   "indiquez-en un autre avec CREDIGUARD_DB ; il n'a pas été modifié.")
            c.executescript(SCHEMA)

    def _connexion(self):
        # Transactions ouvertes à la main : voir enregistrer().
        c = sqlite3.connect(self.chemin, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        return c

    # --- Lecture ---

    def _dossiers(self, c, condition: str, valeurs) -> list[dict]:
        lignes = c.execute(f"""
            SELECT e.*, a.decision, a.date AS date_decision FROM evaluations e
            LEFT JOIN avis a ON a.id = (SELECT MAX(id) FROM avis WHERE evaluation_id = e.id)
            WHERE {condition} ORDER BY e.id""", valeurs)
        dossiers = []
        for r in lignes:
            demande, resultat = json.loads(r["demande"]), json.loads(r["resultat"])
            statut = statut_dossier(resultat["recommandation"], r["decision"], r["date_decision"], demande["duree_mois"])
            dossiers.append({"id": r["id"], "date": r["date"], "statut": statut, "decision": r["decision"],
                             "demande": demande, "mensualite": resultat["chiffres"]["mensualite"],
                             "recommandation": resultat["recommandation"],
                             "piece": r["piece"], "garant": r["garant"], "telephone": r["telephone"]})
        return dossiers

    def _voisins(self, c, demande: dict, exclure: int | None = None) -> list[dict]:
        """Dossiers liés à la demande : même pièce, même téléphone, ou même groupe de garanties.

        Seuls les dossiers actifs prolongent l'exploration, de proche en proche.
        Un dossier annulé (erreur de saisie) ne compte plus."""
        trouves: dict[int, dict] = {}

        def ajouter(condition, valeurs):
            nouveaux = [d for d in self._dossiers(c, condition, valeurs)
                        if d["id"] not in trouves and d["id"] != exclure and d["statut"] != "annule"]
            trouves.update((d["id"], d) for d in nouveaux)
            return nouveaux

        ajouter("e.telephone = ?", (cle_telephone(demande["telephone"]),))
        vues: set[str] = set()
        front = {cle(demande["numero_piece"]), cle(demande["piece_garant"])} - {""}
        while front and len(vues) < LIMITE_GROUPE:
            lot = sorted(front)[:LIMITE_GROUPE]
            vues.update(lot)
            marques = ",".join("?" * len(lot))
            ajouter(f"e.piece IN ({marques}) OR e.garant IN ({marques})", lot * 2)
            actifs = [d for d in trouves.values() if d["statut"] in ("approuve", "en_attente")
                      and (d["piece"] in vues or d["garant"] in vues)]
            front = {p for d in actifs for p in (d["piece"], d["garant"])} - vues - {""}
        return sorted(trouves.values(), key=lambda d: d["id"])

    def voisins(self, demande: dict, exclure: int | None = None) -> list[dict]:
        with closing(self._connexion()) as c:
            return self._voisins(c, demande, exclure)

    def _lire(self, c, evaluation_id: int) -> dict | None:
        r = c.execute("SELECT * FROM evaluations WHERE id = ?", (evaluation_id,)).fetchone()
        if r is None:
            return None
        avis = c.execute("SELECT date, agent, role, decision, motif FROM avis WHERE evaluation_id = ? ORDER BY id",
                         (evaluation_id,)).fetchall()
        return {"id": r["id"], "date": r["date"], "auteur": r["auteur"], "demande": json.loads(r["demande"]),
                "resultat": json.loads(r["resultat"]), "avis": [dict(a) for a in avis]}

    def lire(self, evaluation_id: int) -> dict | None:
        with closing(self._connexion()) as c:
            return self._lire(c, evaluation_id)

    def lister(self, limite: int = 50) -> list[dict]:
        with closing(self._connexion()) as c:
            dossiers = self._dossiers(c, "e.id IN (SELECT id FROM evaluations ORDER BY id DESC LIMIT ?)", (limite,))
        return [{"id": d["id"], "date": d["date"], "nom": d["demande"]["nom"], "montant": d["demande"]["montant"],
                 "recommandation": d["recommandation"], "decision": d["decision"]} for d in reversed(dossiers)]

    # --- Écriture ---

    def _ecrire(self, c, table: str, valeurs: tuple) -> int:
        dernier = c.execute(f"SELECT id, empreinte FROM {table} ORDER BY id DESC LIMIT 1").fetchone()
        identifiant, precedente = (dernier["id"] + 1, dernier["empreinte"]) if dernier else (1, "")
        noms = COLONNES[table]
        c.execute(f"INSERT INTO {table} (id, {', '.join(noms)}, empreinte) VALUES (?, {'?, ' * len(noms)}?)",
                  (identifiant, *valeurs, chainer(precedente, identifiant, valeurs)))
        return identifiant

    def enregistrer(self, demande: dict, auteur: str, evaluer: Callable[[list[dict]], dict]) -> dict:
        """Évalue puis écrit d'un seul bloc : deux demandes simultanées ne peuvent pas s'ignorer."""
        with closing(self._connexion()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            resultat = evaluer(self._voisins(c, demande))
            return self._lire(c, self._ecrire(c, "evaluations", (
                maintenant().isoformat(timespec="seconds"), auteur, json.dumps(demande, ensure_ascii=False),
                json.dumps(resultat, ensure_ascii=False), cle(demande["numero_piece"]), cle(demande["piece_garant"]),
                cle_telephone(demande["telephone"]))))

    def ajouter_avis(self, evaluation_id: int, agent: dict, decision: str, motif: str,
                     controler: Callable[[dict, list[dict]], None]) -> dict | None:
        """`controler` reçoit l'évaluation et les dossiers liés à cet instant ; il lève une erreur pour refuser."""
        with closing(self._connexion()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            if (e := self._lire(c, evaluation_id)) is None:
                return None
            controler(e, self._voisins(c, e["demande"], exclure=evaluation_id))
            self._ecrire(c, "avis", (evaluation_id, maintenant().isoformat(timespec="seconds"), agent["nom"],
                                     agent["role"], decision, motif))
            return self._lire(c, evaluation_id)

    # --- Contrôle ---

    def verifier(self) -> dict:
        """Recalcule toute la chaîne. Les dernières empreintes, notées ailleurs, révèlent aussi
        une suppression en fin de journal ou une chaîne entièrement réécrite."""
        anomalies, dernieres = [], {}
        with closing(self._connexion()) as c:
            for table, noms in COLONNES.items():
                precedente, attendu = "", 1
                for r in c.execute(f"SELECT * FROM {table} ORDER BY id"):
                    if r["id"] != attendu or r["empreinte"] != chainer(precedente, r["id"], tuple(r[n] for n in noms)):
                        anomalies.append(f"{table} n° {r['id']}")
                    precedente, attendu = r["empreinte"], r["id"] + 1
                dernieres[table] = {"nombre": attendu - 1, "empreinte": precedente}
        return {"intact": not anomalies, "anomalies": anomalies, "dernieres_empreintes": dernieres}


def chainer(precedente: str, identifiant: int, valeurs: tuple) -> str:
    return hashlib.sha256(json.dumps([precedente, identifiant, *valeurs], ensure_ascii=False).encode()).hexdigest()


if __name__ == "__main__":
    bilan = Journal(chemin_base()).verifier()
    print(json.dumps(bilan, indent=2, ensure_ascii=False))
    raise SystemExit(0 if bilan["intact"] else 1)
