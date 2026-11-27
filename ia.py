import math
import os
import queue
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import customtkinter as ctk
from PIL import Image, ImageDraw

from moteur import Connaissances, Moteur, chercher_wikipedia

RESSOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))  # fichiers embarqués dans l'exe

# Réponses attendues après chaque question de Lucy ; toute autre saisie est traitée comme une nouvelle question.
REPONSES_ATTENDUES = {
    "confirmer": {"oui", "non", "internet"},  # « Ai-je bien répondu ? »
    "inconnu": {"oui", "non", "internet"},  # « Voulez-vous m'apprendre la réponse ? »
    "internet": {"oui", "non"},  # « Ai-je bien répondu ? » après Wikipédia
}
VEUT_APPRENDRE = {("confirmer", "non"), ("inconnu", "oui"), ("internet", "non")}

PRESENTATION = [
    "Bonjour ! Je suis Lucy, une assistante qui répond à vos questions.",
    "Je réponds avec ce que j'ai appris et je peux chercher sur Wikipédia. Si je me trompe, "
    "donnez-moi la bonne réponse : je la retiendrai.",
    "Bon à savoir : je ne garde pas le fil de la conversation. Chaque question doit se suffire à elle-même : "
    "demandez « Quand la Joconde a-t-elle été peinte ? » plutôt que « Quand a-t-elle été peinte ? ».",
]

# Couleurs (thème clair, thème sombre)
ACCENT = "#6d5dfc"
ACCENT_SURVOL = "#5a4ae0"
FOND = ("#f5f6fa", "#1b1c20")
BARRE = ("#ffffff", "#24252b")
BULLE_LUCY = ("#e9ebf2", "#2e3037")
TEXTE = ("#16171d", "#ececf1")
DISCRET = ("#6b6f80", "#9a9db0")
POLICE = "Segoe UI"


def dessiner_tete(taille, yeux_ouverts=True, regard=(0, 0), bouche="sourire", decalage=0, marge=0):
    """Tête de Lucy (avatar, icône), dessinée en grand puis réduite pour des bords lisses.
    regard : direction des yeux (-1, 0 ou 1 en x et y) ; decalage : flottement vertical dans une marge transparente."""
    t, m, dy = taille * 4, marge * 4, decalage * 4
    image = Image.new("RGBA", (t, t + 2 * m), (0, 0, 0, 0))
    d = ImageDraw.Draw(image)
    haut = m + dy
    d.ellipse((0, haut, t - 1, haut + t - 1), fill=ACCENT)
    ox, oy = regard[0] * 0.09 * t, haut + regard[1] * 0.05 * t
    for x in (0.35 * t + ox, 0.65 * t + ox):
        if yeux_ouverts:
            d.ellipse((x - 0.07 * t, oy + 0.32 * t, x + 0.07 * t, oy + 0.50 * t), fill="white")
        else:
            d.rounded_rectangle((x - 0.08 * t, oy + 0.40 * t, x + 0.08 * t, oy + 0.44 * t), radius=0.02 * t, fill="white")
    if bouche == "o":
        d.ellipse((0.45 * t, haut + 0.60 * t, 0.55 * t, haut + 0.70 * t), fill="white")
    else:
        d.arc((0.32 * t, haut + 0.46 * t, 0.68 * t, haut + 0.74 * t), start=25, end=155, fill="white", width=int(0.045 * t))
    return image.resize((taille, taille + 2 * marge), Image.LANCZOS)


