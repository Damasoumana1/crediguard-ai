import json
import math
import sqlite3
from datetime import timedelta
from types import SimpleNamespace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crediguard import finance, graphe, journal
from crediguard.api import creer_app
from crediguard.coherence import comme_dossier
from crediguard.comptes import Comptes
from crediguard.copilot import chiffres_non_verifies, nombres
from crediguard.decision import charger_politique, evaluer, niveau_risque
from crediguard.modele import ModeleRisque
from crediguard.schemas import Demande

EXEMPLES = json.loads((Path(__file__).parent.parent / "demo" / "exemples.json").read_text(encoding="utf-8"))
SOLIDE = EXEMPLES[0]["demande"]
MOTIF = "Visite de terrain concluante"
MODELE, POLITIQUE = ModeleRisque.charger(), charger_politique()


def dossier(demande, statut="en_attente"):
    """Un dossier tel que le journal le renvoie."""
    d = Demande(**demande)
    return comme_dossier(d) | {"statut": statut, "mensualite": finance.mensualite(d.montant, d.taux_annuel, d.duree_mois)}


def decider(passes=(), **changements):
    return evaluer(Demande(**(SOLIDE | changements)), [p if "statut" in p else dossier(p) for p in passes], MODELE, POLITIQUE)


def codes(resultat):
    return {c["code"] for c in resultat["coherence"]}


def statut(resultat, code):
    return next(r["statut"] for r in resultat["regles"] if r["code"] == code)


# --- Finance ---

def test_teg_exemple_du_guide():
    """Guide TEG de la microfinance ivoirienne : 2 000 000 FCFA sur 60 mois, 20 000 de
    frais, mensualité de 36 686 et assurance de 400, soit i = 0,39 % et TEG = 4,70 %.

    Le guide compte les jours réels, nous des mois égaux : 0,02 point d'écart admis."""
    i = finance.taux_periode(2_000_000 - 20_000, 36_686 + 400, 60)
    assert round(100 * i, 2) == 0.39
    assert 12 * i == pytest.approx(0.0470, abs=2e-4)


def test_teg_sans_frais_egale_le_taux_nominal():
    assert finance.teg(500_000, 0.24, 12) == pytest.approx(0.24)
    assert finance.teg(500_000, 0, 10) == pytest.approx(0, abs=1e-9)


def test_montant_financable_est_l_inverse_de_la_mensualite():
    assert finance.montant_financable(finance.mensualite(750_000, 0.2, 18), 0.2, 18) == pytest.approx(750_000)


# --- Règles ---

@pytest.mark.parametrize("changement, code, attendu", [
    ({"taux_annuel": 0.24, "frais_dossier": 0, "assurance_mensuelle": 0}, "R1", "ok"),
    ({"taux_annuel": 0.24, "frais_dossier": 1000, "assurance_mensuelle": 0}, "R1", "bloquant"),
    ({"age": 17}, "R2", "bloquant"),
    ({"age": 18}, "R2", "ok"),
    ({"charges_credits": 30_000}, "R3", "alerte"),
    ({"charges_credits": 90_000}, "R3", "bloquant"),
    ({"revenu_justifie": 80_000}, "R3", "bloquant"),
    ({"revenu_declare": None, "revenu_justifie": None}, "R3", "alerte"),
    ({"impaye_en_cours": True}, "R4", "bloquant"),
    ({"impaye_en_cours": None}, "R4", "alerte"),
    ({"montant": 1_000_001}, "R5", "alerte"),
    ({"montant": 1_000_001, "garantie": "garant"}, "R5", "ok"),
])
def test_regles(changement, code, attendu):
    assert statut(decider(**changement), code) == attendu


def test_montant_maximal_respecte_le_plafond_d_effort():
    maximum = decider()["chiffres"]["montant_maximal"]
    assert decider(montant=maximum)["chiffres"]["effort"] == pytest.approx(0.33)


# --- Modèle ---

def test_contributions_redonnent_le_score():
    risque = decider()["risque"]
    logit = MODELE.contenu["coefficients"]["base"] + sum(f["effet"] for f in risque["facteurs"])
    assert 1 / (1 + math.exp(-logit)) == pytest.approx(risque["score"])


