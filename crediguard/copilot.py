"""Copilot : répond aux questions d'un agent sur un dossier, avec un modèle Claude en ligne.

Il lit le résultat déjà calculé et peut lancer des simulations. Il n'a aucun moyen d'écrire
au journal ni de décider. Trois garde-fous, appliqués ici et non laissés au modèle :
- seuls les dossiers fictifs (pièce commençant par FICTIF) sont acceptés ;
- noms, pièces et téléphones sont remplacés par des repères avant l'envoi, puis rétablis ici ;
- les montants et pourcentages absents des calculs sont signalés à l'agent.
"""

import json
import os
import re
import sys

from pydantic import ValidationError

from . import graphe
from .coherence import cle, comme_dossier
from .decision import evaluer
from .schemas import Demande

MODELE = "claude-opus-5-6"
TOURS_MAXIMUM = 6
IDENTITE = ("nom", "numero_piece", "telephone", "piece_garant")
MODIFIABLES = {
    "montant": "Montant demandé, en FCFA", "duree_mois": "Durée en mois (entier)",
    "taux_annuel": "Taux nominal annuel, 0.18 pour 18 %", "frais_dossier": "Frais de dossier, en FCFA",
    "assurance_mensuelle": "Assurance par mois, en FCFA", "charges_credits": "Autres mensualités, en FCFA",
    "revenu_justifie": "Revenu mensuel constaté sur pièces, en FCFA",
}
OUTIL = {
    "name": "simuler",
    "description": "Recalcule la recommandation du moteur de règles pour une variante de ce dossier, sans rien "
                   "enregistrer. À utiliser pour toute question « et si », et avant d'affirmer qu'un changement "
                   "modifierait le résultat. Ne fournir que les champs à changer.",
    "input_schema": {
        "type": "object", "additionalProperties": False,
        "properties": {n: {"type": "integer" if n == "duree_mois" else "number", "description": d}
                       for n, d in MODIFIABLES.items()}
                      | {"garantie": {"type": "string", "enum": ["aucune", "garant", "co_emprunteur"]}},
    },
}
CONSIGNES = """Tu es le Copilot de CrediGuard AI. Tu aides un agent de crédit d'une institution de microfinance \
à comprendre un dossier déjà évalué par un moteur de règles et un score statistique.

Ton rôle :
- Expliquer, résumer, simuler, rédiger. La décision appartient à l'agent : ne dis pas d'approuver ou de rejeter, \
présente la recommandation comme celle du moteur, et indique ce qu'il reste à vérifier.
- T'appuyer uniquement sur les données fournies et sur l'outil simuler. Si l'information n'y est pas, dis-le. \
Reprends les chiffres tels quels.
- Citer le code de la règle ou du contrôle concerné, par exemple (R1) ou (C7), et le seuil de la politique appliquée.

À savoir sur les données :
- Le score vient de crédits allemands des années 1970. Il classe les dossiers entre eux ; ce n'est pas une \
probabilité de défaut, et il ne vaut pas preuve pour un emprunteur burkinabè. Rappelle-le si le score pèse dans ta réponse.
- Les contrôles de cohérence (C1 à C9) sont des signaux à vérifier, pas des preuves de fraude. N'accuse personne.
- Un effet positif d'un facteur augmente le risque, un effet négatif le réduit.
- Les personnes sont désignées par des repères comme [DEMANDEUR] ou [PERSONNE_1]. Recopie-les à l'identique ; \
le logiciel les remplacera par les noms.
- Les règles R1 (usure) et R2 (âge) sont légales, sans dérogation. Pour les autres règles bloquantes, un responsable peut déroger.

Forme : en français simple, réponse d'abord, sans Markdown (ni #, ni **, ni tableau) ; des tirets pour les listes. \
Cinq phrases environ, sauf pour un rapport. Un rapport comporte : Objet, Situation financière, Règles, Risque et \
cohérence, Points à vérifier, Recommandation du moteur."""


class CopilotRefuse(Exception):
    """La demande n'est pas permise pour ce dossier."""


class CopilotIndisponible(Exception):
    """Service désactivé, mal configuré ou en panne."""


