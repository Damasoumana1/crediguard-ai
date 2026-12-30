"""Entraîne le modèle, l'évalue et écrit artifacts/model.json et artifacts/evaluation.json.

    python training/train.py
"""

import inspect
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from joblib import Parallel, delayed
from sklearn.compose import make_column_transformer
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import RepeatedStratifiedKFold, StratifiedKFold, cross_val_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))
from crediguard.modele import ModeleRisque  # noqa: E402

GRAINE = 42
N_BOOTSTRAP = 200
SEUIL = 1 / 6  # accepter un mauvais dossier coûte 5 fois plus que refuser un bon

# nom CrediGuard : (colonne d'origine, {code : modalité})
VARIABLES = {
    "compte": ("laufkont", {1: "aucun", 2: "decouvert", 3: "solde_modeste", 4: "solde_confortable"}),
    "historique": ("moral", {0: "retards_passes", 1: "compte_critique", 2: "aucun_credit_ou_rembourses",
                             3: "credits_en_cours_a_jour", 4: "tous_rembourses_ici"}),
    "epargne": ("sparkont", {1: "aucune_ou_inconnue", 2: "faible", 3: "moyenne", 4: "bonne", 5: "elevee"}),
    "anciennete": ("beszeit", {1: "sans_activite", 2: "moins_1_an", 3: "1_a_4_ans", 4: "4_a_7_ans", 5: "plus_7_ans"}),
    "garantie": ("buerge", {1: "aucune", 2: "co_emprunteur", 3: "garant"}),
    "autres_credits": ("weitkred", {1: "banque", 2: "commerces", 3: "aucun"}),
}
SENSIBLES = ["famges", "gastarb", "alter", "pers", "telef"]


def charger() -> tuple[pd.DataFrame, pd.DataFrame, pd.Series]:
    brut = pd.read_csv(RACINE / "data" / "SouthGermanCredit.asc", sep=r"\s+")
    X = pd.DataFrame({"duree_mois": brut["laufzeit"]})
    for nom, (colonne, codes) in VARIABLES.items():
        X[nom] = brut[colonne].map(codes)
    assert not X.isna().any().any()
    return brut, X, 1 - brut["kredit"]  # 1 = mauvais remboursement


def pipeline(estimateur, colonnes, numeriques):
    categories = [c for c in colonnes if c not in numeriques]
    return make_pipeline(
        make_column_transformer(
            (StandardScaler(), numeriques),
            (OneHotEncoder(handle_unknown="ignore", sparse_output=False), categories),
        ),
        estimateur,
    )


def logistique():
    # scikit-learn 1.10 (Python 3.12 et plus) remplace C par alpha = 1 / C ; Python 3.11 s'arrête à la 1.9.
    force = 3.3
    nouveau = "alpha" in inspect.signature(LogisticRegression).parameters
    return LogisticRegression(max_iter=2000, **({"alpha": force} if nouveau else {"C": 1 / force}))


def coefficients(X, y, duree) -> dict:
    """Ajuste la régression et la réécrit autour d'un dossier moyen."""
    modalites = [(n, m) for n, (_, codes) in VARIABLES.items() for m in codes.values()]
    Z = np.column_stack(
        [(X["duree_mois"] - duree["moyenne"]) / duree["ecart_type"]] + [(X[n] == m) for n, m in modalites]
    ).astype(float)
    lr = logistique().fit(Z, y)
    sortie = {"duree_mois": float(lr.coef_[0][0])}
    for (n, m), c in zip(modalites, lr.coef_[0][1:]):
        sortie.setdefault(n, {})[m] = round(float(c), 5)
    return sortie | {"_constante": float(lr.intercept_[0])}


