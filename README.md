# Miroir X → Bluesky : Ligne 4

Compte miroir indépendant et non officiel du compte X [@Ligne4_RATP](https://x.com/Ligne4_RATP) vers [@ligne4-mirroir.bsky.social](https://bsky.app/profile/ligne4-mirroir.bsky.social).

## Fonctionnement

- GitHub Actions lance le contrôle automatiquement toutes les 5 minutes (l'horaire réel peut être décalé par GitHub).
- Le script lit les identifiants de publications visibles sur la page publique X, puis récupère le détail de chaque publication via FxTwitter.
- Les nouvelles publications sont relayées en texte sur Bluesky avec un lien vers la publication X d'origine.
- Le premier lancement enregistre les publications déjà visibles sans les republier.
- Les identifiants déjà traités sont conservés dans `state.json`.

## Configuration indispensable

Dans le dépôt GitHub : **Settings → Secrets and variables → Actions → New repository secret**.

Créer ce secret :

- Name : `BLUESKY_APP_PASSWORD`
- Secret : le mot de passe d'application généré dans les paramètres de sécurité Bluesky (pas le mot de passe principal).

Le compte cible est configuré par défaut dans `mirror.py`. Ne jamais écrire le mot de passe dans le code ou dans un fichier du dépôt.

## Démarrer

Après avoir ajouté le secret :

1. Ouvrir l'onglet **Actions** du dépôt.
2. Sélectionner **Miroir X vers Bluesky**.
3. Cliquer sur **Run workflow** pour lancer le premier passage.
4. Vérifier dans les journaux que l'initialisation a enregistré les publications existantes.
5. Les exécutions suivantes relayeront les nouvelles publications.

## Limites actuelles

- La récupération dépend de la page publique X et du service tiers FxTwitter ; ces services peuvent changer ou limiter l'accès.
- Cette première version relaie le texte et le lien d'origine, pas les photos ni les vidéos.
- Les textes dépassant la limite Bluesky sont raccourcis à 300 caractères.
- La première initialisation ne republie pas l'historique ; elle prend comme point de départ les publications visibles à ce moment-là.
- Ce compte est indépendant et n'est pas affilié à la RATP.

## Dépannage

Consulter **Actions → Miroir X vers Bluesky → dernière exécution**. Les erreurs sont affichées dans l'étape Python.
