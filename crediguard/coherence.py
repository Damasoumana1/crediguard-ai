"""Contrôles de cohérence du dossier, seul puis face aux dossiers déjà enregistrés.

Ce sont des signaux à vérifier par un agent, pas des preuves de fraude.
"""

import re
import unicodedata

from . import graphe
from .regles import constat, fcfa, pct


def cle(texte: str | None) -> str:
    """Forme comparable d'un identifiant : sans accents, espaces ni ponctuation."""
    sans_accents = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]", "", sans_accents.upper())


def cle_nom(nom: str) -> str:
    """Insensible à l'ordre : « Awa Traoré » = « TRAORE Awa »."""
    return " ".join(sorted(cle(m) for m in re.split(r"[\s-]+", nom) if cle(m)))


def cle_telephone(numero: str) -> str:
    """Les 8 derniers chiffres : ignore l'indicatif +226."""
    return re.sub(r"\D", "", numero)[-8:]


def comme_dossier(d) -> dict:
    """La demande en cours, vue comme un dossier en attente."""
    return {"statut": "en_attente", "demande": d.model_dump(), "piece": cle(d.numero_piece),
            "garant": cle(d.piece_garant), "telephone": cle_telephone(d.telephone)}


def controler(d, voisins: list[dict], politique: dict) -> list[dict]:
    """`voisins` : dossiers déjà enregistrés et liés à la demande (voir Journal.voisins)."""
    regles = politique["coherence"]
    signaux = []

    def signaler(code, libelle, detail):
        signaux.append(constat(code, libelle, "alerte", detail))

    if d.revenu_declare and d.revenu_justifie:
        ecart = d.revenu_declare / d.revenu_justifie - 1
        if ecart > regles["ecart_revenu"]:
            signaler("C1", "Revenu surdéclaré", f"Le revenu déclaré dépasse de {pct(ecart)} le revenu justifié.")

    piece, garant = cle(d.numero_piece), cle(d.piece_garant)
    if d.garantie in ("garant", "co_emprunteur") and not garant:
        signaler("C2", "Garant non identifié", "La pièce du garant ou du co-emprunteur manque.")
    if garant and garant == piece:
        signaler("C3", "Auto-garantie", "Le demandeur est son propre garant.")

    if any(v["piece"] == piece and cle_nom(v["demande"]["nom"]) != cle_nom(d.nom) for v in voisins):
        signaler("C4", "Pièce déjà utilisée", "Ce numéro de pièce est enregistré sous un autre nom. "
                 "S'il s'agit d'une faute de frappe, annulez le dossier erroné.")
    if any(v["telephone"] == cle_telephone(d.telephone) and v["piece"] != piece for v in voisins):
        signaler("C5", "Téléphone partagé", "Ce numéro de téléphone figure dans le dossier d'une autre personne.")

    dossiers = [*voisins, comme_dossier(d)]
    liens = graphe.garanties(dossiers)
    if garant and garant != piece:
        garantis = sum(garant in garants for garants in liens.values())
        if garantis >= regles["dossiers_par_garant"]:
            signaler("C6", "Garant très sollicité", f"Ce garant soutient {garantis} emprunteurs différents.")
    if boucle := graphe.cercle(piece, liens):
        signaler("C7", "Garanties en cercle", f"{len(boucle)} personnes se garantissent en boucle : "
                 "ces garanties ne protègent pas le prêteur.")

    attente = [v for v in voisins if v["piece"] == piece and v["statut"] == "en_attente"]
    if attente:
        total = sum(v["demande"]["montant"] for v in attente)
        signaler("C8", "Demandes multiples", f"Cette personne a déjà {len(attente)} demande(s) en attente, "
                 f"pour {fcfa(total)}.")

    total, emprunteurs = graphe.exposition(graphe.groupe(piece, liens), dossiers)
    if emprunteurs > 1 and total > regles["exposition_groupe"]:
        signaler("C9", "Groupe très exposé", f"{emprunteurs} emprunteurs liés par des garanties totalisent {fcfa(total)}, "
                 f"au-delà de {fcfa(regles['exposition_groupe'])}.")
    return signaux
