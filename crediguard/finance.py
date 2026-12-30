"""Calculs de crédit : mensualité, TEG et montant finançable."""

import math


def facteur_annuite(i: float, duree_mois: int) -> float:
    """Valeur actuelle de paiements de 1 par mois. Reste exacte pour un taux presque nul."""
    return duree_mois if i == 0 else -math.expm1(-duree_mois * math.log1p(i)) / i


def mensualite(montant: float, taux_annuel: float, duree_mois: int) -> float:
    """Mensualité constante, à terme échu, hors assurance."""
    return montant / facteur_annuite(taux_annuel / 12, duree_mois)


def taux_periode(recu: float, paiement: float, duree_mois: int) -> float:
    """Taux mensuel qui égalise la somme reçue et la valeur actuelle des paiements."""

    def valeur_actuelle(i: float) -> float:
        return paiement * facteur_annuite(i, duree_mois)

    bas, haut = 0.0, 1.0
    while valeur_actuelle(haut) > recu:
        haut *= 2
    for _ in range(100):
        milieu = (bas + haut) / 2
        if valeur_actuelle(milieu) > recu:
            bas = milieu
        else:
            haut = milieu
    return (bas + haut) / 2


def teg(montant: float, taux_annuel: float, duree_mois: int, frais: float = 0, assurance: float = 0) -> float:
    """Taux effectif global annuel, proportionnel au taux de période : TEG = 12 x i.

    L'emprunteur reçoit le montant moins les frais, puis paie mensualité et assurance.
    """
    if frais >= montant:
        raise ValueError("Les frais doivent être inférieurs au montant du crédit.")
    return 12 * taux_periode(montant - frais, mensualite(montant, taux_annuel, duree_mois) + assurance, duree_mois)


def montant_financable(capacite: float, taux_annuel: float, duree_mois: int) -> float:
    """Montant le plus élevé dont la mensualité ne dépasse pas `capacite`."""
    return max(0.0, capacite) / mensualite(1, taux_annuel, duree_mois)