class Masque:
    """Remplace les identités par des repères, et inversement."""

    def __init__(self, demande: dict, personnes: list[dict]):
        self.reperes: dict[str, str] = {}   # pièce normalisée -> repère
        self.affichage: dict[str, str] = {}  # repère -> nom à montrer à l'agent
        secrets = []
        numero = 0
        for p in [{"piece": cle(demande["numero_piece"]), "nom": demande["nom"]}, *personnes]:
            if p["piece"] in self.reperes:
                continue
            repere = f"[PERSONNE_{numero}]" if numero else "[DEMANDEUR]"
            numero += 1
            self.reperes[p["piece"]] = repere
            self.affichage[repere] = p["nom"] or f"la personne de pièce {p['piece']}"
            secrets += [(p["nom"], repere), (p["piece"], repere)]
        secrets += [(demande["numero_piece"], "[DEMANDEUR]"), (demande["telephone"], "[TÉLÉPHONE]")]
        if demande["piece_garant"]:
            secrets.append((demande["piece_garant"], self.reperes.get(cle(demande["piece_garant"]), "[GARANT]")))
        # Les plus longs d'abord ; espaces et tirets facultatifs, pour reconnaître les variantes d'écriture.
        self.motifs = [(re.compile(r"[\s.-]*".join(map(re.escape, re.sub(r"[\s.-]", "", s))), re.IGNORECASE), r)
                       for s, r in sorted(secrets, key=lambda x: -len(x[0] or "")) if s]

    def cacher(self, texte: str) -> str:
        for motif, repere in self.motifs:
            texte = motif.sub(repere, texte)
        return texte

    def montrer(self, texte: str) -> str:
        for repere, nom in self.affichage.items():
            texte = texte.replace(repere, nom)
        return texte


def resumer(resultat: dict) -> dict:
    """Résultat du moteur, sans les données techniques."""
    return {c: resultat[c] for c in ("recommandation", "motifs", "risque", "regles", "coherence", "chiffres")}


def nombres(valeur) -> set[float]:
    """Tous les nombres d'une structure, et ceux cités dans ses textes."""
    if isinstance(valeur, bool) or valeur is None:
        return set()
    if isinstance(valeur, (int, float)):
        return {float(valeur), 100 * float(valeur)}  # 0,18 s'écrit aussi 18 %
    if isinstance(valeur, str):
        return {lire_nombre(n) for n in re.findall(NOMBRE, valeur)}
    return set().union(*map(nombres, valeur.values() if isinstance(valeur, dict) else valeur))


NOMBRE = r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?"


def lire_nombre(texte: str) -> float:
    return float(re.sub(r"[ \u00a0\u202f]", "", texte).replace(",", "."))


def chiffres_non_verifies(texte: str, sources: set[float]) -> list[str]:
    """Montants et pourcentages du texte qui ne correspondent, à l'arrondi près, à aucune valeur connue."""
    suspects = []
    for m in re.finditer(rf"(?<![\d,.])({NOMBRE})[ \u00a0\u202f]*(%|FCFA)", texte):
        n = lire_nombre(m[1])
        decimales = len(m[1].partition(",")[2] or m[1].partition(".")[2])
        # Le franc peut être arrondi au plus proche ou vers le bas ; le pourcentage, à la décimale affichée.
        ecart = 1 if m[2] == "FCFA" else 0.51 * 10 ** -decimales
        if not any(abs(abs(s) - n) <= ecart for s in sources) and m[0] not in suspects:
            suspects.append(m[0])
    return suspects


def est_fictif(piece: str) -> bool:
    return piece.startswith("FICTIF")


