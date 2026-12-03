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
| *70 | ne pas déranger, activer / désactiver : les appels de Claude vont en messagerie, sans notification |
| 200 / 201 | poste de bureau / softphone (portable) |

Pendant un enregistrement, `#` termine le message. Raccrocher le termine aussi.

Claude rappelle le poste d'où tu l'as appelé : 201 si tu as appelé du portable, 200 du bureau. Si ce poste
n'est pas connecté (portable hors du Wi-Fi), il sonne l'autre. Softphone sur le 201 :
[docs/INSTALL-LXC-fr.md](docs/INSTALL-LXC-fr.md#softphone-sur-le-portable-201).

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
| `tts_provider = "pocket"`, `pocket_voice` | voix de Claude par Pocket TTS de Kyutai (`estelle` en français) ; `pocket_quantize = true` : ~15 % plus rapide |
| `live_calls`, `live_silence`, `live_patience` | conversation en direct |
| `codecs` | `g722,ulaw,alaw` par défaut, ou `opus` |
| `answer_settle` | pause après le décroché, pour ne pas couper le début |

## Commandes

`phone -h` liste tout, groupé par thème, et `phone COMMANDE -h` détaille une commande. Pour rendre `phone`
disponible dans tous les dossiers, lance une fois `.venv/bin/phone link`.

**Au quotidien**

```bash
phone status                  # services, poste enregistré, santé
phone list                    # sessions Claude en ligne et leur numéro (301…)
phone attach                  # rejoindre Claude dans tmux (Ctrl-b d pour ressortir)
phone vm                      # questions laissées en messagerie
phone logs -f                 # journal du daemon en direct (ou : phone logs asterisk / whisper)
phone restart [daemon]        # redémarrer un service, ou tous
```

**Réglages** (appliqués tout de suite, config.toml garde ses commentaires)

```bash
phone codec g722              # ou opus, ulaw… ; sans argument : le codec actuel
phone whisper base-q8_0       # modèle de transcription (small-q8_0 : plus précis, plus lent) ; --beam 5
phone voice claude fr_FR-upmc-medium:pierre   # voix de Claude (ou operator, whisper)
phone voice claude pocket     # Pocket TTS de Kyutai (installé au 1er usage, ~1,2 Go) ; phone voice claude piper : retour à Pierre
phone config show [mot]       # tous les réglages, * = changés dans config.toml
phone config set live_patience 6
phone config unset codecs     # retour au défaut
phone config edit             # ouvrir config.toml, puis appliquer
phone hold-music --file musique.wav   # musique d'attente ; --volume -30 plus bas ; --reset : celle d'origine
```

**Partages SMB** (dossiers d'une autre machine, pour Claude)

```bash
phone smb add code //192.168.1.27/Data/Code -u theo   # demande le mot de passe, jamais montré à Claude
phone smb list                # partages enregistrés
phone smb test code           # vérifier la connexion
phone smb ls code [dossier]   # lister un dossier
phone smb rm code
```

Ensuite, dis à Claude « travaille sur le partage code » : il copie le dossier, travaille dessus, puis renvoie
les fichiers modifiés (`smb_pull` / `smb_push`), sans écraser ce qui a changé entre-temps.

**Depuis Windows** : un `phone.cmd` placé dans le PATH lance la même commande sur la CT
(`ssh -t -q -i <clé> claude@192.168.1.23 phone %*`), voir [docs/INSTALL-LXC-fr.md](docs/INSTALL-LXC-fr.md).

## Tests

```bash
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest
```

Les tests utilisent un dossier temporaire et un faux appel. Ils n'ont besoin ni d'Asterisk, ni d'audio, ni de whisper.

## Dépannage

- **Pas de son :** vérifie `lan_ip` (`phone config get lan_ip`), puis lance `phone config && phone restart asterisk`.
- **Le poste ne s'enregistre pas :** `phone status` liste les contacts, et `phone secret sip` affiche le mot de passe SIP.
- **Texte non tapé :** la session doit apparaître dans `phone list`, et le panneau tmux doit exécuter `claude`.
- **Nom absent de l'écran :** il faut `send_pai` / `send_rpid` sur le poste, déjà présents dans `asterisk/pjsip.conf.tmpl`.

Les choix techniques sont expliqués dans [docs/build-notes.md](docs/build-notes.md).

## Crédits

Projet original de [@risingpower](https://www.instagram.com/risingpower/), construit avec Claude Code. Le portage Linux et la version française sont aussi faits avec Claude Code.

## Licence

MIT. Voir [LICENSE](LICENSE).
