# Veille alternance

Un petit programme qui surveille les offres d'alternance des entreprises que je vise et m'envoie une
notification sur mon téléphone quelques minutes après leur publication, pour postuler parmi les
premiers.

Je cherche une alternance de 24 mois à partir de septembre 2027 (rythme 2 semaines école,
2 semaines entreprise, ESIEA), partout en France : IA et Forward Deployed Engineer, développement
full-stack, DevOps et cloud, DevSecOps.

**Il ne postule jamais tout seul.** Il trouve, trie et prévient ; la candidature reste à faire à la
main.

## Ce qu'il fait

1. **Il lit les offres** sur deux sources :
   - les sites carrières **Workday** des entreprises de `config.json` (Valeo, Thales, Airbus,
     Accenture, Sanofi, Mondelez, RATP, Banque de France, Hitachi, NVIDIA, Expanscience), par
     l'API publique de recherche que ces sites utilisent eux-mêmes, sans compte ;
   - **La bonne alternance**, l'API officielle de l'État, si un jeton d'accès est fourni (voir plus
     bas).
2. **Il garde une offre** seulement si son titre parle d'alternance ou d'apprentissage, d'un métier
   visé (développement, logiciel, data, IA, DevOps, cloud, cyber, informatique…), et si elle est en
   France : son lieu dit « France », donne un code postal ou une ville française connue
   (`french_places`). Une offre à l'étranger (`foreign_places`) est écartée. Une offre sans lieu
   précis, ou avec une ville inconnue, n'est gardée que si son titre est en français
   (« alternance », « apprenti(e) »…) : un « apprenticeship » sans pays est presque toujours au
   Royaume-Uni, aux États-Unis ou en Suisse. Il écarte aussi les stages, les CDI, et les « offres »
   des écoles qui vendent en fait une formation (`excluded_tenants`).
3. **Il range chaque offre dans une piste** : IA / FDE, Dev, DevOps ou DevSecOps.
4. **Il se souvient** des offres déjà vues (`state/seen.json`) et ne prévient que des nouvelles.
5. **Il envoie une notification** par nouvelle offre, avec un bouton qui ouvre l'annonce, et ajoute
   l'offre à `state/offres.csv`, dans l'ordre des colonnes du Google Sheet de suivi.

Au premier passage réussi de chaque source, il enregistre les offres déjà en ligne **sans notifier**,
pour ne pas recevoir des centaines d'alertes d'un coup. Une source qui a échoué jusque-là (site en
panne, trop de requêtes) fait de même le jour où elle répond enfin.

Un passage prend une vingtaine de secondes : les entreprises sont interrogées en parallèle, mais
chaque site reçoit une seule requête à la fois, avec une pause, et le watcher attend puis réessaie
quand un site répond « trop de requêtes ».

## Recevoir les alertes sur le téléphone (ntfy)

[ntfy](https://ntfy.sh) est gratuit et ne demande pas de compte. Les alertes sont publiées sur un
« sujet » : **quiconque connaît son nom peut les lire**. Il doit donc être long et aléatoire, et ne
jamais être écrit dans le dépôt.

1. Choisir un nom de sujet :
   ```bash
   python3 -c "import secrets; print('alternance-' + secrets.token_urlsafe(18))"
   ```
2. Installer l'application ntfy (Android ou iPhone) et **s'abonner** à ce sujet.
3. Donner le sujet au watcher : dans un fichier `.env` à côté de `watcher.py` (ignoré par Git), ou
   dans le secret `NTFY_TOPIC` sur GitHub.
   ```
   NTFY_TOPIC=alternance-...
   ```
4. Tester : `python3 watcher.py --test-notify`.

Autre possibilité, si un jour je préfère les e-mails : un envoi par Gmail avec un mot de passe
d'application. Ce n'est pas fait ; ntfy suffit et ne demande aucun mot de passe.

## Lancer

Python 3.10 ou plus, sans aucune dépendance à installer.

```bash
python3 watcher.py --dry-run      # montre ce qui serait gardé, sans rien enregistrer ni envoyer
python3 watcher.py                # un passage normal
python3 watcher.py --test-notify  # une notification d'essai
```

La sortie donne, pour chaque entreprise, le nombre d'offres lues, d'alternances et d'offres
gardées : c'est le premier endroit où regarder si une source ne répond plus.

## Le faire tourner toutes les 15 minutes

### Avec GitHub Actions (recommandé)

Le workflow `.github/workflows/watch.yml` lance un passage toutes les 15 minutes. La mémoire des
offres déjà vues passe d'un passage à l'autre par le cache de GitHub Actions.

1. Créer un dépôt GitHub et y pousser ce dossier.
2. Dans *Settings → Secrets and variables → Actions*, ajouter le secret `NTFY_TOPIC` (et
   `LBA_TOKEN` si besoin).
3. Dans l'onglet *Actions*, lancer une première fois « Veille alternance » à la main : ce passage
   enregistre les offres existantes sans notifier.

À savoir :
- **Dépôt public** : minutes illimitées. Rien de secret n'est dans le dépôt (le sujet ntfy et le
  jeton sont des secrets GitHub), mais la liste des entreprises visées est visible. GitHub met en
  pause les tâches planifiées d'un dépôt public sans activité pendant 60 jours : un commit de temps
  en temps suffit.
