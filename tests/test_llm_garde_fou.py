"""
tests/test_llm_garde_fou.py — Garde-fou anti-hallucination du classement IA
==========================================================================
Un verdict qui désigne une discussion (« Discussion commune », « Identique »,
« Similaire ») doit citer un identifiant présent parmi les candidats fournis.
Le client OpenAI est simulé : aucun appel réseau.
"""

import json
import os
import sys
import types

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest

from api.llm_semantic_engine import evaluate_similitude

AMENDEMENT = {"uid": "AMDT-1", "dispositif": "À l'alinéa 3, supprimer les mots : « chaque année ».",
              "article_vise": "Article 5"}
CANDIDATS = [{"id_discussion": "AMDT-2", "amendement": {"divisionArticleDesignation": "Article 5",
                                                       "dispositif": "Supprimer l'alinéa 3."}}]


def _faux_llm(monkeypatch, verdict):
    contenu = json.dumps(verdict, ensure_ascii=False)

    class FauxClient:
        def __init__(self, **_):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

        def _create(self, **_):
            message = types.SimpleNamespace(content=contenu)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=FauxClient))
    monkeypatch.delenv("VERCEL", raising=False)


def _verdict(statut, cible):
    return {"analyse_intention": "Les deux amendements visent l'alinéa 3.",
            "analyse_politique": "Sans objet.", "statut": statut,
            "id_discussion_cible": cible, "niveau_confiance": 0.9}


@pytest.mark.parametrize("statut", ["Discussion commune", "Identique", "Similaire"])
def test_identifiant_invente_rejete(monkeypatch, statut):
    _faux_llm(monkeypatch, _verdict(statut, "AMDT-INVENTE"))

    resultat = evaluate_similitude(AMENDEMENT, CANDIDATS, "http://localhost:1234/v1")

    assert resultat.statut == "NOUVEAU"
    assert resultat.niveau_confiance == 0.0
    assert "halluciné" in resultat.analyse_intention


def test_identifiant_present_accepte(monkeypatch):
    _faux_llm(monkeypatch, _verdict("Discussion commune", "AMDT-2"))

    resultat = evaluate_similitude(AMENDEMENT, CANDIDATS, "http://localhost:1234/v1")

    assert resultat.statut == "Discussion commune"
    assert resultat.id_discussion_cible == "AMDT-2"


def test_json_llm_avec_retours_ligne_litteraux_parse_sans_repli(monkeypatch):
    brut_llm = (
        '{\n'
        '  "analyse_intention": "L\'amendement modifie l\'alinéa 3\n'
        'et supprime une mention annuelle\timportante.",\n'
        '  "analyse_politique": "Opposition frontale sur le même alinéa\n'
        'avec l\'amendement candidat.",\n'
        '  "statut": "Discussion commune",\n'
        '  "id_discussion_cible": "AMDT-2",\n'
        '  "niveau_confiance": 0.88\n'
        '}'
    )

    class FauxClient:
        def __init__(self, **_):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

        def _create(self, **_):
            message = types.SimpleNamespace(content=brut_llm)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=FauxClient))
    monkeypatch.delenv("VERCEL", raising=False)

    resultat = evaluate_similitude(AMENDEMENT, CANDIDATS, "http://localhost:1234/v1")

    assert resultat.statut == "Discussion commune"
    assert resultat.id_discussion_cible == "AMDT-2"
    assert resultat.niveau_confiance == pytest.approx(0.88)
    assert "alinéa 3" in resultat.analyse_intention
    assert "JSON illisible" not in resultat.analyse_intention


def test_repli_technique_non_mis_en_cache(monkeypatch):
    from fastapi.testclient import TestClient
    from api.cache_manager import _MEMORY_CACHE
    from api.index import app
    from api.llm_semantic_engine import LLMClassificationResponse
    import api.routers.classification as cls_router

    _MEMORY_CACHE.clear()
    appels = {"count": 0}

    def faux_eval(*_args, **_kwargs):
        appels["count"] += 1
        if appels["count"] == 1:
            return LLMClassificationResponse(
                analyse_intention="Analyse sémantique indisponible (JSON illisible).",
                analyse_politique="Aucune analyse politique produite : repli technique.",
                statut="NOUVEAU",
                id_discussion_cible=None,
                niveau_confiance=0.0,
            )
        return LLMClassificationResponse(
            analyse_intention="Concurrence directe sur l'alinéa 3.",
            analyse_politique="Convergence d'opposition.",
            statut="Discussion commune",
            id_discussion_cible="AM-CACHE-2",
            niveau_confiance=0.91,
        )

    monkeypatch.setattr(cls_router, "evaluate_similitude", faux_eval)
    monkeypatch.delenv("VERCEL", raising=False)

    payload = {
        "target_uid": "AM-CACHE-1",
        "provider": "local",
        "model": "mistral-test",
        "llm_endpoint": "http://127.0.0.1:1234/v1",
        "amendements": [
            {
                "uid": "AM-CACHE-1",
                "numero": "AC1",
                "article": "Article 1er",
                "dispositif": "À l'alinéa 3, supprimer les mots : « chaque année ».",
                "auteur": "Député A",
                "groupe": "Groupe A",
            },
            {
                "uid": "AM-CACHE-2",
                "numero": "AC2",
                "article": "Article 1er",
                "dispositif": "À l'alinéa 3, substituer au mot : « année » le mot : « trimestre ».",
                "auteur": "Député B",
                "groupe": "Groupe B",
            },
        ],
    }

    client = TestClient(app)

    # 1er appel : repli technique (confiance 0.0) -> ne doit PAS être mis en cache
    r1 = client.post("/api/v2/analyser-llm", json=payload)
    assert r1.status_code == 200
    assert r1.json()["resultat_ia"]["niveau_confiance"] == 0.0
    assert _MEMORY_CACHE.size() == 0

    # 2e appel : doit rappeler le LLM (cache miss) et cacher le vrai verdict
    r2 = client.post("/api/v2/analyser-llm", json=payload)
    assert r2.status_code == 200
    assert appels["count"] == 2
    assert r2.json()["resultat_ia"]["statut"] == "Discussion commune"
    assert r2.json()["resultat_ia"]["niveau_confiance"] == pytest.approx(0.91)
    assert _MEMORY_CACHE.size() == 1

    # 3e appel : cache HIT sur le vrai verdict
    r3 = client.post("/api/v2/analyser-llm", json=payload)
    assert r3.status_code == 200
    assert appels["count"] == 2
    assert r3.json()["resultat_ia"]["cached"] is True

    _MEMORY_CACHE.clear()
