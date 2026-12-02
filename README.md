# claude-phone (Linux)

Un vrai téléphone de bureau SIP devient la ligne entre toi et tes sessions Claude Code.
Claude t'appelle quand il a besoin d'une décision, et tu l'appelles pour lui parler de vive voix.

Fork Linux (Debian 13, conteneur LXC Proxmox) de [risingpower/claude-phone](https://github.com/risingpower/claude-phone),
entièrement en français et 100 % local : Asterisk, whisper.cpp, Piper et un petit daemon Python.
Ta voix ne quitte jamais la machine.

## Fonctionnalités

- **Claude t'appelle** : l'outil MCP `call_<nom>` fait sonner le poste et affiche `repo/branche`. Il pose sa question, et ta réponse lui revient en texte.
- **Claude te prévient** : `notify_<nom>` sonne, lit une courte annonce et raccroche.
- **Tu appelles Claude** : chaque session a son poste (301-399), fixe par projet. Tu parles, et c'est tapé dans sa fenêtre tmux.
- **Conversation en direct** : Claude répond à voix haute, phrase par phrase, avec une musique d'attente pendant qu'il travaille, puis te rend la parole.
- **Secrétaire (0)** : dis le projet voulu et elle te passe la bonne session. `transfer_call` permet aussi à une session de te transférer vers une autre.
- **Messagerie (500)** : les questions sans réponse allument le voyant. Tu y réponds plus tard.
- **Noms à l'écran** : le nom de la ligne s'affiche pendant l'appel, et l'annuaire XML liste les projets (Grandstream et Yealink).
- **Partages SMB** : Claude peut travailler sur un dossier d'une autre machine (`phone smb add`, outils `smb_*`).
- **Mots anglais dans le français** : whisper reconnaît « web app », « commit », « pull request »… Tu peux ajouter tes propres corrections.

## Plan de numérotation

| Poste | Rôle |
|---|---|
| 301-399 | sessions Claude Code (`phone list`), un numéro fixe par projet |
| 0 | Secrétaire : « passe-moi le backend » |
| 9 | toutes les sessions : ton message est envoyé à chacune |
| 500 | messagerie |
| 7233 | jeu du coffre-fort (S-A-F-E) |
| 600 / 601 | test d'écho / tonalité 1 kHz |
| 200 / 201 | poste de bureau / Linphone |

Pendant un enregistrement, `#` termine le message. Raccrocher le termine aussi.

## Installation

Guide pas à pas : **[docs/INSTALL-LXC-fr.md](docs/INSTALL-LXC-fr.md)**. En résumé :

```bash
scripts/build-asterisk.sh                   # Asterisk 22 (+ codec Opus) dans ~/.claude-phone/asterisk
python3 -m venv .venv && .venv/bin/pip install -e .
cp config.example.toml ~/.claude-phone/config.toml   # owner_name, language = "fr", lan_ip, ring_ext
.venv/bin/phone install-services            # asterisk, whisper, daemon sous systemd --user
.venv/bin/phone status
```

Il faut ensuite brancher Claude Code : le serveur MCP (`claude mcp add --scope user claude-phone -- "$PWD/.venv/bin/phone" mcp`),
les quatre hooks (SessionStart, SessionEnd, UserPromptSubmit, Stop) et
[docs/claude-md-snippet.md](docs/claude-md-snippet.md) dans `~/.claude/CLAUDE.md`. Les sessions Claude tournent dans **tmux**.

Le matériel testé est le Grandstream (poste 200) et Linphone. La configuration d'un Yealink T31P est dans [docs/t31p-setup.md](docs/t31p-setup.md).

## Réglages utiles (`~/.claude-phone/config.toml`)

| Clé | Effet |
|---|---|
| `language = "fr"` | invites, voix et transcription en français |
| `whisper_model`, `whisper_beam` | précision et vitesse de la transcription (`ggml-base-q8_0.bin` + beam 5 : ~1,7 s par phrase sur 4 cœurs) |
| `whisper_words`, `[corrections]` | mots à faire connaître à whisper, et corrections « entendu = voulu » |
| `piper_voice`, `operator_voice` | voix de Claude et de la Secrétaire (Piper, `modèle:locuteur`) |
| `live_calls`, `live_silence`, `live_patience` | conversation en direct |
| `codecs` | `g722,ulaw,alaw` par défaut, ou `opus` |
| `answer_settle` | pause après le décroché, pour ne pas couper le début |

## Commandes

```bash
phone status | list | vm             # état, sessions, messagerie
phone restart daemon                 # après un changement de config
phone config                         # régénère la config Asterisk
phone hold-music --file musique.wav  # musique d'attente (--reset pour revenir à celle d'origine)
phone smb add code //192.168.1.27/Data/Code -u theo   # demande le mot de passe
tail -f ~/.claude-phone/logs/phone.log
```

## Tests

```bash
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest
```

Les tests utilisent un dossier temporaire et un faux appel. Ils n'ont besoin ni d'Asterisk, ni d'audio, ni de whisper.

## Dépannage

- **Pas de son :** vérifie `lan_ip`, puis lance `phone config && phone restart asterisk`.
- **Le poste ne s'enregistre pas :** `phone status` liste les contacts, et `phone secret sip` affiche le mot de passe SIP.
- **Texte non tapé :** la session doit apparaître dans `phone list`, et le panneau tmux doit exécuter `claude`.
- **Nom absent de l'écran :** il faut `send_pai` / `send_rpid` sur le poste, déjà présents dans `asterisk/pjsip.conf.tmpl`.

Les choix techniques sont expliqués dans [docs/build-notes.md](docs/build-notes.md).

## Crédits

Projet original de [@risingpower](https://www.instagram.com/risingpower/), construit avec Claude Code. Le portage Linux et la version française sont aussi faits avec Claude Code.

## Licence

MIT. Voir [LICENSE](LICENSE).
