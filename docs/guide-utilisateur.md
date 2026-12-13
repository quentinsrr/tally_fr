# Guide d'utilisation

Ce guide s'adresse aux personnes qui posent leurs questions à Tally. L'installation et les réglages sont décrits
dans le [guide de déploiement](deploiement.md).

## Poser une question

Écrivez votre question comme à un collègue, dans le champ en bas de l'écran « Demander », par exemple :

- « Chiffre d'affaires par mois en 2026 »
- « Quels sont les 10 plus gros clients sur les 5 derniers mois ? »
- « Combien de commandes ont été annulées en septembre ? »

Tally cherche les tables utiles, écrit une requête, vérifie qu'elle ne fait que lire, l'exécute puis répond. Vous
voyez chaque étape s'afficher pendant qu'il travaille. Selon la machine, une réponse prend de quelques secondes à
quelques minutes.

La réponse comprend :

- **une phrase** qui donne les chiffres ; un badge indique s'ils ont été vérifiés dans le résultat ;
- **un graphique**, quand le résultat s'y prête ;
- **le tableau** du résultat ;
- **la requête SQL** utilisée, avec son explication, pour qui veut la relire ou la réutiliser.

« ⤓ Télécharger » au-dessus du tableau enregistre le résultat dans un fichier CSV qui s'ouvre directement dans Excel.
Quand le résultat est trop long pour être affiché en entier, le fichier contient les lignes affichées ; pour une
réponse rouverte depuis l'historique, seulement les premières lignes, gardées avec la conversation.

## Continuer la conversation

Les questions suivantes gardent le contexte, comme dans une discussion :

- « Et seulement pour l'Europe ? » reprend la question d'avant avec un filtre en plus ;
- « Maintenant par mois » change le découpage ;
- « Qu'est-ce que ce chiffre inclut ? » ou « Pourquoi ce client ? » reçoivent une réponse en mots, tirée de la
  conversation, sans relancer de requête (badge violet « réponse tirée de la conversation ») ;
- « Merci » reçoit une réponse aussi.

Tally relit les derniers échanges de la conversation (5 par défaut). Pour un sujet nouveau, cliquez sur
« + Nouvelle » : une conversation neuve évite qu'il mélange les deux sujets.

## Quand Tally pose une question

Si un mot peut se comprendre de plusieurs façons et change les chiffres (« chiffre d'affaires » brut ou net, « le
trimestre dernier » civil ou fiscal…), Tally demande avant d'exécuter quoi que ce soit. Cliquez sur l'option voulue :
il reprend votre question avec ce choix.

## Ce que Tally refuse

Tally ne fait que **lire**. Il refuse de modifier, supprimer ou ajouter des données, et de montrer des données
personnelles (adresses e-mail, noms, téléphones…). Un refus s'affiche en rouge avec sa raison ; rien n'a été exécuté.

## « SQL seulement »

Cochez « SQL seulement » à côté du champ de saisie pour obtenir la requête sans l'exécuter : Tally l'écrit et la
vérifie, mais ne lit aucune donnée. Utile pour préparer une requête à lancer ailleurs.

Selon les réglages de la base, un administrateur peut aussi avoir limité ce que Tally fait des données : ne pas
afficher les lignes, ne pas les envoyer au modèle, ou ne rien exécuter du tout. Un badge bleu l'indique sous la
réponse.

## Naviguer pendant qu'une question tourne

Une question continue quoi que vous fassiez :

- vous pouvez consulter une autre page, une autre conversation ou une autre base, puis revenir : la réponse vous
  attend ; le nombre de questions en cours s'affiche à côté de « Demander » dans le menu ;
- vous pouvez poser une autre question sans attendre : dans une nouvelle conversation, elle part tout de suite ;
  dans la même conversation, elle attend la réponse précédente, dont elle a besoin ;
- vous pouvez recharger la page ou la fermer : les questions en cours reviennent à la réouverture, et les réponses
  terminées entre-temps sont dans l'historique ;
- si vous êtes sur un autre onglet, le titre de l'onglet Tally compte les réponses arrivées entre-temps (« (2)
  Tally ») ; si vous avez accepté les notifications à la première question, le navigateur en affiche une aussi ;
- une question lancée par erreur s'arrête avec **« ■ Arrêter »** sous ses étapes : elle quitte la file d'attente,
  ou s'arrête à l'étape suivante, et rien n'est enregistré.

Quand plusieurs personnes interrogent Tally en même temps, les questions passent chacune à leur tour ; l'écran
indique combien de questions sont avant la vôtre.

## Quand ça ne marche pas

Un message d'erreur s'affiche sous la question, avec un bouton **« ↻ Relancer »**.

- « Le modèle a renvoyé une réponse inutilisable » : relancez ; si l'erreur revient à l'identique, reformulez la
  question (le modèle répond toujours de la même façon à la même question).
- « Trop de questions en attente » ou « plusieurs questions en cours » : attendez qu'une question se termine, puis
  relancez.
- « Le serveur du modèle ne répond pas » : réessayez dans un instant ; si cela dure, prévenez l'administrateur.

Une réponse qui vous paraît fausse : relisez la requête SQL et son explication (période, filtres), puis précisez la
question. Signalez-la aussi avec **👎** sous la réponse, en disant en quelques mots ce qui ne va pas : elle arrive dans
la liste de l'administrateur (écran « Évaluation » de la base), qui peut l'ajouter aux questions de test avec la bonne
requête, pour que Tally s'en serve d'exemple. **👍** indique qu'une réponse est juste ; recliquer annule.

## Français ou anglais

Les boutons **FR** et **EN**, en bas de la barre de gauche, changent la langue de l'interface : menus, boutons,
messages et titres des étapes. Le choix est gardé par le navigateur ; au premier passage, Tally prend la langue du
navigateur. Une question en cours continue pendant le changement.

La réponse elle-même et le format des nombres suivent la langue réglée pour la base par l'administrateur
(`reporting.language` de la couche sémantique), quelle que soit la langue de l'interface.

## Historique et favoris

La colonne de droite liste vos conversations (✎ pour renommer, × pour supprimer) et vos questions favorites :
« ☆ Ajouter aux favoris » sous une réponse la garde pour la reposer en un clic. Chacun ne voit que ses propres
conversations.