def construire(X, y, n_bootstrap, rng) -> dict:
    duree = {"moyenne": float(X["duree_mois"].mean()), "ecart_type": float(X["duree_mois"].std(ddof=0)),
             "min": int(X["duree_mois"].min()), "max": int(X["duree_mois"].max())}
    variables = {
        n: {"frequences": {m: float((X[n] == m).mean()) for m in codes.values()}}
        for n, (_, codes) in VARIABLES.items()
    }

    def ajuster(Xi, yi):
        c = coefficients(Xi, yi, duree)
        c["base"] = c.pop("_constante") + sum(
            f * c[n][m] for n in variables for m, f in variables[n]["frequences"].items()
        )
        return c

    tirages = [rng.integers(0, len(X), len(X)) for _ in range(n_bootstrap)]
    bootstrap = Parallel(n_jobs=-1)(delayed(ajuster)(X.iloc[i], y.iloc[i]) for i in tirages)
    return {
        "version": "1.0.0", "source": "South German Credit, UCI, doi:10.24432/C5QG88, CC BY 4.0",
        "niveau_intervalle": 0.80, "duree": duree, "variables": variables,
        "coefficients": ajuster(X, y), "bootstrap": bootstrap,
    }


def main():
    brut, X, y = charger()
    rng = np.random.default_rng(GRAINE)
    cv = RepeatedStratifiedKFold(n_splits=5, n_repeats=3, random_state=GRAINE)

    toutes = [c for c in brut if c != "kredit"]
    sans_sensibles = [c for c in toutes if c not in SENSIBLES]
    num = ["laufzeit", "hoehe", "alter"]
    essais = {
        "20 variables, régression logistique": (brut[toutes], logistique(), num),
        "15 variables, sans données personnelles sensibles": (brut[sans_sensibles], logistique(), num[:2]),
        "7 variables, régression logistique (retenu)": (X, logistique(), ["duree_mois"]),
        "7 variables, Random Forest": (X, RandomForestClassifier(200, min_samples_leaf=5, random_state=GRAINE), ["duree_mois"]),
        "7 variables, boosting": (X, HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, random_state=GRAINE), ["duree_mois"]),
    }
    comparaison = {}
    for nom, (donnees, est, numeriques) in essais.items():
        s = cross_val_score(pipeline(est, list(donnees), numeriques), donnees, y, cv=cv, scoring="roc_auc", n_jobs=-1)
        comparaison[nom] = {"auc": round(s.mean(), 3), "ecart_type": round(s.std(), 3)}
        print(f"{nom:55s} AUC {s.mean():.3f} ± {s.std():.3f}")

    # Évaluation du score et de la zone d'incertitude, sur des dossiers jamais vus à l'entraînement.
    p, haut, bas = np.zeros(len(X)), np.zeros(len(X)), np.zeros(len(X))
    for app, val in StratifiedKFold(5, shuffle=True, random_state=GRAINE).split(X, y):
        m = ModeleRisque(construire(X.iloc[app], y.iloc[app], 100, rng))
        for i in val:
            r = m.evaluer(X.iloc[i].to_dict())
            p[i], (bas[i], haut[i]) = r["score"], r["intervalle"]
    groupes = {"faible": haut < SEUIL, "incertain": (bas < SEUIL) & (haut >= SEUIL), "eleve": bas >= SEUIL}
    zones = {k: {"part": round(float(g.mean()), 3), "mauvais": round(float(y[g].mean()), 3)} for k, g in groupes.items()}
    evaluation = {
        "n": len(X), "taux_mauvais": float(y.mean()), "comparaison_auc": comparaison, "seuil": SEUIL,
        "auc_hors_echantillon": round(roc_auc_score(y, p), 3), "brier": round(brier_score_loss(y, p), 3),
        "brier_reference": round(brier_score_loss(y, np.full(len(y), y.mean())), 3), "zones": zones,
        "part_faible_par_age": {"moins de 26 ans": round(float(groupes["faible"][brut["alter"] < 26].mean()), 3),
                                "26 ans et plus": round(float(groupes["faible"][brut["alter"] >= 26].mean()), 3)},
        "mauvais_par_age": {"moins de 26 ans": round(float(y[brut["alter"] < 26].mean()), 3),
                            "26 ans et plus": round(float(y[brut["alter"] >= 26].mean()), 3)},
        "n_moins_26_ans": int((brut["alter"] < 26).sum()),
    }
    print(json.dumps({k: v for k, v in evaluation.items() if k != "comparaison_auc"}, indent=1, ensure_ascii=False))

    sorties = RACINE / "artifacts"
    sorties.mkdir(exist_ok=True)
    (sorties / "model.json").write_text(json.dumps(construire(X, y, N_BOOTSTRAP, rng), ensure_ascii=False), encoding="utf-8")
    (sorties / "evaluation.json").write_text(json.dumps(evaluation, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
