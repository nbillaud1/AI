"""Moteur du chatbot : base de connaissances, recherche de la question connue la plus proche, Wikipédia."""
import json
import os
import re
import sys
import unicodedata
from functools import cache
from pathlib import Path

# Dans l'exe, la base vit à côté de IA.exe (modifiable et conservée), pas dans le dossier interne de PyInstaller.
DOSSIER = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
MODELE_PHRASES = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MODELE_QA = "etalab-ia/camembert-base-squadFR-fquad-piaf"
SEUIL_SIMILARITE = 0.75  # similarité cosinus minimale pour considérer deux questions comme identiques
SEUIL_ECART = 0.05  # avance minimale de la meilleure question connue sur la deuxième
SEUIL_MOTS = 0.5  # sans modèle : part minimale de mots utiles en commun
SEUIL_QA = 0.1  # en dessous, la réponse extraite est trop incertaine : on rend le résumé
MOTS_INTERROGATIFS = {"qui", "quand", "ou", "quel", "quelle", "quels", "quelles", "combien", "comment", "pourquoi", "quoi"}
# Ce que la question demande. Le modèle de phrases regarde surtout le sujet : sans ça, « qui a peint la Joconde ? »
# ressemble à « quand a été peinte la Joconde ? ».
TYPES_QUESTION = {"qui": "personne", "quand": "temps", "date": "temps", "annee": "temps", "siecle": "temps",
                  "ou": "lieu", "combien": "nombre", "pourquoi": "raison", "comment": "maniere"}


def normaliser(texte):
    """Minuscules, sans accents ni ponctuation : « Ça va ? » -> « ca va »."""
    texte = unicodedata.normalize("NFD", texte.lower())
    texte = "".join(c for c in texte if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"[a-z0-9]+", texte))


def est_interrogative(texte):
    return bool(set(normaliser(texte).split()) & MOTS_INTERROGATIFS)


def types_question(texte):
    return {TYPES_QUESTION[mot] for mot in normaliser(texte).split() if mot in TYPES_QUESTION}


def compatibles(question, connue):
    """Faux si les deux questions demandent clairement des choses différentes (une personne contre une date…)."""
    a, b = types_question(question), types_question(connue)
    return not (a and b) or bool(a & b)


