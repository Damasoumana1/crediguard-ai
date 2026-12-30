"""API et page web. Lancer : uvicorn crediguard.api:app"""

import json
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse

from . import graphe
from .coherence import cle, comme_dossier
from .comptes import Comptes
from .copilot import Copilot, CopilotIndisponible, CopilotRefuse
from .decision import AvisRefuse, charger_politique, controler_avis, evaluer
from .journal import Journal, chemin_base
from .modele import CHEMIN, ModeleRisque
from .schemas import AvisAgent, Demande, Question

RACINE = Path(__file__).resolve().parent.parent


def creer_app(base: Path | str | None = None, client_copilot=None) -> FastAPI:
    modele, politique = ModeleRisque.charger(), charger_politique()
    journal, comptes = Journal(base or chemin_base()), Comptes(base or chemin_base())
    copilot = Copilot(modele, politique, client_copilot)

    def connecte(authorization: Annotated[str | None, Header(include_in_schema=False)] = None) -> dict:
        if (compte := comptes.depuis_entete(authorization)) is None:
            raise HTTPException(401, "Identifiant ou mot de passe incorrect.",
                                {"WWW-Authenticate": 'Basic realm="CrediGuard AI", charset="UTF-8"'})
        return compte

    Agent = Annotated[dict, Depends(connecte)]
    # La dépendance globale protège aussi toute route ajoutée plus tard.
    app = FastAPI(title="CrediGuard AI", version="1.2.0", dependencies=[Depends(connecte)])

    @app.get("/", include_in_schema=False)
    def page():
        return FileResponse(RACINE / "crediguard" / "static" / "index.html")

    @app.get("/api/moi")
    def moi(agent: Agent):
        return agent

    @app.post("/api/evaluations", status_code=201)
    def creer(demande: Demande, agent: Agent):
        """Évalue une demande et l'inscrit au journal."""
        return journal.enregistrer(demande.model_dump(), agent["nom"],
                                   lambda voisins: evaluer(demande, voisins, modele, politique))

    @app.post("/api/simulations")
    def simuler(demande: Demande, dossier: int | None = None):
        """Même calcul, sans rien enregistrer (scénarios « et si »).

        `dossier` : évaluation dont on simule une variante, à ne pas compter comme une autre demande."""
        return {"resultat": evaluer(demande, journal.voisins(demande.model_dump(), exclure=dossier), modele, politique)}

    @app.get("/api/evaluations")
    def lister():
        return journal.lister()

    @app.get("/api/evaluations/{identifiant}")
    def lire(identifiant: int):
        if (e := journal.lire(identifiant)) is None:
            raise HTTPException(404, "Évaluation introuvable.")
        return e

    @app.get("/api/evaluations/{identifiant}/graphe")
    def lire_graphe(identifiant: int):
        """Garanties autour du demandeur, à cet instant."""
        demande = Demande(**lire(identifiant)["demande"])
        return graphe.decrire(cle(demande.numero_piece), journal.voisins(demande.model_dump()) or [comme_dossier(demande)])

    @app.post("/api/evaluations/{identifiant}/avis", status_code=201)
    def donner_avis(identifiant: int, avis: AvisAgent, agent: Agent):
        """Décision finale de l'agent connecté, ajoutée au journal avec son motif."""
        try:
            e = journal.ajouter_avis(identifiant, agent, avis.decision, avis.motif, lambda evaluation, voisins:
                                     controler_avis(evaluation, voisins, agent, avis.decision, modele, politique))
        except AvisRefuse as refus:
            raise HTTPException(403, str(refus)) from refus
        if e is None:
            raise HTTPException(404, "Évaluation introuvable.")
        return e

    @app.get("/api/copilot")
    def etat_copilot():
        return {"actif": copilot.actif}

    @app.post("/api/evaluations/{identifiant}/copilot")
    def interroger_copilot(identifiant: int, corps: Question):
        """Question en langage naturel sur un dossier fictif. Ne modifie rien."""
        e = lire(identifiant)
        try:
            return copilot.repondre(e, journal.voisins(e["demande"], exclure=identifiant), corps.question,
                                    [h.model_dump() for h in corps.historique])
        except CopilotRefuse as refus:
            raise HTTPException(403, str(refus)) from refus
        except CopilotIndisponible as panne:
            raise HTTPException(503, str(panne)) from panne

    @app.get("/api/journal/verification")
    def verifier_journal(agent: Agent):
        """Contrôle d'intégrité du journal, réservé aux responsables."""
        if agent["role"] != "responsable":
            raise HTTPException(403, "Réservé aux responsables.")
        return journal.verifier()

    @app.get("/api/exemples")
    def exemples():
        """Demandes fictives pour la démonstration."""
        return json.loads((RACINE / "demo" / "exemples.json").read_text(encoding="utf-8"))

    @app.get("/api/modele")
    def fiche_modele():
        """Résultats de validation et politique en vigueur."""
        return {"evaluation": json.loads((CHEMIN.parent / "evaluation.json").read_text(encoding="utf-8")),
                "politique": politique}

    return app


app = creer_app()
