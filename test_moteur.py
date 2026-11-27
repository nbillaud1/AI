import json

import pytest

from moteur import Connaissances, Moteur, compatibles, est_interrogative, normaliser


@pytest.fixture
def base(tmp_path):
    (tmp_path / "inutiles.txt").write_text("le la de est ton quel qui c quoi", encoding="utf-8")
    (tmp_path / "base.json").write_text(json.dumps({
        "quel est ton nom ?": "Alya",
        "tennis": "Sport de raquette",
        "tennis de table": "Ping-pong",
    }), encoding="utf-8")
    return Connaissances(tmp_path / "base.json", tmp_path / "inutiles.txt")


def test_normaliser():
    assert normaliser("  Ça VA ?! ") == "ca va"
    assert normaliser("Qui est-ce ?") == "qui est ce"


def test_est_interrogative():
    assert est_interrogative("Où est Paris ?")
    assert not est_interrogative("tennis")


def test_question_exacte_sans_accents_ni_ponctuation(base):
    assert Moteur(base).repondre("QUEL est ton nom") == "Alya"


def test_mots_en_commun_sans_modele(base):
    moteur = Moteur(base)
    assert moteur.repondre("c'est quoi ton nom") == "Alya"
    assert moteur.repondre("le tennis") == "Sport de raquette"  # pas « tennis de table »
    assert moteur.repondre("la recette des crêpes") is None


def test_les_mots_inutiles_ne_comptent_pas(base):
    # Ancien bug : « est » et « ton » suffisaient à trouver une réponse.
    assert Moteur(base).repondre("qui est ton voisin") is None


def test_ne_confond_pas_qui_et_quand(base):
    # Bug réel : « qui a peint la Joconde ? » recevait la date de la peinture.
    base.reponses["quand a été peinte la joconde ?"] = "entre 1503 et 1506"
    assert Moteur(base).repondre("qui a peint la joconde") is None
    assert compatibles("quelle est la date du sacre ?", "quand a eu lieu le sacre ?")
    assert compatibles("la joconde", "qui a peint la joconde ?")


def test_apprendre_puis_relire(base, tmp_path):
    base.ajouter("  Capitale de la France ? ", "Paris")
    relue = Connaissances(tmp_path / "base.json", tmp_path / "inutiles.txt")
    assert relue.reponses["capitale de la france ?"] == "Paris"
    assert Moteur(relue).repondre("capitale de la france") == "Paris"


def test_base_absente(tmp_path):
    assert Moteur(Connaissances(tmp_path / "rien.json", tmp_path / "rien.txt")).repondre("bonjour") is None
