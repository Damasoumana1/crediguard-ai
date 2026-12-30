"""Importer crediguard.api ouvre la base par défaut : les tests la remplacent par une base temporaire."""

import os
import tempfile

os.environ["CREDIGUARD_DB"] = os.path.join(tempfile.mkdtemp(prefix="crediguard-"), "defaut.db")
os.environ.pop("CREDIGUARD_COPILOT", None)  # aucun test ne doit appeler le service en ligne
