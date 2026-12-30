"""Forme d'une demande de crédit. Une information inconnue vaut null."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

Texte = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class Demande(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    # Identité : sert aux contrôles, jamais au score.
    nom: Texte
    numero_piece: Texte = Field(pattern=r"[A-Za-z0-9]")
    telephone: Texte = Field(description="8 chiffres au moins, indicatif accepté")
    age: int = Field(ge=0, le=120)

    # Crédit demandé (FCFA)
    montant: float = Field(ge=1, le=100_000_000)
    duree_mois: int = Field(ge=1, le=120)
    taux_annuel: float = Field(ge=0, le=1, description="Taux nominal, 0.18 pour 18 %")
    frais_dossier: float = Field(default=0, ge=0)
    assurance_mensuelle: float = Field(default=0, ge=0)

    # Capacité de remboursement (FCFA par mois)
    revenu_declare: float | None = Field(default=None, ge=1)
    revenu_justifie: float | None = Field(default=None, ge=1, description="Constaté sur pièces")
    charges_credits: float | None = Field(default=None, ge=0, description="Autres mensualités")
    impaye_en_cours: bool | None = None

    # Profil : les variables du modèle, avec la durée.
    compte: Literal["aucun", "decouvert", "solde_modeste", "solde_confortable"] | None = None
    historique: Literal["retards_passes", "compte_critique", "aucun_credit_ou_rembourses",
                        "credits_en_cours_a_jour", "tous_rembourses_ici"] | None = None
    epargne: Literal["aucune_ou_inconnue", "faible", "moyenne", "bonne", "elevee"] | None = None
    anciennete: Literal["sans_activite", "moins_1_an", "1_a_4_ans", "4_a_7_ans", "plus_7_ans"] | None = None
    garantie: Literal["aucune", "co_emprunteur", "garant"] | None = None
    autres_credits: Literal["banque", "commerces", "aucun"] | None = None
    piece_garant: Texte | None = Field(default=None, description="Pièce du garant ou co-emprunteur")

    @model_validator(mode="after")
    def verifier_coherence_de_saisie(self):
        if self.frais_dossier >= self.montant:
            raise ValueError("Les frais de dossier doivent être inférieurs au montant.")
        if len(re.sub(r"[^0-9]", "", self.telephone)) < 8:
            raise ValueError("Le téléphone doit contenir au moins 8 chiffres.")
        return self


class AvisAgent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # ANNULATION : dossier saisi par erreur, écarté des contrôles suivants.
    decision: Literal["APPROBATION", "REJET", "ANNULATION"]
    motif: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]

    @field_validator("motif")
    @classmethod
    def exiger_un_vrai_motif(cls, motif: str) -> str:
        if len(motif) < 15 or len(set(motif.lower().split())) < 3:
            raise ValueError("Expliquez la décision en une phrase (3 mots et 15 caractères au moins).")
        return motif


class Echange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auteur: Literal["agent", "copilot"]
    texte: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=1000)]
    historique: list[Echange] = Field(default=[], max_length=20)
