# pbicleaner — version web

En ligne : https://project-xdus0.vercel.app

Version en ligne de pbicleaner, publiable sur Vercel. **La version locale (`Lancer pbicleaner.bat`, `python -m pbicleaner ui`) n'est pas modifiée** : ce dossier ne fait que la réutiliser.

## Comment ça marche

- Le site est **100 % statique** : pas de serveur Python, pas de fonction Vercel.
- Le code Python de pbicleaner tourne **dans le navigateur** grâce à [Pyodide](https://pyodide.org) (Python compilé en WebAssembly), dans un Web Worker.
- Le fichier choisi par l'utilisateur est lu par le navigateur et copié dans la mémoire de l'onglet. **Il n'est envoyé nulle part** et disparaît à la fermeture de l'onglet. La page interdit d'ailleurs toute connexion vers un autre site (en-tête `Content-Security-Policy` dans `vercel.json`).
- Pas de limite de taille d'envoi (rien n'est envoyé) ; la limite est la mémoire du navigateur. Un gros .pbix (plusieurs centaines de Mo) peut être lent : un .pbit ou un .vpax est bien plus léger.

| Fichier | Rôle |
| --- | --- |
| `build.mjs` | construit `webapp/dist` : reprend `src/pbicleaner/web/static/index.html` (l'interface locale, inchangée), y ajoute `bridge.js`, copie Pyodide et zippe le paquet `pbicleaner` |
| `bridge.js` | remplace dans l'interface les appels au serveur local par des appels au worker ; page d'accueil « dépose ton fichier » ; bouton « Télécharger le projet » |
| `worker.mjs` | charge Pyodide et le paquet, écrit les fichiers déposés en mémoire, relaie les appels |
| `pbicleaner_web.py` | mêmes routes que `src/pbicleaner/web/server.py`, sans serveur ni accès disque |

## Ce que fait la version web

| Fichier déposé | Possible en ligne |
| --- | --- |
| dossier de projet `.pbip` (ou son `.zip`) | analyse complète, optimisation, dossiers de mesures, suppression du cache de données, puis **téléchargement du projet modifié (.zip)** |
| `.pbix` | analyse (lecture seule, modèle lu dans le fichier), copie `.pbit` sans données |
| `.pbit`, `.vpax`, `.bim` | analyse |

Uniquement dans la version locale : lire un .pbix **ouvert dans Power BI Desktop** et le modifier directement.

Exports HTML, Excel et JSON : identiques à la version locale.

## Tester sur son PC

```bash
npm install
npm run dev        # construit puis sert webapp/dist sur http://localhost:3000
```

## Mise en ligne sur Vercel

1. Crée un compte sur [vercel.com](https://vercel.com/signup) avec « Continue with GitHub » (offre Hobby gratuite, réservée à un usage non commercial).
2. **Add New… › Project**, puis importe le dépôt `pbix-cleaner`. S'il n'apparaît pas, clique sur « Adjust GitHub App Permissions » et autorise Vercel sur ce dépôt.
3. Ne change aucun réglage (`vercel.json` les fournit) et clique sur **Deploy**.
4. Tant que la version web n'est pas sur la branche `main`, indique à Vercel quelle branche publier : **Settings › Environments › Production › Branch Tracking**, mets le nom de la branche de la version web, **Save**, puis **Deployments › Redeploy**.

Chaque `git push` sur cette branche republie le site automatiquement.