class Connaissances:
    """Questions/réponses apprises (JSON) et mots inutiles (texte), en UTF-8."""

    def __init__(self, fichier=DOSSIER / "connaissances.json", fichier_inutiles=DOSSIER / "inutiles.txt"):
        self.fichier = Path(fichier)
        self.reponses = json.loads(self.fichier.read_text(encoding="utf-8")) if self.fichier.exists() else {}
        inutiles = Path(fichier_inutiles)
        self.inutiles = set(normaliser(inutiles.read_text(encoding="utf-8")).split()) if inutiles.exists() else set()

    def ajouter(self, question, reponse):
        self.reponses[question.strip().lower()] = reponse.strip()
        temporaire = self.fichier.with_suffix(".tmp")
        temporaire.write_text(json.dumps(self.reponses, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporaire, self.fichier)  # écriture atomique : un plantage en cours d'écriture ne vide pas la base

    def mots_utiles(self, texte):
        """Mots porteurs de sens, tels qu'écrits (accents gardés pour la recherche Wikipédia)."""
        return [mot for mot in re.findall(r"\w+", texte.lower()) if normaliser(mot) not in self.inutiles]


class Moteur:
    def __init__(self, connaissances, encodeur=None):
        self.base = connaissances
        self.encodeur = encodeur
        self._questions, self._vecteurs = [], None

    def charger_modele(self):
        from sentence_transformers import SentenceTransformer
        self.encodeur = SentenceTransformer(MODELE_PHRASES)

    def _indexer(self):
        self._questions = list(self.base.reponses)
        self._vecteurs = self.encodeur.encode(self._questions, normalize_embeddings=True)

    def _cles(self, texte):
        return {normaliser(mot) for mot in self.base.mots_utiles(texte)}

    def repondre(self, question):
        """Réponse à la question connue la plus proche, ou None si aucune ne ressemble assez."""
        cle = normaliser(question)
        for connue, reponse in self.base.reponses.items():
            if normaliser(connue) == cle:
                return reponse
        if not self.base.reponses:
            return None

        if self.encodeur is not None:
            if self._questions != list(self.base.reponses):  # la base a changé depuis le dernier calcul
                self._indexer()
            similarites = self._vecteurs @ self.encodeur.encode(question.lower(), normalize_embeddings=True)
            similarites[[not compatibles(question, connue) for connue in self._questions]] = -1
            ordre = similarites.argsort()[::-1]
            meilleure = similarites[ordre[0]]
            # Les mots courts (« salut ») ressemblent un peu à tout : sans net avantage sur la 2e, on préfère avouer ne pas savoir.
            ecart = meilleure - similarites[ordre[1]] if len(ordre) > 1 else 1
            return self.base.reponses[self._questions[ordre[0]]] if meilleure >= SEUIL_SIMILARITE and ecart >= SEUIL_ECART else None

        # Modèle indisponible (hors ligne au premier lancement) : mots utiles en commun (indice de Jaccard)
        mots = self._cles(question)
        score, reponse = max((
            (len(mots & self._cles(connue)) / (len(mots | self._cles(connue)) or 1), rep)
            for connue, rep in self.base.reponses.items() if compatibles(question, connue)
        ), default=(0, None))
        return reponse if score >= SEUIL_MOTS else None


@cache
def _qa():
    from transformers import AutoModelForQuestionAnswering, AutoTokenizer
    return AutoTokenizer.from_pretrained(MODELE_QA), AutoModelForQuestionAnswering.from_pretrained(MODELE_QA)


def extraire_reponse(question, contexte):
    """Questions-réponses extractives : le passage du contexte qui répond le mieux, et sa probabilité.
    (transformers 5 a retiré le pipeline « question-answering », d'où ce calcul fait à la main.)"""
    import torch

    tokeniseur, modele = _qa()
    entrees = tokeniseur(question, contexte, truncation="only_second", max_length=384, stride=128, padding=True,
                         return_overflowing_tokens=True, return_offsets_mapping=True, return_tensors="pt")
    positions = entrees.pop("offset_mapping")
    entrees.pop("overflow_to_sample_mapping")
    with torch.no_grad():
        sortie = modele(**entrees)

    meilleur = (0.0, "")
    for i in range(len(positions)):  # un morceau par fenêtre de 384 jetons
        hors_contexte = torch.tensor([s != 1 for s in entrees.sequence_ids(i)])
        debut = sortie.start_logits[i].masked_fill(hors_contexte, -1e9).softmax(-1)
        fin = sortie.end_logits[i].masked_fill(hors_contexte, -1e9).softmax(-1)
        scores = (debut[:, None] * fin[None, :]).triu().tril(30)  # fin après le début, 30 jetons au plus
        d, f = divmod(int(scores.argmax()), scores.shape[1])
        if scores[d, f] > meilleur[0]:
            meilleur = (float(scores[d, f]), contexte[positions[i][d][0]:positions[i][f][1]])
    return meilleur[1], meilleur[0]


def chercher_wikipedia(question, base):
    """Renvoie (trouvé, texte). Une question (« qui… », « quand… ») reçoit une réponse courte extraite de l'article."""
    import wikipedia

    wikipedia.set_lang("fr")
    requete = " ".join(base.mots_utiles(question)) or question
    try:
        titres = wikipedia.search(requete, results=1)
        if not titres:
            return False, "Je n'ai trouvé aucune page correspondante."
        page = wikipedia.page(titres[0], auto_suggest=False)
        resume = page.summary
    except wikipedia.DisambiguationError as e:
        return False, "Le sujet est trop vague, pouvez-vous préciser ? Exemples : " + ", ".join(e.options[:5])
    except wikipedia.PageError:
        return False, "Je n'ai trouvé aucune page correspondante."
    except Exception as e:
        return False, f"La recherche a échoué ({e})."

    if est_interrogative(question):
        reponse, confiance = extraire_reponse(question, resume)
        if confiance >= SEUIL_QA and reponse.strip():
            return True, f"{reponse.strip(' .,')} (source : Wikipédia, « {page.title} »)"
    deux_phrases = " ".join(re.split(r"(?<=[.!?])\s+", resume)[:2])
    return True, f"{deux_phrases} (source : Wikipédia, « {page.title} »)"
