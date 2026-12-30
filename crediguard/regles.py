"""Moteur de règles métier. Chaque règle renvoie un constat lisible.

statut : "ok", "alerte" (révision humaine) ou "bloquant" (rejet).
"""

from .finance import mensualite, montant_financable, teg


def constat(code: str, libelle: str, statut: str, detail: str) -> dict:
    return {"code": code, "libelle": libelle, "statut": statut, "detail": detail}


def pct(x: float) -> str:
    return f"{100 * x:.1f} %".replace(".", ",")


def fcfa(x: float) -> str:
    return f"{x:,.0f} FCFA".replace(",", " ")


def engagements(piece: str, voisins: list[dict]) -> dict:
    """Crédits déjà accordés ici à la même personne et non échus."""
    accordes = [v for v in voisins if v["piece"] == piece and v["statut"] == "approuve"]
    return {"nombre": len(accordes), "montant": sum(v["demande"]["montant"] for v in accordes),
            "mensualites": sum(v["mensualite"] for v in accordes)}


def appliquer(d, politique: dict, engage: dict) -> tuple[list[dict], dict]:
    reg, cap = politique["reglementation"], politique["capacite"]
    paiement = mensualite(d.montant, d.taux_annuel, d.duree_mois) + d.assurance_mensuelle
    taux = teg(d.montant, d.taux_annuel, d.duree_mois, d.frais_dossier, d.assurance_mensuelle)
    chiffres = {"mensualite": paiement, "teg": taux, "effort": None, "montant_maximal": None,
                "engagements": engage}
    constats = []

    usure = reg["taux_usure_microfinance"]
    # Tolérance d'arrondi : un TEG exactement au plafond reste autorisé.
    depasse = taux > usure + 1e-9
    constats.append(constat("R1", "Taux d'usure", "bloquant" if depasse else "ok",
                            f"TEG de {pct(taux)} pour un plafond légal de {pct(usure)}."))

    mineur = d.age < reg["age_minimum"]
    constats.append(constat("R2", "Âge légal", "bloquant" if mineur else "ok",
                            f"{d.age} ans, minimum {reg['age_minimum']} ans."))

    # Le revenu le plus prudent des deux est retenu.
    revenus = [r for r in (d.revenu_declare, d.revenu_justifie) if r is not None]
    if not revenus or d.charges_credits is None:
        constats.append(constat("R3", "Capacité de remboursement", "alerte",
                                "Revenu ou charges de crédit non renseignés : calcul impossible."))
    else:
        revenu = min(revenus)
        # Les crédits déjà accordés ici sont un minimum : le demandeur a pu les oublier, ou les déclarer.
        charges = max(d.charges_credits, engage["mensualites"])
        effort = (paiement + charges) / revenu
        chiffres["effort"] = effort
        # Assurance fixe : elle réduit d'autant la mensualité disponible.
        disponible = cap["effort_alerte"] * revenu - charges - d.assurance_mensuelle
        chiffres["montant_maximal"] = montant_financable(disponible, d.taux_annuel, d.duree_mois)
        non_justifie = d.revenu_justifie is None
        statut = ("bloquant" if effort > cap["effort_maximum"]
                  else "alerte" if effort > cap["effort_alerte"] or non_justifie else "ok")
        constats.append(constat("R3", "Capacité de remboursement", statut,
                                f"Les crédits pèseraient {pct(effort)} du revenu (alerte à "
                                f"{pct(cap['effort_alerte'])}, rejet à {pct(cap['effort_maximum'])})."
                                + (" Revenu déclaré sans justificatif." if non_justifie else "")
                                + (" Mensualités retenues : celles des crédits déjà accordés ici, supérieures aux charges déclarées."
                                   if charges > d.charges_credits else "")))

    if d.impaye_en_cours is None:
        constats.append(constat("R4", "Impayé en cours", "alerte", "Information non renseignée."))
    else:
        constats.append(constat("R4", "Impayé en cours", "bloquant" if d.impaye_en_cours else "ok",
                                "Un crédit est actuellement impayé." if d.impaye_en_cours else "Aucun impayé déclaré."))

    plafond = politique["garantie"]["montant_sans_garantie"]
    total = d.montant + engage["montant"]
    manque = total > plafond and d.garantie not in ("garant", "co_emprunteur")
    constats.append(constat("R5", "Garantie", "alerte" if manque else "ok",
                            f"Au-delà de {fcfa(plafond)}, un garant ou un co-emprunteur est attendu"
                            f" (total avec les crédits en cours ici : {fcfa(total)})." if manque
                            else "Exigence de garantie respectée."))
    return constats, chiffres