def test_information_inconnue_elargit_l_intervalle():
    connu, inconnu = decider()["risque"], decider(historique=None)["risque"]
    largeur = lambda r: r["intervalle"][1] - r["intervalle"][0]  # noqa: E731
    assert largeur(inconnu) > largeur(connu)
    assert next(f["effet"] for f in inconnu["facteurs"] if f["variable"] == "historique") == 0


def test_identite_et_age_ne_changent_pas_le_score():
    assert decider(age=60, nom="Autre Nom")["risque"] == decider()["risque"]


def test_niveaux_de_risque():
    assert niveau_risque([0.05, 0.10], 1 / 6) == "faible"
    assert niveau_risque([0.10, 0.20], 1 / 6) == "incertain"
    assert niveau_risque([0.20, 0.30], 1 / 6) == "eleve"


# --- Cohérence ---

def test_signaux_internes():
    assert codes(decider(revenu_declare=400_000)) == {"C1"}
    assert codes(decider(garantie="garant")) == {"C2"}
    assert codes(decider(garantie="garant", piece_garant="fictif 0001")) == {"C3"}


def test_signaux_entre_dossiers():
    autre = SOLIDE | {"nom": "Bila Test", "numero_piece": "B-2", "telephone": "70000000"}
    assert codes(decider([dossier(SOLIDE, "clos")])) == set(), "une nouvelle demande après un dossier clos est normale"
    assert codes(decider([dossier(SOLIDE, "clos")], nom="EXEMPLE Awa")) == set()
    assert codes(decider([autre | {"numero_piece": "FICTIF 0001"}])) == {"C4", "C8"}
    assert codes(decider([autre | {"telephone": SOLIDE["telephone"]}])) == {"C5"}
    garantie = {"garantie": "garant", "piece_garant": "G-1"}
    tiers = [autre | garantie, autre | garantie | {"numero_piece": "B-3"}]
    assert codes(decider(tiers, **garantie)) == {"C6"}
    assert codes(decider(tiers[:1], **garantie)) == set()
    croise = [autre | {"piece_garant": SOLIDE["numero_piece"], "garantie": "garant"}]
    assert codes(decider(croise, garantie="garant", piece_garant="B-2")) == {"C7"}


# --- Décision ---

def test_les_exemples_couvrent_les_trois_issues():
    assert [evaluer(Demande(**e["demande"]), [], MODELE, POLITIQUE)["recommandation"] for e in EXEMPLES] == [
        "APPROBATION", "REVISION_HUMAINE", "REJET", "REVISION_HUMAINE", "REVISION_HUMAINE",
        "APPROBATION", "APPROBATION", "APPROBATION"], "le cercle ne se voit qu'une fois les trois dossiers enregistrés"


def test_le_modele_seul_ne_rejette_jamais():
    pire = {"compte": "aucun", "historique": "retards_passes", "epargne": "aucune_ou_inconnue",
            "anciennete": "moins_1_an", "autres_credits": "banque"}
    r = decider(**pire)
    assert r["risque"]["niveau"] == "eleve" and r["recommandation"] == "REVISION_HUMAINE"


def test_duree_hors_donnees_d_entrainement():
    assert decider(duree_mois=2)["recommandation"] != "APPROBATION"


# --- API ---

class FauxModele:
    """Remplace le service en ligne : note les requêtes et rend les réponses préparées."""

    def __init__(self):
        self.requetes, self.reponses = [], []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **requete):
        self.requetes.append(json.loads(json.dumps(requete, default=vars)))
        return self.reponses.pop(0)

    def dira(self, texte, arret="end_turn"):
        self.reponses.append(SimpleNamespace(stop_reason=arret, model="faux", content=[SimpleNamespace(type="text", text=texte)]))

    def simulera(self, arret="tool_use", **changements):
        self.reponses.append(SimpleNamespace(stop_reason=arret, model="faux", content=[
            SimpleNamespace(type="tool_use", id="t1", name="simuler", input=changements)]))