class Copilot:
    def __init__(self, modele, politique: dict, client=None):
        self.modele, self.politique, self._client = modele, politique, client
        self.actif = client is not None or os.environ.get("CREDIGUARD_COPILOT") == "1"

    def client(self):
        if not self.actif:
            raise CopilotIndisponible("Le Copilot est désactivé. Voir « Activer le Copilot » dans le README.")
        if self._client is None:
            try:
                import anthropic  # facultatif et lent à charger : seulement au premier usage
            except ImportError as e:
                raise CopilotIndisponible("Il manque un paquet : pip install -r requirements-copilot.txt") from e
            self._client = anthropic.Anthropic(timeout=120, max_retries=1)
        return self._client

    def repondre(self, evaluation: dict, voisins: list[dict], question: str, historique: list[dict]) -> dict:
        """`voisins` : dossiers liés, celui-ci exclu. `historique` : échanges précédents, {auteur, texte}."""
        client = self.client()
        demande = Demande(**evaluation["demande"])
        reseau = graphe.decrire(cle(demande.numero_piece), [*voisins, comme_dossier(demande)])
        # Les personnes liées par téléphone n'apparaissent pas dans le réseau mais comptent dans les contrôles.
        autres = [{"piece": v["piece"], "nom": v["demande"]["nom"]} for v in voisins]
        personnes = reseau["personnes"] + autres
        if not all(est_fictif(p["piece"]) for p in [{"piece": cle(demande.numero_piece)}, *personnes]):
            raise CopilotRefuse("Le Copilot n'accepte que les dossiers fictifs, dont toutes les pièces commencent par "
                                "FICTIF : les données partent vers un service en ligne.")
        masque = Masque(evaluation["demande"], personnes)
        contexte = {
            "demande": {c: v for c, v in evaluation["demande"].items() if c not in IDENTITE},
            "resultat": resumer(evaluation["resultat"]), "politique_appliquee": evaluation["resultat"]["politique"],
            "decision_agent": evaluation["avis"][-1]["decision"] if evaluation["avis"] else "en attente",
            "garanties": {
                "personnes": [{"repere": masque.reperes[p["piece"]], "montant_dossiers_actifs": p["montant"],
                               "nombre_de_personnes_garanties": p["garantit"]} for p in reseau["personnes"]],
                "liens": [{"garant": masque.reperes[x["garant"]], "emprunteur": masque.reperes[x["emprunteur"]]}
                          for x in reseau["liens"]],
                "cercle": [masque.reperes[p] for p in reseau["cercle"]],
                "exposition_totale": reseau["exposition"]},
        }
        messages = [{"role": "user", "content": "Dossier à commenter :\n" + json.dumps(contexte, ensure_ascii=False)},
                    {"role": "assistant", "content": "Dossier lu. Quelle est votre question ?"}]
        messages += [{"role": "user" if h["auteur"] == "agent" else "assistant", "content": masque.cacher(h["texte"])}
                     for h in historique]
        messages.append({"role": "user", "content": masque.cacher(question)})
        sources, simulations = nombres(contexte) | nombres([m["content"] for m in messages[2:] if m["role"] == "user"]), 0

        for _ in range(TOURS_MAXIMUM):
            reponse = self._appeler(client, messages)
            if reponse.stop_reason == "end_turn":
                texte = "\n".join(b.text for b in reponse.content if b.type == "text").strip()
                if not texte:
                    raise CopilotIndisponible("Le modèle n'a rien répondu. Réessayez.")
                return {"reponse": masque.montrer(texte), "simulations": simulations,
                        "chiffres_non_verifies": chiffres_non_verifies(texte, sources), "modele": reponse.model}
            if reponse.stop_reason == "refusal":
                raise CopilotIndisponible("Le modèle a refusé cette question. Reformulez-la.")
            # Un arrêt pour une autre raison peut laisser un appel d'outil incomplet : on ne l'exécute pas.
            if reponse.stop_reason != "tool_use":
                raise CopilotIndisponible("Réponse interrompue. Réessayez avec une question plus courte.")
            messages.append({"role": "assistant", "content": reponse.content})
            retours = []
            for b in reponse.content:
                if b.type != "tool_use":
                    continue
                sortie, erreur = self._simuler(b.name, b.input, demande, voisins)
                sources |= nombres(sortie)
                simulations += not erreur
                retours.append({"type": "tool_result", "tool_use_id": b.id, "is_error": erreur,
                                "content": json.dumps(sortie, ensure_ascii=False)})
            messages.append({"role": "user", "content": retours})
        raise CopilotIndisponible("Trop de simulations pour une seule question. Précisez-la.")

    def _simuler(self, nom: str, changements, demande: Demande, voisins: list[dict]) -> tuple[dict, bool]:
        if nom != "simuler" or not isinstance(changements, dict):
            return {"erreur": "Outil inconnu ou paramètres illisibles."}, True
        if interdits := set(changements) - set(OUTIL["input_schema"]["properties"]):
            return {"erreur": f"Champs non modifiables : {', '.join(sorted(interdits))}."}, True
        try:
            variante = Demande(**(demande.model_dump() | changements))
        except ValidationError as e:
            # Sans la saisie d'origine, qui contient l'identité.
            return {"erreur": "; ".join(f"{'.'.join(map(str, x['loc']))} : {x['msg']}" for x in e.errors())}, True
        return {"changements": changements, **resumer(evaluer(variante, voisins, self.modele, self.politique))}, False

    @staticmethod
    def _appeler(client, messages: list[dict]):
        try:
            return client.beta.messages.create(
                model=MODELE, max_tokens=16000, system=CONSIGNES, tools=[OUTIL], messages=messages,
                output_config={"effort": "medium"}, cache_control={"type": "ephemeral"},
                # Si un filtre de sécurité bloque à tort, le fournisseur réessaie avec un autre modèle Claude.
                betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        except Exception as e:
            if message := expliquer_erreur(e):
                raise CopilotIndisponible(message) from e
            raise


def expliquer_erreur(e: Exception) -> str | None:
    if (anthropic := sys.modules.get("anthropic")) is None:
        return None
    if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return "Clé d'accès au modèle refusée. Vérifiez-la."
    if isinstance(e, anthropic.RateLimitError):
        return "Trop de demandes au modèle. Réessayez dans une minute."
    if isinstance(e, anthropic.APIStatusError):
        return f"Le service du modèle a renvoyé une erreur ({e.status_code})."
    if isinstance(e, anthropic.APIConnectionError):
        return "Service du modèle injoignable. Vérifiez la connexion internet."
    if isinstance(e, anthropic.AnthropicError) or "authentication" in str(e):
        return "Aucune clé d'accès au modèle. Voir « Activer le Copilot » dans le README."
    return None
