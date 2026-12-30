"""Graphe des garanties : qui garantit qui, à partir des dossiers actifs.

Un lien va du garant vers l'emprunteur. Une personne est repérée par sa pièce d'identité.
"""

from collections import defaultdict, deque

ACTIFS = ("approuve", "en_attente")


def garanties(dossiers: list[dict]) -> dict[str, set[str]]:
    """emprunteur -> ses garants, hors auto-garantie (contrôle C3)."""
    liens = defaultdict(set)
    for d in dossiers:
        if d["statut"] in ACTIFS and d["garant"] and d["garant"] != d["piece"]:
            liens[d["piece"]].add(d["garant"])
    return liens


def cercle(depart: str, liens: dict[str, set[str]]) -> list[str]:
    """Plus court cercle passant par `depart` : lui, son garant, le garant de celui-ci, etc. Vide sinon."""
    precedent, file = {}, deque([depart])
    while file:
        personne = file.popleft()
        for garant in sorted(liens.get(personne, ())):
            if garant == depart:
                chemin = [personne]
                while chemin[-1] != depart:
                    chemin.append(precedent[chemin[-1]])
                return chemin[::-1]
            if garant not in precedent:
                precedent[garant] = personne
                file.append(garant)
    return []


def groupe(depart: str, liens: dict[str, set[str]]) -> dict[str, int]:
    """Personnes reliées à `depart` par des garanties, quel que soit le sens, avec leur distance."""
    voisins = defaultdict(set)
    for emprunteur, garants in liens.items():
        for g in garants:
            voisins[emprunteur].add(g)
            voisins[g].add(emprunteur)
    distances, file = {depart: 0}, deque([depart])
    while file:
        personne = file.popleft()
        for v in sorted(voisins[personne]):
            if v not in distances:
                distances[v] = distances[personne] + 1
                file.append(v)
    return distances


def exposition(membres, dossiers: list[dict]) -> tuple[float, int]:
    """Montant total des dossiers actifs du groupe, et nombre d'emprunteurs."""
    retenus = [d for d in dossiers if d["statut"] in ACTIFS and d["piece"] in membres]
    return sum(d["demande"]["montant"] for d in retenus), len({d["piece"] for d in retenus})


def decrire(depart: str, dossiers: list[dict]) -> dict:
    """Personnes et liens à dessiner autour de `depart`."""
    liens = garanties(dossiers)
    membres, boucle = groupe(depart, liens), cercle(depart, liens)
    # Paires (garant, emprunteur) du cercle.
    aretes_cercle = {(boucle[(i + 1) % len(boucle)], p) for i, p in enumerate(boucle)}
    noms = {d["piece"]: d["demande"]["nom"] for d in dossiers}
    personnes = [{"piece": p, "nom": noms.get(p), "distance": distance, "dans_cercle": p in boucle,
                  "montant": exposition({p}, dossiers)[0],
                  "garantit": sum(p in garants for garants in liens.values())}
                 for p, distance in sorted(membres.items(), key=lambda x: (x[1], x[0]))]
    total, emprunteurs = exposition(membres, dossiers)
    return {"personnes": personnes, "cercle": boucle, "exposition": total, "emprunteurs": emprunteurs,
            "liens": [{"garant": g, "emprunteur": e, "dans_cercle": (g, e) in aretes_cercle}
                      for e in sorted(liens) if e in membres for g in sorted(liens[e])]}
