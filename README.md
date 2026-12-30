# CrediGuard AI

[![Tests](https://github.com/Damasoumana1/crediguard-ai/actions/workflows/tests.yml/badge.svg)](https://github.com/Damasoumana1/crediguard-ai/actions/workflows/tests.yml)

Prototype d'aide à la décision pour le microcrédit. À partir d'une demande, il calcule un score de risque, applique des règles de crédit, vérifie la cohérence du dossier, puis recommande une **approbation**, une **révision humaine** ou un **rejet**, avec les raisons.

L'idée vient d'une note de présentation rédigée pour un hackathon en août 2026. Ce prototype en réalise le cœur, en décembre 2026.

![Trois personnes qui se garantissent en cercle, signalées à l'agent](docs/apercu-garants.png)

> **Démonstration uniquement.** Le modèle est entraîné sur des crédits allemands de 1973 à 1975, faute d'accès à des données de microcrédit de l'UMOA. Il ne doit pas servir à décider d'un vrai crédit.

## Lancer

Avec Python 3.11 ou plus récent :

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS / Linux
pip install -r requirements.txt
python -m crediguard.comptes awa                        # un agent
python -m crediguard.comptes fatou --role responsable   # un responsable
uvicorn crediguard.api:app
```

Ouvrez http://127.0.0.1:8000, connectez-vous et choisissez un exemple fictif. Pour voir le graphe, évaluez à la suite les trois exemples « Cercle de garants ». L'API est documentée sur http://127.0.0.1:8000/docs.

## Activer le Copilot

Le Copilot répond aux questions d'un agent sur un dossier, lance des simulations et rédige un rapport. Il est désactivé par défaut, car il envoie le contenu du dossier à un service en ligne, l'API Claude d'Anthropic, qui est payante.

```bash
pip install -r requirements-copilot.txt
ant auth login   # ou définir ANTHROPIC_API_KEY ; outil ant : https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Puis, avant de lancer `uvicorn`, dans le même terminal :

```bash
set CREDIGUARD_COPILOT=1            # invite de commandes Windows
# $env:CREDIGUARD_COPILOT = "1"     # PowerShell
# export CREDIGUARD_COPILOT=1       # macOS / Linux
```

- **Dossiers fictifs seulement :** toutes les pièces du dossier et des personnes liées doivent commencer par `FICTIF`. Le serveur refuse les autres.
- **Identités masquées :** noms, pièces et téléphones sont remplacés par des repères avant l'envoi. Un nom mal orthographié ou inconnu du dossier, tapé dans une question, partirait tel quel.
- **Aucun pouvoir de décision :** il ne peut ni enregistrer, ni approuver, ni rejeter.
- **Chiffres contrôlés :** un montant ou un pourcentage absent des calculs est signalé. Le reste du texte doit être relu.
- **Conservation :** le modèle utilisé, Claude Opus 5.6, impose 30 jours de conservation des données chez Anthropic. Les échanges ne sont pas inscrits au journal de CrediGuard.

## Comment la décision est prise

1. Une **règle bloquante** (taux d'usure dépassé, impayé en cours, mensualités trop lourdes, âge) entraîne un rejet.
2. Une **alerte**, un revenu sans justificatif, une information manquante ou un risque qui n'est pas nettement faible entraîne une révision humaine.
3. Sinon, l'approbation est recommandée.

Le modèle ne rejette donc jamais une personne à lui seul. L'agent garde la décision finale, enregistrée à son nom avec son motif, dans ces limites :

- **Usure et âge :** personne ne peut approuver, c'est la loi.
- **Autres règles bloquantes :** seul un responsable peut y déroger.
- **Dossier déjà décidé :** seul un responsable peut revenir dessus.
- **Erreur de saisie :** le dossier s'annule et ne compte plus dans les contrôles, mais reste au journal.

Les règles sont revérifiées au moment d'approuver, car un autre crédit a pu être accordé entre-temps. Les crédits déjà accordés ici à la même personne s'ajoutent à la demande jusqu'à leur échéance.

| Brique | Ce qu'elle fait | Fichier |
|---|---|---|
| Score | Régression logistique, avec l'effet de chaque variable | `crediguard/modele.py` |
| Incertitude | Intervalle à 80 % sur 200 rééchantillonnages, élargi si une information manque | `crediguard/modele.py` |
| Règles | Usure, capacité de remboursement, impayé, garantie | `crediguard/regles.py` |
| Cohérence | Revenu surdéclaré, pièce ou téléphone réutilisé, demandes multiples, garant trop sollicité | `crediguard/coherence.py` |
| Graphe | Garanties en cercle de toute taille, exposition totale d'un groupe lié | `crediguard/graphe.py` |
| Décision | Réunit les résultats et rédige les motifs | `crediguard/decision.py` |
| Journal | Garde chaque évaluation, les seuils appliqués et chaque avis | `crediguard/journal.py` |
| Copilot | Explique, simule et rédige, sans décider | `crediguard/copilot.py` |
| Comptes | Agents et responsables | `crediguard/comptes.py` |

Le plafond de 24 % est le taux d'usure de la microfinance dans l'UMOA ([décision n°19/29-12-2025/CM/UMOA](https://www.bceao.int/sites/default/files/2026-01/Decision-No19-du-29-12-2025_CMUMOA_fixant_le_taux_de_l-usure.pdf)). Le TEG inclut les frais de dossier et l'assurance. **Les autres seuils sont illustratifs** et se modifient dans `politique.toml`.

## Vérifier le journal

```bash
python -m crediguard.journal
```

Le journal refuse les modifications, et chaque ligne contient l'empreinte de la précédente : une altération se voit. Quelqu'un qui a accès au fichier pourrait toutefois réécrire toute la chaîne. Pour le détecter, notez régulièrement les dernières empreintes affichées, hors de ce serveur.

## Résultats du modèle

Validation croisée à 5 plis répétée 3 fois, sur 1 000 crédits dont 30 % mal remboursés :

| Modèle | AUC |
|---|---|
| Régression logistique, 20 variables | 0,789 |
| Régression logistique, 15 variables, sans données personnelles sensibles | 0,784 |
| **Régression logistique, 7 variables (retenue)** | **0,778** |
| Random Forest, 7 variables | 0,778 |
| Boosting, 7 variables | 0,773 |

La version simple fait presque aussi bien et s'explique entièrement. Elle ignore le sexe, la nationalité et l'âge. Elle écarte aussi des variables au codage difficile à interpréter, comme le logement et les biens.

Selon la zone de risque, sur des dossiers jamais vus à l'entraînement :

| Zone | Part des dossiers | Mal remboursés |
|---|---|---|
| Risque nettement faible | 26 % | 8 % |
| Incertain | 22 % | 17 % |
| Élevé | 53 % | 46 % |

Le seuil de 1/6 découle du coût fourni avec les données : accorder un mauvais crédit coûte 5 fois plus que refuser un bon.

## Limites

- **Le score ne se transpose pas à l'UMOA.** Il faudrait le réentraîner sur les données d'une institution, puis le valider sur une période plus récente.
- **Ce n'est pas une probabilité de défaut.** Les mauvais crédits sont surreprésentés dans ces données.
- **Trois dossiers sur quatre partent en révision humaine**, au vu du score seul. C'est prudent, mais le gain de temps reste limité.
- **Les moins de 26 ans sont moins souvent classés à faible risque** (15 % contre 28 %), même sans utiliser l'âge. Dans ces données, ils remboursent aussi moins bien (42 % de mauvais dossiers contre 27 %). Cet écart serait à surveiller.
- **Les contrôles de cohérence sont des règles simples**, pas un modèle de fraude. Leur efficacité n'a pas été mesurée.
- **Les personnes sans compte courant sont presque toujours jugées risquées :** 0,7 % sont classées à faible risque, contre 59 % avec un solde confortable. Cela vient des données allemandes et va contre l'inclusion financière.
- **Les remboursements ne sont pas suivis.** Un crédit accordé compte jusqu'à son échéance, même remboursé plus tôt.
- **Un cercle n'apparaît qu'au dernier dossier.** Les premiers ont pu être recommandés à l'approbation ; leur graphe, lui, est toujours à jour.
- **Pas de chiffrement ni de limite aux essais de mot de passe.** Hors de votre machine, il faut du HTTPS. N'y saisissez pas de vraies données personnelles.

## Suite prévue

La lecture des justificatifs (OCR), dernière brique de la note d'origine, n'est pas encore réalisée.

## Tester et réentraîner

```bash
pip install -r requirements-dev.txt
python -m pytest
python training/train.py        # réécrit artifacts/
```

## Données

South German Credit (2020), UCI Machine Learning Repository, [doi:10.24432/C5QG88](https://doi.org/10.24432/C5QG88), licence [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Détails dans `data/SOURCE.md`.
