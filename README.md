# Bot Discord — g€nerat0r by NADIR

## Installation

```bash
cd bot
pip install -r requirements.txt
```

## Configuration

1. Copie `.env.example` en `.env`
2. Mets ton token Discord dans `.env` :
   ```
   DISCORD_TOKEN=ton_token_ici
   ```

## Lancement

```bash
python bot.py
```

## Structure des dossiers

```
bot/
├── bot.py            ← Script principal
├── requirements.txt
├── .env              ← Token (à créer)
├── .env.example
├── data/
│   ├── panel_data.json     ← Config + stats + giveaways
│   ├── guild_backup.json   ← Dernière backup serveur
│   └── event_dedupe.json   ← Déduplication interne
├── panel_dbs/        ← Stocks du générateur (1 fichier .txt par bouton)
└── osint_dbs/        ← Bases OSINT (1 dossier par bouton)
```

## Nouvelles fonctionnalités

### /paneldb — DB multi-format avec DM automatique

Quand tu utilises `/paneldb bouton`, le bot accepte :
- Un fichier **`.txt`** (une entrée par ligne)
- Un fichier **`.json`** (liste de strings, ou objet avec clé `lines`/`data`/`entries`…)
- Un **pavé de texte** collé directement dans Discord

Tu peux aussi joindre le fichier **directement dans la commande** avec le paramètre `fichier`.

**À chaque ajout de DB**, le bot envoie automatiquement un DM au owner du serveur :
> 📥 J'ai bien reçu la db **nom_fichier** pour le bouton **bouton** ! tqt elle est en place (X lignes ajoutées).

### /lock — Verrouillage de salon

- `/lock` dans un salon → personne ne peut plus écrire
- Si le salon est **déjà verrouillé**, le bot le dit
- `/unlock` → déverrouille le salon
- Si le salon n'est **pas verrouillé**, le bot le dit aussi