@pytest.fixture
def base(tmp_path):
    return tmp_path / "test.db"


@pytest.fixture
def faux_modele():
    return FauxModele()


@pytest.fixture
def client(base, faux_modele):
    """Connecté comme agent ; `client.chef` est l'identité d'un responsable."""
    app, comptes = creer_app(base, faux_modele), Comptes(base)
    comptes.enregistrer("agent", "mot de passe é", "agent")
    comptes.enregistrer("chef", "autre mot de passe", "responsable")
    c = TestClient(app)
    c.auth = ("agent", "mot de passe é".encode())
    c.chef = ("chef", "autre mot de passe")
    return c


def evaluer_api(client, **changements):
    r = client.post("/api/evaluations", json=SOLIDE | changements)
    assert r.status_code == 201, r.text
    return r.json()


def aviser(client, e, decision, auth=None):
    options = {"auth": auth} if auth else {}
    return client.post(f"/api/evaluations/{e['id']}/avis", json={"decision": decision, "motif": MOTIF}, **options)


def test_parcours_complet(client):
    cree = client.post("/api/evaluations", json=SOLIDE)
    assert cree.status_code == 201
    e = cree.json()
    assert e["resultat"]["recommandation"] == "APPROBATION" and e["avis"] == []
    avis = {"decision": "REJET", "motif": MOTIF}
    apres = client.post(f"/api/evaluations/{e['id']}/avis", json=avis).json()
    assert (apres["avis"][0]["decision"], apres["avis"][0]["agent"]) == ("REJET", "agent")
    assert apres["resultat"] == e["resultat"], "la recommandation d'origine reste intacte"
    assert client.get("/api/evaluations").json()[0]["decision"] == "REJET"


def test_simulation_non_enregistree(client):
    assert client.post("/api/simulations", json=SOLIDE).status_code == 200
    assert client.get("/api/evaluations").json() == []


@pytest.mark.parametrize("changement", [
    {"montant": -1}, {"duree_mois": 0}, {"compte": "autre"}, {"frais_dossier": 600_000},
    {"telephone": "abc"}, {"revenu_declare": 1e-300}, {"numero_piece": "---"}, {"champ_inconnu": 1},
])
def test_saisies_refusees(client, changement):
    assert client.post("/api/evaluations", json=SOLIDE | changement).status_code == 422


def test_ressources(client):
    assert client.get("/api/evaluations/999").status_code == 404
    assert client.post("/api/evaluations/999/avis", json={"decision": "REJET", "motif": MOTIF}).status_code == 404
    assert "CrediGuard" in client.get("/").text
    assert client.get("/api/modele").json()["evaluation"]["n"] == 1000
    assert len(client.get("/api/exemples").json()) == 8


# --- Failles relevées par l'audit du 30/12/2026 ---

def test_revenu_sans_justificatif_n_est_jamais_approuve():
    for revenu in (220_000, 1_100_000):
        r = decider(revenu_justifie=None, revenu_declare=revenu)
        assert r["recommandation"] == "REVISION_HUMAINE"
        assert any("sans justificatif" in m for m in r["motifs"])
    assert statut(decider(revenu_justifie=None, revenu_declare=60_000), "R3") == "bloquant"


def test_credits_deja_accordes_cumules():
    accorde = dossier(SOLIDE, "approuve")
    assert statut(decider([accorde]), "R3") == "bloquant", "deux mensualités dépassent la moitié du revenu"
    riche = {"revenu_declare": 2_000_000, "revenu_justifie": 2_000_000}
    assert statut(decider([accorde], **riche), "R5") == "alerte", "le seuil de garantie porte sur le total"
    # Des charges déjà déclarées ne sont pas comptées deux fois.
    declare = decider([accorde], charges_credits=accorde["mensualite"], **riche)
    assert declare["chiffres"]["effort"] == pytest.approx(decider([accorde], **riche)["chiffres"]["effort"])