class AppIA(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.geometry("720x760")
        self.minsize(480, 520)
        self.title("Lucy, assistante de questions-réponses")
        self.configure(fg_color=FOND)
        self.after(250, lambda: self.iconbitmap(str(RESSOURCES / "lucy.ico")))  # CustomTkinter pose sa propre icône vers 200 ms

        self.base = Connaissances()
        self.moteur = Moteur(self.base)
        self.derniere_question = ""
        self.reponse_internet = ""
        self.attente = None
        self.occupe = False
        self.points = None  # bulle « Lucy écrit… »
        # Un seul fil de travail : les modèles et la base ne sont jamais utilisés en parallèle, et l'interface ne se fige pas.
        self.travaux = ThreadPoolExecutor(max_workers=1)
        self.resultats = queue.Queue()

        # En-tête : tête animée, nom, statut
        entete = ctk.CTkFrame(self, fg_color=BARRE, corner_radius=0)
        entete.pack(fill="x")
        self.images_tete = {}  # une image par pose, créée à la première utilisation
        self.prochain_clin = self.prochain_regard = time.monotonic() + 3
        self.fin_clin = self.fin_regard = 0
        self.regard = (0, 0)
        self.tete = ctk.CTkLabel(entete, text="", image=self.pose(0, True, (0, 0), "sourire"))
        self.tete.pack(side="left", padx=(18, 12), pady=8)
        noms = ctk.CTkFrame(entete, fg_color="transparent")
        noms.pack(side="left")
        ctk.CTkLabel(noms, text="Lucy", font=(POLICE, 18, "bold"), text_color=TEXTE, height=24).pack(anchor="w")
        self.statut = ctk.CTkLabel(noms, text="", font=(POLICE, 12), text_color=DISCRET, height=16)
        self.statut.pack(anchor="w")

        # Conversation
        self.zone = ctk.CTkScrollableFrame(self, fg_color=FOND, corner_radius=0, scrollbar_button_color=FOND,
                                           scrollbar_button_hover_color=DISCRET)
        self.zone.pack(fill="both", expand=True)
        self.mini_tete = ctk.CTkImage(dessiner_tete(64), size=(30, 30))

        # Saisie (jamais désactivée : CustomTkinter y laisserait le texte d'exemple comme vrai contenu)
        barre = ctk.CTkFrame(self, fg_color=BARRE, corner_radius=0)
        barre.pack(fill="x")
        self.entry = ctk.CTkEntry(barre, placeholder_text="Posez votre question…", height=42, corner_radius=21,
                                  border_width=1, font=(POLICE, 14))
        self.entry.pack(side="left", fill="x", expand=True, padx=(18, 8), pady=14)
        self.entry.bind("<Return>", self.send)
        self.sendButton = ctk.CTkButton(barre, text="Envoyer", width=100, height=42, corner_radius=21, fg_color=ACCENT,
                                        hover_color=ACCENT_SURVOL, font=(POLICE, 14, "bold"), cursor="hand2", command=self.send)
        self.sendButton.pack(side="right", padx=(0, 18))

        self.protocol("WM_DELETE_WINDOW", self.quitter)
        self.after(100, self.depiler)
        self.animer()
        for phrase in PRESENTATION:
            self.show_bot(phrase)
        self.en_fond(self.moteur.charger_modele, lambda _: self.show_bot("Je suis prête, posez-moi une question !"))

    # --- Travail en arrière-plan ---

    def en_fond(self, fonction, suite, *args):
        """Lance fonction(*args) hors de l'interface, puis suite(résultat) dans l'interface."""
        self.occuper(True)

        def tache():
            try:
                self.resultats.put((suite, fonction(*args)))
            except Exception as e:
                self.resultats.put((self.erreur, e))

        self.travaux.submit(tache)

    def depiler(self):
        # Tkinter ne doit être touché que depuis le fil principal : les résultats passent par une file.
        while not self.resultats.empty():
            suite, resultat = self.resultats.get_nowait()
            self.occuper(False)
            suite(resultat)
        self.after(100, self.depiler)

    def erreur(self, e):
        self.show_bot(f"Une erreur est survenue : {e}")

    def occuper(self, occupe):
        self.occupe = occupe
        self.sendButton.configure(state="disabled" if occupe else "normal")
        self.statut.configure(text="écrit…" if occupe else "en ligne")
        if self.points:
            self.points.master.destroy()
            self.points = None
        if occupe:
            self.points = self.bulle("•", "bot")
            self.animer_points(self.points, 1)

    # --- Animations ---

    def animer_points(self, etiquette, n):
        if etiquette is self.points:  # s'arrête dès que la bulle a disparu
            etiquette.configure(text=" ".join("•" * n))
            self.after(350, self.animer_points, etiquette, n % 3 + 1)

    def pose(self, decalage, yeux_ouverts, regard, bouche):
        cle = (decalage, yeux_ouverts, regard, bouche)
        if cle not in self.images_tete:
            self.images_tete[cle] = ctk.CTkImage(dessiner_tete(96, yeux_ouverts, regard, bouche, decalage * 2, marge=6),
                                                 size=(44, 50))
        return self.images_tete[cle]

    def animer(self):
        """Repos : flotte lentement, cligne, jette un regard sur le côté. Écrit : flotte plus vite, l'air de réfléchir."""
        maintenant = time.monotonic()
        if maintenant > self.prochain_clin:
            self.fin_clin, self.prochain_clin = maintenant + 0.14, maintenant + random.uniform(2.5, 6)
        if maintenant > self.prochain_regard:
            self.regard = (random.choice((-1, 1)), 0)
            self.fin_regard, self.prochain_regard = maintenant + 0.9, maintenant + random.uniform(4, 8)

        if self.occupe:
            decalage = round(2 * math.sin(2 * math.pi * maintenant / 0.9))
            regard, bouche = (round(math.sin(2 * math.pi * maintenant / 1.8)), -1), "o"
        else:
            decalage = round(2 * math.sin(2 * math.pi * maintenant / 3.2))
            regard, bouche = (self.regard if maintenant < self.fin_regard else (0, 0)), "sourire"
        self.tete.configure(image=self.pose(decalage, maintenant >= self.fin_clin, regard, bouche))
        self.after(40, self.animer)

    # --- Conversation ---

    def send(self, event=None):
        texte = self.entry.get().strip()
        if not texte or self.occupe:
            return
        if texte == "/q":
            return self.quitter()
        self.show_user(texte)
        reponse = texte.lower()
        attente, self.attente = self.attente, None

        if attente == "apprendre":
            self.en_fond(self.base.ajouter, lambda _: self.show_bot("Je prends ça en compte !"), self.derniere_question, texte)
        elif attente and reponse in REPONSES_ATTENDUES[attente]:
            if reponse == "internet":
                self.rechercher()
            elif attente == "internet" and reponse == "oui":
                self.en_fond(self.base.ajouter, lambda _: self.show_bot("D'accord, j'enregistre la réponse !"),
                             self.derniere_question, self.reponse_internet)
            elif (attente, reponse) in VEUT_APPRENDRE:
                self.show_bot("Dites-moi donc ce que je dois répondre.")
                self.attente = "apprendre"
            else:
                self.show_bot("D'accord !")
        else:
            self.derniere_question = texte
            self.en_fond(self.moteur.repondre, self.afficher_reponse, texte)

    def afficher_reponse(self, reponse):
        if reponse is None:
            self.show_bot("Désolé, je ne connais pas encore la réponse.")
            self.show_bot("Voulez-vous me l'apprendre ? (oui / non / internet)")
            self.attente = "inconnu"
        else:
            self.show_bot(reponse)
            self.show_bot("Ai-je bien répondu ? (oui / non / internet)")
            self.attente = "confirmer"

    def rechercher(self):
        self.show_bot(f"Je cherche sur Wikipédia : {self.derniere_question}")
        self.en_fond(chercher_wikipedia, self.afficher_internet, self.derniere_question, self.base)

    def afficher_internet(self, resultat):
        trouve, texte = resultat
        self.show_bot(texte)
        if trouve:
            self.reponse_internet = texte
            self.show_bot("Ai-je bien répondu ? (oui / non)")
            self.attente = "internet"

    def show_user(self, text):
        self.entry.delete(0, ctk.END)
        self.bulle(text, "user")

    def show_bot(self, text):
        self.bulle(text, "bot")

    def bulle(self, texte, auteur):
        """Ajoute une bulle (Lucy à gauche avec sa tête, vous à droite) et renvoie son texte."""
        ligne = ctk.CTkFrame(self.zone, fg_color="transparent")
        ligne.pack(fill="x", padx=12, pady=5)
        if auteur == "bot":
            ctk.CTkLabel(ligne, text="", image=self.mini_tete, width=30).pack(side="left", anchor="n", padx=(0, 8))
            couleurs = {"fg_color": BULLE_LUCY, "text_color": TEXTE}
        else:
            couleurs = {"fg_color": ACCENT, "text_color": "white"}
        etiquette = ctk.CTkLabel(ligne, text=texte, wraplength=430, justify="left", corner_radius=16,
                                 font=(POLICE, 14), padx=14, pady=9, **couleurs)
        etiquette.pack(side="left" if auteur == "bot" else "right")
        self.zone.update_idletasks()
        self.zone._parent_canvas.yview_moveto(1.0)  # shortcut: attribut interne de CustomTkinter, à revoir s'il change
        return etiquette

    def quitter(self):
        # La base est enregistrée à chaque apprentissage : rien à sauvegarder ici.
        self.travaux.shutdown(wait=False, cancel_futures=True)
        self.destroy()


if __name__ == "__main__":
    # Exe sans console : stdout/stderr valent None et les barres de progression des modèles planteraient.
    sys.stdout = sys.stdout or open(os.devnull, "w")
    sys.stderr = sys.stderr or open(os.devnull, "w")
    ctk.set_appearance_mode("system")
    AppIA().mainloop()
