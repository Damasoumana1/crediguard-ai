"""Cœur de décision : réunit le score, les règles et les contrôles de cohérence.

Ordre de priorité :
1. une règle bloquante entraîne un REJET ;
2. une alerte, une information manquante ou un risque non nettement faible
   entraîne une RÉVISION HUMAINE ;
3. sinon, APPROBATION.
Le modèle statistique ne peut donc jamais rejeter une personne à lui seul.
"""

import tomllib
from pathlib import Path

from . import coherence, regles
from .modele import ModeleRisque
from .regles import pct
from .schemas import Demande

POLITIQUE = Path(__file__).resolve().parent.parent / "politique.toml"
# Usure et âge : personne ne peut y déroger.
REGLES_LEGALES = {"R1", "R2"}
NOMS = {
    "duree_mois": "Durée du crédit", "compte": "Compte courant", "historique": "Historique de crédit",
    "epargne": "Épargne", "anciennete": "Ancienneté dans l'activité",
    "garantie": "Garant ou co-emprunteur", "autres_credits": "Autres crédits en cours",
}


def charger_politique(chemin: Path = POLITIQUE) -> dict:
    return tomllib.loads(Path(chemin).read_text(encoding="utf-8"))


class AvisRefuse(Exception):
    """Décision d'agent contraire à la loi ou hors de ses droits."""


def controler_avis(evaluation: dict, voisins: list[dict], agent: dict, decision: str, modele, politique: dict) -> None:
    """Lève AvisRefuse si cet agent ne peut pas prendre cette décision.

    Les règles sont revérifiées au moment d'approuver : la situation a pu changer depuis l'évaluation.
    """
    if evaluation["avis"] and agent["role"] != "responsable":
        raise AvisRefuse("Ce dossier est déjà décidé. Seul un responsable peut revenir sur la décision.")
    if decision != "APPROBATION":
        return
    actuel = evaluer(Demande(**evaluation["demande"]), voisins, modele, politique)
    bloquants = {c["code"]: c for r in (evaluation["resultat"], actuel) for c in r["regles"] if c["statut"] == "bloquant"}
    if legaux := [c for code, c in bloquants.items() if code in REGLES_LEGALES]:
        raise AvisRefuse("Approbation impossible, la loi l'interdit. " + " ".join(f"{c['libelle']} : {c['detail']}" for c in legaux))
    if bloquants and agent["role"] != "responsable":
        raise AvisRefuse("Seul un responsable peut déroger à une règle bloquante. "
                         + " ".join(f"{c['libelle']} : {c['detail']}" for c in bloquants.values()))


def niveau_risque(intervalle: list[float], seuil: float) -> str:
    bas, haut = intervalle
    return "faible" if haut < seuil else "eleve" if bas >= seuil else "incertain"


def evaluer(demande, voisins: list[dict], modele: ModeleRisque, politique: dict) -> dict:
    constats, chiffres = regles.appliquer(demande, politique, regles.engagements(coherence.cle(demande.numero_piece), voisins))
    signaux = coherence.controler(demande, voisins, politique)
    risque = modele.evaluer(demande.model_dump())
    seuil = 1 / (1 + politique["decision"]["cout_mauvais_credit"])
    niveau = niveau_risque(risque["intervalle"], seuil)

    bloquants = [c for c in constats if c["statut"] == "bloquant"]
    motifs = [f"{c['libelle']} : {c['detail']}" for c in bloquants]
    if bloquants:
        recommandation = "REJET"
    else:
        motifs = [f"{c['libelle']} : {c['detail']}" for c in constats + signaux if c["statut"] == "alerte"]
        if risque["inconnues"]:
            motifs.append("Profil incomplet : " + ", ".join(NOMS[n] for n in risque["inconnues"]) + ".")
        if risque["hors_domaine"]:
            motifs.append("Durée hors des données d'entraînement : le score n'est pas fiable.")
        if niveau == "eleve":
            motifs.append(f"Risque élevé : score de {pct(risque['score'])}, au-dessus du seuil de {pct(seuil)}.")
        elif niveau == "incertain":
            bas, haut = risque["intervalle"]
            motifs.append(f"Risque incertain : l'intervalle de {pct(bas)} à {pct(haut)} contient le seuil de {pct(seuil)}.")
        recommandation = "REVISION_HUMAINE" if motifs else "APPROBATION"
        if not motifs:
            motifs = [f"Toutes les règles sont respectées et le risque est nettement sous le seuil de {pct(seuil)}."]

    facteurs = sorted(
        ({"variable": n, "nom": NOMS[n], "effet": c} for n, c in risque["contributions"].items()),
        key=lambda f: -abs(f["effet"]),
    )
    return {
        "recommandation": recommandation, "motifs": motifs,
        "risque": {"score": risque["score"], "intervalle": risque["intervalle"], "seuil": seuil,
                   "niveau": niveau, "facteurs": facteurs, "inconnues": risque["inconnues"]},
        "regles": constats, "coherence": signaux, "chiffres": chiffres,
        "versions": {"modele": modele.version, "politique": politique["version"],
                     "empreinte_modele": modele.empreinte},
        # Copie des seuils appliqués : la décision reste vérifiable même si politique.toml change.
        "politique": politique,
    }
