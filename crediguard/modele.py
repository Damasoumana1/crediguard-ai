"""Score de risque : régression logistique lue depuis artifacts/model.json.

Le modèle est stocké en JSON lisible : pas de pickle, pas besoin de scikit-learn
pour prédire, et chaque contribution au score se recalcule à la main.
"""

import hashlib
import json
import math
from pathlib import Path

CHEMIN = Path(__file__).resolve().parent.parent / "artifacts" / "model.json"


def sigmoide(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def quantile(valeurs: list[float], q: float) -> float:
    """Quantile par interpolation linéaire."""
    v = sorted(valeurs)
    pos = q * (len(v) - 1)
    bas = int(pos)
    haut = min(bas + 1, len(v) - 1)
    return v[bas] + (v[haut] - v[bas]) * (pos - bas)


class ModeleRisque:
    def __init__(self, contenu: dict):
        self.contenu = contenu
        self.empreinte = hashlib.sha256(json.dumps(contenu, sort_keys=True).encode()).hexdigest()[:16]
        self.version = contenu["version"]
        self.variables = contenu["variables"]
        self.duree = contenu["duree"]

    @classmethod
    def charger(cls, chemin: Path = CHEMIN) -> "ModeleRisque":
        return cls(json.loads(Path(chemin).read_text(encoding="utf-8")))

    def _effets(self, coefs: dict, nom: str) -> dict[str, float]:
        """Effet de chaque modalité par rapport au dossier moyen."""
        frequences = self.variables[nom]["frequences"]
        moyenne = sum(frequences[m] * coefs[nom][m] for m in frequences)
        return {m: coefs[nom][m] - moyenne for m in frequences}

    def _bornes(self, coefs: dict, profil: dict) -> tuple[float, float, dict]:
        """Logit minimal et maximal, et contributions.

        Une information inconnue compte pour un dossier moyen (contribution nulle),
        mais élargit les bornes à la meilleure et à la pire modalité possibles.
        """
        z = (profil["duree_mois"] - self.duree["moyenne"]) / self.duree["ecart_type"]
        contributions = {"duree_mois": coefs["duree_mois"] * z}
        # coefs["base"] est le logit d'un dossier moyen.
        bas = haut = coefs["base"] + contributions["duree_mois"]
        for nom in self.variables:
            effets = self._effets(coefs, nom)
            valeur = profil.get(nom)
            if valeur is None:
                contributions[nom] = 0.0
                bas += min(effets.values())
                haut += max(effets.values())
            else:
                contributions[nom] = effets[valeur]
                bas += effets[valeur]
                haut += effets[valeur]
        return bas, haut, contributions

    def evaluer(self, profil: dict) -> dict:
        _, _, contributions = self._bornes(self.contenu["coefficients"], profil)
        logit = self.contenu["coefficients"]["base"] + sum(contributions.values())
        bas, haut = [], []
        for coefs in self.contenu["bootstrap"]:
            b, h, _ = self._bornes(coefs, profil)
            bas.append(b)
            haut.append(h)
        marge = (1 - self.contenu["niveau_intervalle"]) / 2
        score = sigmoide(logit)
        return {
            "score": score,
            "intervalle": [
                min(score, sigmoide(quantile(bas, marge))),
                max(score, sigmoide(quantile(haut, 1 - marge))),
            ],
            "contributions": contributions,
            "inconnues": [n for n in self.variables if profil.get(n) is None],
            "hors_domaine": not self.duree["min"] <= profil["duree_mois"] <= self.duree["max"],
        }