def test_demandes_en_serie_signalees(client):
    premiere = evaluer_api(client)
    assert premiere["resultat"]["recommandation"] == "APPROBATION"
    seconde = evaluer_api(client)
    assert codes(seconde["resultat"]) == {"C8"}
    # Le premier crédit accordé, le second dépasse la capacité : l'agent ne peut plus l'approuver.
    assert aviser(client, premiere, "APPROBATION").status_code == 201
    assert aviser(client, seconde, "APPROBATION").status_code == 403
    assert aviser(client, seconde, "APPROBATION", client.chef).status_code == 201


def test_usure_et_minorite_sans_derogation(client):
    for changement in ({"taux_annuel": 0.6}, {"age": 17}):
        e = evaluer_api(client, **changement)
        for auth in (None, client.chef):
            r = aviser(client, e, "APPROBATION", auth)
            assert r.status_code == 403 and "loi" in r.json()["detail"]
        assert client.get(f"/api/evaluations/{e['id']}").json()["avis"] == []
        assert aviser(client, e, "REJET").status_code == 201


def test_derogation_et_revision_reservees_au_responsable(client):
    e = evaluer_api(client, impaye_en_cours=True)
    assert aviser(client, e, "APPROBATION").status_code == 403
    assert aviser(client, e, "APPROBATION", client.chef).status_code == 201
    assert aviser(client, e, "REJET").status_code == 403, "un agent ne renverse pas un responsable"


@pytest.mark.parametrize("motif", ["aaaaa", "aaaaaaaaaaaaaaaaaaaa", "ok ok ok ok ok ok ok ok", "    "])
def test_motif_vide_de_sens_refuse(client, motif):
    e = evaluer_api(client)
    assert client.post(f"/api/evaluations/{e['id']}/avis", json={"decision": "REJET", "motif": motif}).status_code == 422


def test_connexion_obligatoire(client, base):
    anonyme = TestClient(client.app)
    for chemin in ("/", "/api/moi", "/api/evaluations", "/api/evaluations/1", "/api/evaluations/1/graphe", "/api/exemples",
                   "/api/modele", "/api/journal/verification"):
        assert anonyme.get(chemin).status_code == 401, chemin
    assert anonyme.post("/api/evaluations", json=SOLIDE).status_code == 401
    assert anonyme.post("/api/simulations", json=SOLIDE).status_code == 401
    for auth in (("agent", "faux"), ("inconnu", "mot de passe")):
        assert anonyme.get("/api/moi", auth=auth).status_code == 401
    for entete in ("Basic", "Basic %%%", "Basic YWdlbnQ=", "Bearer x"):
        assert anonyme.get("/api/moi", headers={"Authorization": entete}).status_code == 401
    assert client.get("/api/moi").json() == {"nom": "agent", "role": "agent"}
    assert b"mot de passe" not in base.read_bytes()


def test_journal_inalterable_et_verifiable(client, base):
    evaluer_api(client)
    evaluer_api(client, nom="Bila Test", numero_piece="B-2", telephone="70000000")
    aviser(client, {"id": 1}, "REJET")
    assert client.get("/api/journal/verification").status_code == 403
    verifier = lambda: client.get("/api/journal/verification", auth=client.chef).json()  # noqa: E731
    assert verifier()["intact"]
    c = sqlite3.connect(base)
    for requete in ("UPDATE evaluations SET auteur = 'x'", "DELETE FROM avis"):
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(requete)
    # Même en retirant les protections, l'altération se voit.
    c.execute("DROP TRIGGER evaluations_UPDATE")
    c.execute("UPDATE evaluations SET auteur = 'x' WHERE id = 1")
    c.commit()
    c.close()
    assert verifier()["anomalies"] == ["evaluations n° 1"]


def test_seuils_appliques_conserves(client):
    assert evaluer_api(client)["resultat"]["politique"] == POLITIQUE


def test_ancienne_base_refusee_sans_modification(tmp_path):
    ancienne = tmp_path / "ancienne.db"
    c = sqlite3.connect(ancienne)
    c.execute("CREATE TABLE evaluations (id INTEGER PRIMARY KEY, date TEXT, demande TEXT, resultat TEXT)")
    c.commit()
    c.close()
    avant = ancienne.read_bytes()
    with pytest.raises(RuntimeError, match="ancienne version"):
        journal.Journal(ancienne)
    assert ancienne.read_bytes() == avant