- **Dépôt privé** : 2 000 minutes gratuites par mois. Chaque passage compte pour une minute, soit
  environ 2 900 minutes par mois toutes les 15 minutes : il faut alors passer le `cron` à
  `*/30 * * * *` (environ 1 450 minutes).
- GitHub peut retarder une tâche planifiée de quelques minutes aux heures chargées.

### Avec cron, sur un ordinateur allumé

```bash
crontab -e
# puis ajouter la ligne :
*/15 * * * * cd ~/alternance-watcher && /usr/bin/python3 watcher.py >> state/cron.log 2>&1
```

Ça ne marche que quand l'ordinateur est allumé.

## Ajouter une entreprise

Si son site carrières est sur Workday (l'adresse contient `myworkdayjobs.com`), il suffit d'une
ligne dans `workday` de `config.json`. Dans une adresse comme

```
https://valeo.wd3.myworkdayjobs.com/fr-FR/Valeo_Jobs/job/...
```

`tenant` est `valeo`, `host` est `wd3` et `site` est `Valeo_Jobs` (ce qui suit la langue) :

```json
{ "company": "Valeo", "tenant": "valeo", "site": "Valeo_Jobs", "host": "wd3" }
```

Puis `python3 watcher.py --dry-run` pour vérifier qu'elle répond. Pour un groupe mondial, `facets` limite la recherche à un pays, comme le filtre « Pays » du site : par exemple `"facets": { "locationCountry": ["<identifiant de la France>"] }` pour Accenture. L'identifiant se trouve dans la réponse de l'API, sous `facets`. Beaucoup de grands groupes
(Orange, BNP Paribas, Société Générale, Capgemini, Safran…) n'utilisent pas Workday : il faudrait
une source de plus pour chacun.

Les filtres (mots du contrat, des métiers, des lieux, mots exclus) sont aussi dans `config.json`.
Une espace au début ou à la fin d'un mot veut dire « mot entier » (`" ia "` ne trouve pas
« m**ia**mi »). Les accents et les majuscules ne comptent pas.

## La bonne alternance

L'API de l'État regroupe les offres de La bonne alternance, de France Travail et de leurs
partenaires. Le watcher l'interroge pour toute la France (`departements` vide ; `["75", "92"]` le limiterait à
ces départements) et les métiers de l'informatique (codes
ROME M1801, M1802, M1805, M1806, M1810), niveau bac+5.

Il faut un jeton : créer un compte sur
[api.apprentissage.beta.gouv.fr](https://api.apprentissage.beta.gouv.fr/fr/compte/profil), générer
une clé, puis la mettre dans `LBA_TOKEN` (`.env` ou secret GitHub). Sans jeton, cette source est
simplement ignorée. Elle n'a pas encore été testée avec un vrai jeton.

## Ce qu'il ne fait pas

- **Il ne postule pas**, ne crée aucun compte et ne remplit aucun formulaire.
- **Il ne lit pas LinkedIn** : le scraping est interdit par les conditions de LinkedIn. Plus tard,
  il pourrait lire les alertes e-mail de LinkedIn arrivées dans Gmail.
- **Il n'écrit pas dans le Google Sheet de suivi** : il faudrait un compte de service Google. En
  attendant, `state/offres.csv` a les mêmes colonnes et s'importe dans le Sheet.
- Il ne lit que les titres et les lieux : une offre au titre vague peut être manquée, et une offre
  hors sujet au titre trompeur peut passer.
