# Installer claude-phone dans une LXC Debian 13 (Proxmox)

Ce fork fait tourner claude-phone sous Linux. Tout est local et gratuit : Asterisk (standard téléphonique),
whisper.cpp (reconnaissance vocale), Piper (synthèse vocale). Le « téléphone » est Linphone, sur ton PC
Windows ou ton smartphone Android/iOS. Seul Claude Code demande un abonnement Claude (ou une clé API).

Différences avec l'original Mac :

| Mac (original) | Ce fork |
|---|---|
| Sessions Claude Code dans des onglets iTerm2 | Sessions Claude Code dans des **panneaux tmux** (via SSH) |
| Voix macOS `say` | **Piper** (voix neuronales locales) |
| Trousseau macOS | `~/.claude-phone/secrets.json` (droits 600) |
| launchd | **systemd --user** |
| Alertes de réunion (Calendrier Mac) | Non disponibles |

---

## 1. Créer la LXC sur Proxmox

Dans l'interface Proxmox : **Create CT**.

- **Template** : Debian 13 (à télécharger d'abord via *local → CT Templates → Templates*).
- **Unprivileged container** : coché. **Nesting** : coché (requis pour systemd --user).
- **CPU** : 4 cœurs (2 au minimum). **RAM** : 4 Go (2 Go au minimum avec un petit modèle whisper). **Disque** : 20 Go.
- **Réseau** : `vmbr0`, **IP fixe** (par exemple `192.168.1.60/24` avec ta passerelle), ou DHCP avec une
  réservation sur ta box. L'IP ne doit pas changer, les téléphones s'y enregistrent.

Si le pare-feu Proxmox est activé sur la CT, ouvre **UDP 5060** (SIP) et **UDP 10000-10100** (audio)
depuis ton réseau local.

## 2. Préparer la CT (en root, dans la console Proxmox)

```bash
apt update && apt install -y sudo git openssh-server
adduser claude                 # le compte qui fera tourner Claude Code
usermod -aG sudo claude
```

Ensuite, **connecte-toi en SSH avec ce compte** (pas via `su`, sinon systemd --user ne démarre pas) :

```bash
ssh claude@192.168.1.60
```

## 3. Installer

```bash
git clone <URL de ton fork> claude-phone && cd claude-phone
sudo scripts/install-debian.sh   # paquets + services utilisateur au démarrage (~2 min)
scripts/build-asterisk.sh        # ~15-25 min
scripts/build-whisper.sh         # ~3-5 min
python3 -m venv .venv && .venv/bin/pip install -e .
```

## 4. Configurer

```bash
mkdir -p ~/.claude-phone && cp config.example.toml ~/.claude-phone/config.toml
nano ~/.claude-phone/config.toml
```

À régler :
- `owner_name = "TonPrénom"` (les outils s'appelleront `call_tonprenom` / `notify_tonprenom`).
- `ring_ext = "201"` (déjà la valeur par défaut, c'est Linphone).
- `whisper_language = "fr"` si tu veux **parler en français** à Claude. Les messages de l'opérateur restent en anglais.
- `whisper_threads` = le nombre de cœurs de la CT.
- **Choix du modèle whisper** : sur CPU, whisper encode toujours une fenêtre de 30 s, même pour une phrase courte,
  donc le temps de transcription dépend surtout du modèle et du processeur. Il doit rester bien sous 10 s.
  Mesure réelle sur un Ryzen 3 PRO 3200GE (4 cœurs, 35 W), pour une phrase de 3 s :

  | Modèle | 2 threads | 4 threads |
  |---|---|---|
  | `ggml-base-q5_1.bin` (60 Mo) | 6,7 s | **3,5 s** |
  | `ggml-small-q5_1.bin` (190 Mo) | 26 s | 15 s |

  Sur un petit CPU, prends donc `whisper_model = "ggml-base-q8_0.bin"` (plus rapide que q5_1 sur CPU, et avec `whisper_beam = 5`, le défaut, il fait moins d'erreurs pour ~0,1 s ; mesuré sur Ryzen 3 PRO 3200GE, 4 cœurs : base-q8_0 + beam 1,7 s par phrase, small-q8_0 4,6 s, small-q5_1 6,9 s) : il transcrit correctement le français
  parlé clairement. Le modèle par défaut (large-v3-turbo) n'est utilisable qu'avec un CPU de bureau récent.
  Pour tester ton CPU après l'étape 5 :
  `time curl -s -F file=@<un .wav> http://127.0.0.1:8910/inference`.

## 5. Démarrer les services

```bash
.venv/bin/phone install-services   # télécharge le modèle whisper choisi puis lance tout
.venv/bin/phone status
.venv/bin/phone secret sip         # mot de passe SIP pour Linphone : note-le
```

Les journaux se trouvent dans `~/.claude-phone/logs/` (`phone.log`, `asterisk.out`, `whisper.out`, `daemon.out`).

## 6. Configurer Linphone

Le plus simple pour tester : **Linphone sur ton PC Windows** (https://linphone.org). Ça marche aussi sur Android.

*Utiliser un compte SIP* (pas de compte linphone.org) :
- **Nom d'utilisateur** : `201`
- **Mot de passe** : celui affiché par `phone secret sip`
- **Domaine** : l'IP de la CT, par exemple `192.168.1.60`
- **Transport** : UDP

`phone status` doit ensuite afficher le contact `201` comme *Avail*. **Appelle le 600** : tu dois t'entendre
(test d'écho). Le 601 joue une tonalité.

> Sur mobile, Linphone doit rester ouvert en arrière-plan pour recevoir les appels : sans serveur de push,
> iOS peut l'endormir. Linphone Desktop sur le PC est plus fiable pour les premiers essais.

## 7. Installer et brancher Claude Code

```bash
curl -fsSL https://claude.ai/install.sh | bash   # puis ouvre un nouveau shell
claude                                           # connecte-toi une première fois, puis quitte
scripts/setup-claude.sh                          # serveur MCP + 4 hooks + instructions CLAUDE.md
```

## 8. Utilisation au quotidien

Lance toujours Claude Code **dans tmux**, c'est ce qui permet au téléphone d'écrire dans la session :

```bash
tmux new -s projet1        # ou: tmux attach -t projet1
cd ~/mon-repo && claude
```

- Demande-lui « appelle-moi quand tu as fini » : Linphone sonne, avec `repo/branche` comme nom d'appelant.
- `phone list` affiche l'extension de chaque session (301 à 399). Appelle-la et parle : ta phrase est tapée dans la session.
- Le **0** est l'opérateur, le **9** envoie un message à toutes les sessions, le **500** est la messagerie vocale.
- Tu peux fermer SSH : tmux et les services continuent de tourner. Reviens avec `tmux attach`.

## La commande `phone`

`phone link` la rend disponible dans tous les dossiers (lien dans `/usr/local/bin`). `phone -h` liste tout,
groupé par thème. Les réglages se changent sans éditer de fichier et s'appliquent tout de suite :

```bash
phone codec opus            # ou g722 (défaut), ulaw…  ; sans argument : le codec actuel
phone whisper small-q8_0    # change de modèle (téléchargé si besoin) ; phone whisper --beam 5
phone voice claude fr_FR-upmc-medium:pierre
phone voice claude pocket   # Pocket TTS (voir plus bas) ; phone voice claude piper pour revenir à Piper
phone config show whisper   # réglages contenant « whisper » (* = changés dans config.toml)
phone config set live_patience 6
phone config unset codecs   # retour au défaut
phone config edit           # config.toml dans nano, puis appliqué
phone logs -f               # journal du daemon en direct (phone logs asterisk, phone logs whisper)
phone attach                # rejoindre Claude dans tmux
```

Depuis le PC Windows, un `phone.cmd` dans un dossier du PATH lance la même commande sur la CT par SSH :

```bat
@echo off
ssh -t -q -i "%USERPROFILE%\.ssh\ma_cle" claude@192.168.1.23 phone %*
```

## Dossiers distants (SMB / partage Windows)

La CT non privilégiée ne peut pas monter de partage SMB ; claude-phone parle SMB lui-même. Enregistre le
partage une fois (le mot de passe est demandé, gardé dans `~/.claude-phone/secrets.json`, jamais montré à Claude) :

```bash
phone smb add site //192.168.1.10/Projets/site -u theo          # compte local du PC
phone smb add docs //nas/Documents -u theo -d MAISON            # compte de domaine
phone smb list                                                  # partages enregistrés
phone smb test site                                             # vérifier la connexion
phone smb rm site
```

Ensuite, dis simplement à Claude « travaille sur le partage site ». Il a les outils `smb_shares`, `smb_list`,
`smb_read`, `smb_write`, `smb_pull` et `smb_push` : il copie le dossier dans `~/.claude-phone/smb/<nom>/`,
travaille dessus, puis renvoie les fichiers modifiés. Un fichier changé sur le PC entre-temps est signalé
comme conflit et n'est pas écrasé ; une suppression n'est propagée que si on la demande. Les dossiers
`node_modules`, `.venv` et caches ne sont pas copiés. Redémarre Claude (dans tmux) après la mise à jour pour
qu'il voie ces outils.

Côté Windows : partage le dossier (Propriétés → Partage), avec un compte qui a un mot de passe, et autorise
« Partage de fichiers et d'imprimantes » dans le pare-feu pour le réseau privé.

## Dépannage

- **`install-services` dit que systemd --user est injoignable** : vérifie que *Nesting* est activé sur la CT, que tu
  es connecté en SSH directement avec le compte, et relance `sudo loginctl enable-linger $USER`.
  En attendant, `phone up` lance tout sans systemd.
- **L'appel se connecte, mais pas de son** : pare-feu (UDP 10000-10100), ou `lan_ip` incorrect. Fixe `lan_ip` dans la
  config, puis lance `phone config` et `phone restart asterisk`.
- **Linphone ne s'enregistre pas** : vérifie qu'il est dans le même sous-réseau que `lan_cidr` (le /24 de la CT par défaut).
- **Transcription lente** : prends un modèle plus petit (`ggml-base-q5_1.bin`, voir l'étape 4), puis
  `phone install-services` (qui redémarre whisper si sa ligne de commande a changé).
- **« I couldn't reach that tab »** : la session n'a pas été lancée dans tmux, ou le panneau a été fermé.

## Voix Pocket TTS (optionnelle)

[Pocket TTS](https://github.com/kyutai-labs/pocket-tts) (Kyutai) est une autre voix locale et gratuite, qui tourne
sur le processeur. `phone voice claude pocket` l'installe dans
`~/.claude-phone/pocket-tts` (PyTorch pour CPU, ~1,2 Go, plus ~0,9 Go de modèles), puis lance le service
`pocket`, qui garde le modèle chargé (~1 Go de RAM).

- En français, la voix est `estelle` ; les autres voix du catalogue (`marius`, `alba`…) marchent aussi avec le
  modèle français. Imiter une voix depuis un fichier audio (`phone voice claude pocket /chemin/voix.wav`) demande
  d'accepter les conditions sur [huggingface.co/kyutai/pocket-tts](https://huggingface.co/kyutai/pocket-tts), puis
  `~/.claude-phone/pocket-tts/bin/hf auth login` sur le LXC et `phone restart pocket`.
- Sur 4 cœurs, la voix se génère environ 1,2 fois plus vite qu'elle ne se parle : la première phrase arrive
  au bout de 2 à 3 s, la suite se prépare pendant qu'elle est lue. Piper reste plus rapide.
- Si le service ne répond pas, Piper prend le relais, phrase par phrase : un appel n'est jamais muet.
- `phone voice claude piper` revient à Pierre et arrête le service. `phone logs pocket` montre son journal.

## Softphone sur le portable (201)

Le 201 est un second poste à toi : une appli SIP sur le portable. Claude rappelle le poste d'où tu l'as appelé
(201 depuis le portable, 200 depuis le bureau) ; si ce poste n'est pas connecté, il sonne l'autre.

1. Installer une appli SIP gratuite : **Linphone** (Android, iOS) ou **Zoiper**.
2. Le mot de passe SIP (le même pour le 200 et le 201) : `phone secret sip` sur le LXC.
3. Ajouter un compte SIP (dans Linphone : « Utiliser un compte SIP ») :
   - nom d'utilisateur : `201`
   - mot de passe : celui de `phone secret sip`
   - domaine / serveur : `192.168.1.23` (port 5060)
   - transport : **UDP**
4. Codecs : garder **G722** et **PCMU** (G711), désactiver les autres (Opus compris).
5. `phone status` doit lister `201` parmi les contacts.

À savoir :

- Asterisk n'accepte que le réseau local (`lan_cidr`) : le 201 marche sur le Wi-Fi de la maison. Ailleurs, il
  se déconnecte et Claude appelle le 200 (ou laisse un message).
- Android : autoriser l'appli à tourner en arrière-plan (pas d'optimisation de batterie), sinon elle se
  déconnecte et ne sonne plus. iOS coupe les applis en arrière-plan : le 201 n'y sonne que si l'appli est ouverte.
- `*70` active ou désactive « ne pas déranger », du 200 comme du 201.