def test_annuler_une_faute_de_frappe(client):
    erreur = evaluer_api(client, nom="Awa Exempel")
    assert "C4" in codes(evaluer_api(client)["resultat"])
    for identifiant in (erreur["id"], 2):
        assert aviser(client, {"id": identifiant}, "ANNULATION").status_code == 201
    assert evaluer_api(client)["resultat"]["recommandation"] == "APPROBATION"


def test_credit_echu_ne_compte_plus():
    recent, ancien = (journal.maintenant() - timedelta(days=j) for j in (30, 400))
    assert journal.statut_dossier("APPROBATION", "APPROBATION", recent.isoformat(), 12) == "approuve"
    assert journal.statut_dossier("APPROBATION", "APPROBATION", ancien.isoformat(), 12) == "clos"


def test_taux_presque_nul():
    assert finance.mensualite(600_000, 1e-18, 12) == pytest.approx(50_000)
    assert finance.teg(600_000, 1e-18, 12) == pytest.approx(0, abs=1e-9)


# --- Graphe des garanties ---

def personne(n, garant=None, **autres):
    return {"nom": f"P{n} Test", "numero_piece": f"P-{n}", "telephone": f"700000{n:02d}",
            "garantie": "garant" if garant else "aucune", "piece_garant": f"P-{garant}" if garant else None} | autres


@pytest.mark.parametrize("taille", [2, 3, 6])
def test_cercle_de_garants(client, taille):
    dossiers = [evaluer_api(client, **personne(n, n % taille + 1, montant=100_000, frais_dossier=0, assurance_mensuelle=0)) for n in range(1, taille + 1)]
    assert [("C7" in codes(e["resultat"])) for e in dossiers] == [False] * (taille - 1) + [True]
    g = client.get("/api/evaluations/1/graphe").json()
    assert g["cercle"] == [f"P{n}" for n in range(1, taille + 1)]
    assert len(g["liens"]) == taille and all(x["dans_cercle"] for x in g["liens"])


def test_chaine_sans_cercle():
    dossiers = [dossier(SOLIDE | personne(n, n + 1)) for n in range(1, 5)]
    assert graphe.cercle("P1", graphe.garanties(dossiers)) == []
    assert graphe.groupe("P3", graphe.garanties(dossiers)) == {"P3": 0, "P2": 1, "P4": 1, "P1": 2, "P5": 2}


def test_groupe_tres_expose(client):
    """Quatre emprunteurs en chaîne : chacun est sous les seuils, le groupe ne l'est pas."""
    resultats = [evaluer_api(client, **personne(n, n + 1, montant=900_000, revenu_declare=400_000, revenu_justifie=400_000))
                 for n in range(1, 5)]
    assert ["C9" in codes(e["resultat"]) for e in resultats] == [False, False, False, True]
    aviser(client, resultats[1], "REJET")
    assert client.get("/api/evaluations/1/graphe").json()["emprunteurs"] == 1, "un dossier rejeté rompt la chaîne"


def test_simulation_d_une_variante_du_dossier(client):
    e = evaluer_api(client)
    seule = client.post(f"/api/simulations?dossier={e['id']}", json=SOLIDE).json()["resultat"]
    assert codes(seule) == set()
    assert codes(client.post("/api/simulations", json=SOLIDE).json()["resultat"]) == {"C8"}


# --- Copilot ---

def questionner(client, identifiant=1, question="Explique la recommandation.", **corps):
    return client.post(f"/api/evaluations/{identifiant}/copilot", json={"question": question, **corps})


def test_copilot_masque_les_identites(client, faux_modele):
    cercle = [e["demande"] for e in EXEMPLES[5:]]
    for d in cercle:
        evaluer_api(client, **d)
    faux_modele.dira("[DEMANDEUR] est garanti par [PERSONNE_1] (C7).")
    demandeur = cercle[2]
    r = questionner(client, 3, f"Que dire de {demandeur['nom'].upper()}, pièce fictif 0013, tél. {demandeur['telephone']} ?",
                    historique=[{"auteur": "agent", "texte": "Et Adama Exemple ?"}, {"auteur": "copilot", "texte": "Adama Exemple va bien."}])
    assert r.json()["reponse"] == "Clarisse Exemple est garanti par Adama Exemple (C7)."
    envoye = json.dumps(faux_modele.requetes, ensure_ascii=False).lower()
    for d in cercle:
        for secret in (d["nom"], d["numero_piece"], d["numero_piece"].replace("-", ""), d["telephone"], d["telephone"].replace(" ", "")):
            assert secret.lower() not in envoye
    assert "[personne_1]" in envoye and '"agent"' not in envoye


def test_copilot_reserve_aux_dossiers_fictifs(client, faux_modele):
    evaluer_api(client, numero_piece="B-1", telephone="70000001")
    evaluer_api(client, garantie="garant", piece_garant="B-7")
    for identifiant in (1, 2):
        r = questionner(client, identifiant)
        assert r.status_code == 403 and "fictifs" in r.json()["detail"]
    assert faux_modele.requetes == []


def test_copilot_simule_sans_enregistrer(client, faux_modele):
    evaluer_api(client, montant=1_500_000)
    faux_modele.simulera(montant=600_000)
    faux_modele.dira("À 600 000 FCFA, le moteur recommande l'approbation.")
    r = questionner(client).json()
    assert r["simulations"] == 1 and r["chiffres_non_verifies"] == []
    retour = faux_modele.requetes[1]["messages"][-1]["content"][0]
    assert not retour["is_error"] and json.loads(retour["content"])["recommandation"] == "APPROBATION"
    assert len(client.get("/api/evaluations").json()) == 1
    assert client.get("/api/evaluations/1").json()["avis"] == []


@pytest.mark.parametrize("changements", [{"montant": -5}, {"nom": "Autre"}, {"numero_piece": "X-1"}, {"duree_mois": "douze"}])
def test_copilot_simulation_invalide(client, faux_modele, changements):
    evaluer_api(client)
    faux_modele.simulera(**changements)
    faux_modele.dira("Simulation impossible.")
    assert questionner(client).json()["simulations"] == 0
    retour = faux_modele.requetes[1]["messages"][-1]["content"][0]
    assert retour["is_error"] and SOLIDE["nom"] not in retour["content"]


@pytest.mark.parametrize("arret", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_copilot_reponse_interrompue(client, faux_modele, arret):
    evaluer_api(client)
    faux_modele.simulera(arret, montant=1000)
    assert questionner(client).status_code == 503
    assert len(faux_modele.requetes) == 1, "aucun outil exécuté sur une réponse incomplète"


def test_copilot_boucle_limitee(client, faux_modele):
    evaluer_api(client)
    for _ in range(20):
        faux_modele.simulera(montant=500_000)
    assert questionner(client).status_code == 503
    assert len(faux_modele.requetes) == 6


def test_copilot_signale_les_chiffres_inventes(client, faux_modele):
    evaluer_api(client)
    faux_modele.dira("Mensualité de 55 507 FCFA, TEG de 23,0 %, plafond de 24 %, mais défaut probable à 87 % et perte de 123 456 FCFA.")
    assert questionner(client).json()["chiffres_non_verifies"] == ["87 %", "123 456 FCFA"]


def test_lecture_des_nombres():
    assert nombres("de 1 800 000 FCFA à 24,5 %") == {1_800_000, 24.5}
    assert chiffres_non_verifies("26,4 % puis 26 % puis 27 %", {26.43}) == ["27 %"]


def test_copilot_desactive_par_defaut(base):
    app = creer_app(base)
    Comptes(base).enregistrer("agent", "mot de passe")
    c = TestClient(app)
    c.auth = ("agent", "mot de passe")
    evaluer_api(c)
    assert c.get("/api/copilot").json() == {"actif": False}
    assert questionner(c).status_code == 503
    assert TestClient(app).post("/api/evaluations/1/copilot", json={"question": "Explique"}).status_code == 401
