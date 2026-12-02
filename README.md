# ZL-Ansible Dashboard

Et let, mørkt og responsivt dashboard til Ansible-playbooks på en Linux-server.

Dashboardet scanner `/root/ansible` rekursivt, viser alle mapper og alle
`.yml`/`.yaml`-filer i et foldbart træ, starter playbooks med ét klik og streamer
Ansible-output live til terminalen. Playbooks og mapper kan oprettes, redigeres,
omdøbes, flyttes og slettes direkte i UI. Kørsler, output og skemalægninger gemmes
i SQLite.

## Funktioner

- Mappetræ med alle mapper og alle `.yml`/`.yaml`-filer, også tomme mapper
- Opret, rediger, omdøb, flyt og slet playbooks og mapper
- Kør playbook med `ansible-playbook` og live stdout/stderr via SSE
- **Kopiér output**-knap i terminalen, der kopierer hele outputtet fra den aktuelle kørsel eller historiske kørsel
- SUCCESS/FAILED/STOPPET-status, exit code, start/slut og varighed
- Stop-knap til igangværende kørsler
- Skemalægning: manuel, hver time, 2/4/6 timer, dagligt og ugentligt
- Skemalægninger og historik gemmes i SQLite og overlever genstart
- Historik med klikbar output-visning
- Indbygget YAML-editor med Ctrl+S, konfliktkontrol og sikker atomisk lagring
- Hosts-editor til `/etc/ansible/hosts` med `ansible-inventory`-validering
- Send eksisterende offentlig SSH-nøgle til en server med engangsadgangskode
- Ping-værktøj med gemte `/24`-subnets: skriv fx `53` for `192.168.110.53`
- Kontinuerlig ping med live output og Stop-knap
- Interaktiv lokal CLI på selve Ansible-serveren via xterm.js og WebSocket
- Vault / Group Vars-editor med gruppekort, `vars.yml` og krypteret `vault.yml`
- Mørkt DevOps-design med Tailwind CSS og Lucide-ikoner
- Lokale frontend-assets – ingen CDN eller internetkrav i browseren
- Binder til `0.0.0.0:5000` med session-login, CSRF og login-rate-limit
- Nægter at starte eksternt uden `DASHBOARD_PASSWORD` og `DASHBOARD_SECRET_KEY`

## Krav

- Ubuntu/Debian (installeren understøtter disse; andre Linux-distributioner kan bruges manuelt)
- Python 3.10 eller nyere
- Git til kloning og opdatering fra GitHub
- Ansible (`ansible-playbook`, `ansible-inventory` og `ansible-vault` i PATH)
- `iputils-ping` (`/usr/bin/ping`) til ping-funktionen
- En Ansible-inventory, fx `/etc/ansible/hosts`
- En offentlig SSH-nøgle, fx `/root/.ssh/id_ed25519.pub`
- Root-adgang, fordi `/root/ansible`, `/etc/ansible/hosts` og SSH-nøgler typisk kræver det
- Systemd er anbefalet, men ikke krævet; uden systemd kan appen startes manuelt

Kontrollér installationen:

```bash
python3 --version
git --version
ansible-playbook --version
ls -la /root/ansible
```

## Hurtig installation fra GitHub

Repoet er privat. Log ind på GitHub med en konto, der har adgang, og klon det på
Ubuntu-serveren:

```bash
git clone https://github.com/peternord0198/ansible-dashboard.git
cd ansible-dashboard
sudo ./install.sh
```

Installeren skal køre som `root`, fordi dashboardet bruger `/root/ansible`,
`/etc/ansible`, SSH-nøgler og vault-filer.

`install.sh` gør følgende:

- Installerer `python3-venv`, `ansible`, `iputils-ping`, `openssh-client` og `curl`
- Opretter `.venv` og installerer `requirements.txt`
- Opretter `.env` med tilfældig adgangskode og secret key
- Opretter standardstierne, hvis de mangler:
  - `/root/ansible`
  - `/etc/ansible/hosts`
  - `/etc/ansible/group_vars`
  - `/root/.ssh/id_ed25519`
  - `/root/.ssh/known_hosts`
  - `/root/.vault_pass`
- Opretter og starter systemd-servicen `ansible-dashboard`
- Tjekker at `/login` svarer
- Printer URL, brugernavn og den genererede adgangskode én gang

Eksisterende `.env`, database, logs, inventory, SSH-nøgler og vault-fil
overskrives ikke ved genkørsel.

Åbn dashboardet på:

```text
http://<server-ip>:5000
```

Hvis maskinen har UFW aktiveret, skal porten åbnes — eller endnu bedre bruges
VPN/SSH-tunnel:

```bash
sudo ufw allow 5000/tcp
```

## Opdatering

```bash
cd /root/ansible-dashboard
git pull
sudo ./install.sh
```

Installeren bevarer `.env`, database og logs og genstarter servicen.

## Manuel installation

Hvis installationen skal foregå uden `install.sh`:

```bash
cd /root/ansible-dashboard

sudo apt update
sudo apt install -y python3-venv ansible iputils-ping

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

cp .env.example .env
# ret .env med egne værdier
chmod 600 .env

.venv/bin/python app.py
```

Brug en lang, tilfældig adgangskode og secret key i `.env` – ikke
eksempelværdierne fra `.env.example`.

## Start og stop

Ved normal installation startes dashboardet automatisk som service:

```bash
sudo systemctl start ansible-dashboard
sudo systemctl stop ansible-dashboard
sudo systemctl restart ansible-dashboard
sudo systemctl status ansible-dashboard
```

Se logs:

```bash
sudo journalctl -u ansible-dashboard -f
```

Uden systemd kan appen startes manuelt:

```bash
cd /root/ansible-dashboard
.venv/bin/python app.py
```

Dashboardet lytter på `0.0.0.0:5000` og kræver login via ZL-Ansible
login-siden. Brugernavn og adgangskode læses fra `.env` i projektmappen.
Sessionen udløber, når browseren lukkes. Hvis `DASHBOARD_PASSWORD` eller
`DASHBOARD_SECRET_KEY` mangler, nægter appen at starte på en ikke-loopback-adresse.

Vil du i stedet kun bruge localhost, kan du sætte `DASHBOARD_HOST=127.0.0.1` i
`.env` og åbne `http://127.0.0.1:5000` via en SSH-tunnel:

```bash
ssh -L 5000:127.0.0.1:5000 root@din-server
```

## Konfiguration

Følgende miljøvariabler kan ændres i `.env` eller i systemd-servicen:

| Variabel | Standard | Beskrivelse |
| --- | --- | --- |
| `ANSIBLE_ROOT` | `/root/ansible` | Rodmappe der scannes |
| `INVENTORY_PATH` | `/etc/ansible/hosts` | Inventory-fil der kan redigeres |
| `SSH_PUBLIC_KEY_PATH` | `/root/.ssh/id_ed25519.pub` | Offentlig nøgle der sendes |
| `KNOWN_HOSTS_PATH` | `/root/.ssh/known_hosts` | Known hosts til SSH |
| `GROUP_VARS_PATH` | `/etc/ansible/group_vars` | Mappe med Ansible group vars |
| `VAULT_PASSWORD_FILE` | `/root/.vault_pass` | Nøglefil til Ansible Vault |
| `SHELL_ENABLED` | `true` | Aktivér/deaktivér lokal CLI/shell |
| `PING_ENABLED` | `true` | Aktivér/deaktivér ping-funktionen |
| `PING_INTERVAL_SECONDS` | `1` | Sekunder mellem ping-pakker |
| `PING_TIMEOUT_SECONDS` | `2` | Ventetid på svar pr. ping |
| `PING_MAX_SESSIONS` | `3` | Maks. samtidige ping-sessioner pr. klient |
| `SCHEDULER_TIMEZONE` | `Europe/Copenhagen` | Tidszone for skemalagte kørsler |
| `DASHBOARD_DB` | `./ansible_dashboard.db` | SQLite-database |
| `DASHBOARD_HOST` | `0.0.0.0` | Bind-adresse |
| `DASHBOARD_PORT` | `5000` | Port |
| `DASHBOARD_USERNAME` | `root` | Login-brugernavn |
| `DASHBOARD_PASSWORD` | tom | Login-adgangskode; påkrævet ved `0.0.0.0` |
| `DASHBOARD_SECRET_KEY` | tom | Signeringsnøgle til session-cookie; påkrævet |

Appen indlæser automatisk `.env` fra projektmappen ved opstart. Eksempel:

```dotenv
DASHBOARD_HOST=0.0.0.0
DASHBOARD_PORT=5000
DASHBOARD_USERNAME=root
DASHBOARD_PASSWORD=skift-mig
DASHBOARD_SECRET_KEY=skift-til-en-lang-tilfaeldig-hemmelighed
INVENTORY_PATH=/etc/ansible/hosts
SSH_PUBLIC_KEY_PATH=/root/.ssh/id_ed25519.pub
KNOWN_HOSTS_PATH=/root/.ssh/known_hosts
GROUP_VARS_PATH=/etc/ansible/group_vars
VAULT_PASSWORD_FILE=/root/.vault_pass
SHELL_ENABLED=true
```

Bemærk: Session-login beskytter mod uautoriserede kald, men krypterer ikke
trafikken. Brug HTTPS, VPN eller SSH-tunnel, hvis dashboardet skal nås over
internettet.

## Filer og mapper

Knapperne **Ny mappe** og **Ny playbook** opretter som standard elementer i
`/root/ansible`. Højreklik på en mappe for at oprette en undermappe eller
playbook inde i den valgte mappe.

Højreklik på en mappe eller playbook for at **Rediger**, **Omdøb**, **Flyt** eller
**Slet**. Sletning af en mappe kræver, at mappenavnet skrives for at bekræfte, og
aktive kørsler under stien blokerer sletning. Omdøbning og flytning opdaterer
automatisk skemalægninger og historik. Symlinks og stier uden for `/root/ansible`
afvises.

## Hosts-editor

Knappen **Hosts** øverst redigerer inventory-filen fra `INVENTORY_PATH`
(standard `/etc/ansible/hosts`). Filen gemmes atomisk og valideres først med
`ansible-inventory --list`. Hvis filen er ændret af en anden siden åbningen,
returneres en konflikt, så ændringer ikke overskrives ved et uheld.

## SSH-nøgle

Knappen **SSH-nøgle** sender den offentlige nøgle fra `SSH_PUBLIC_KEY_PATH` til
en server. Adgangskoden bruges kun til den ene SSH-forbindelse og gemmes eller
logges ikke. Ukendte host keys vises med fingerprint og skal godkendes manuelt.
Ved kendt, men ændret host key stoppes installationen.

Nøglen lægges i brugerens `~/.ssh/authorized_keys` med rettighederne `600`.
Serveren tilføjes **ikke** automatisk til inventory; host-linjen skal stadig
oprettes manuelt.

## Lokal CLI / Shell

Knappen **Shell** øverst åbner en interaktiv terminal direkte på Ansible-serveren.
Den starter automatisk, uden at der vælges en host fra inventory. Startmappen er
`ANSIBLE_ROOT` (`/root/ansible`), så playbooks, inventory og vault-filer er lige
ved hånden.

Shellen kører med dashboard-processens rettigheder — i denne installation som
`root`. Det betyder, at enhver med dashboard-login reelt kan udføre kommandoer på
Ansible-serveren. Slå funktionen fra med `SHELL_ENABLED=false`, hvis den ikke
bruges, og begræns adgangen til dashboardet med HTTPS, VPN, SSH-tunnel eller
firewall.

Shell-input og terminalstørrelse sendes over WebSocket til en PTY på serveren.
Forbindelsen kræver stadig session-login, gyldig CSRF-token og en Origin-header,
der matcher dashboardet.

Flask's udviklingsserver (Werkzeug) kan i Chrome vise en kosmetisk
`Invalid frame header` i browserkonsollen, når shell-forbindelsen lukkes.
Selve shell-funktionaliteten påvirkes ikke. Brug en produktionsserver som
Gunicorn, hvis konsolfejlen skal undgås helt.

## Ping

Knappen **Ping** øverst åbner et værktøj til at ping'e én IP-adresse ad gangen.
Du kan gemme IPv4 `/24`-subnets i databasen, så du kun skal skrive den sidste
oktet:

- Gem navn `LAN` og subnet `192.168.110.x` (eller `192.168.110.0/24`).
- Vælg `LAN` i dropdownen og skriv `53`.
- Dashboardet pinger `192.168.110.53` og viser live svar, antal svar, sidste
  svartid og gennemsnit.
- Tryk **Stop**, når du vil afslutte ping'et.

Vælg **Ingen — fuld IP** for i stedet at skrive en komplet IPv4-adresse, fx
`127.0.0.1`. Med et valgt subnet kan du også skrive en fuld IP, hvis du vil
overstyre subnettet for den ene kørsel.

Kun hostnumre `1`-`254` accepteres i `/24`-tilstand; `0`, `255` og tal uden for
intervallet afvises. Gemte subnets kan slettes igen fra dropdownen.

Ping kører over WebSocket med session-login, CSRF-token og Origin-kontrol.
Kommandoen bygges som en argumentliste uden `shell=True`, og alle targets
valideres med Python's `ipaddress`-modul. Slå funktionen fra med
`PING_ENABLED=false`, hvis den ikke skal være tilgængelig.

## Vault / Group Vars

Knappen **Vault** øverst åbner en separat side til `/etc/ansible/group_vars`
(stien kan ændres med `GROUP_VARS_PATH`). Hver gruppe vises som et kort med
status for `vars.yml` og `vault.yml`.

- **Ny gruppe** opretter mappen, en tom `vars.yml` og en krypteret `vault.yml`.
- Slet-knappen på et gruppekort sletter hele gruppemappen efter bekræftelse.
  Gruppenavnet skal skrives, og sletningen blokeres, hvis mappen indeholder
  andre filer end `vars.yml` og `vault.yml`. Der sker aldrig automatisk sletning.
- `vars.yml` redigeres som almindelig tekst og gemmes atomisk med mode `644`.
- `vault.yml` låses op med en indtastet adgangskode eller den gemte nøglefil
  `VAULT_PASSWORD_FILE` (standard `/root/.vault_pass`).
- Adgangskoden eller nøglefilen, der blev brugt til unlock, genbruges automatisk
  til **Gem og krypter** i samme modal-session.
- Plaintext sendes via stdin til `ansible-vault encrypt` og efterlades aldrig i
  en midlertidig fil på disken. `vault.yml` skrives altid med mode `600`.
- Adgangskoder gemmes ikke i session, `localStorage` eller logs.
- `mtime_ns`-kontrol og atomisk skrivning forhindrer utilsigtet overskrivning,
  hvis filen er ændret af en anden.
- Gruppens `vault.yml` revalideres med samme adgangskode, før den genkrypteres.
- Symlinks, path traversal og ugyldige gruppenavne afvises.
- Gentagne forkerte vault-forsøg rate-limiteres.

## Ansible-inventory

Dashboardet kører kommandoen:

```text
ansible-playbook /root/ansible/sti/til/playbook.yml
```

Ansible bruger sin normale konfiguration og inventory. Hvis du vil bruge en
bestemt inventory, kan den sættes i `/etc/ansible/ansible.cfg` eller via
miljøvariablen `ANSIBLE_INVENTORY`, før dashboardet startes.

Playbooks skal selv angive `hosts`. Dashboardet ændrer ikke playbook-indhold.

## Skemalægning

Vælg en playbook, vælg interval i panelet **Skemalægning**, og tryk **Gem**.

- Timeintervaller kører på hele klokkeslæt.
- Dagligt og ugentligt kræver et tidspunkt i formatet `HH:MM`.
- Tidspunkter fortolkes i `SCHEDULER_TIMEZONE` (standard `Europe/Copenhagen`), uanset serverens egen tidszone.
- Næste kørsel vises med tidszonen i UI'et.
- **Deaktivér** stopper den automatiske kørsel, men bevarer intervallet.
- Skemalægninger gemmes i SQLite og indlæses igen ved opstart.
- Kun én APScheduler-instans startes pr. dashboard-proces.

## Historik og logs

Alle kørsler gemmes i `ansible_dashboard.db`. Der gemmes playbook, trigger,
status, start/slut, varighed, exit code og output.

Derudover skrives en logfil pr. kørsel:

```text
/root/ansible-dashboard/logs/run_<id>.log
```

Klik på en række i **Historik** for at se output fra den pågældende kørsel.

## Systemd-service

`install.sh` opretter automatisk `/etc/systemd/system/ansible-dashboard.service`
med den aktuelle installationssti. Servicen kører som `root`, fordi den lokale
shell og standardstierne kræver det.

Hvis filen skal oprettes manuelt, kan den se sådan ud:

```ini
[Unit]
Description=ZL-Ansible Dashboard
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
Group=root
WorkingDirectory=/root/ansible-dashboard
Environment=PYTHONUNBUFFERED=1
ExecStart=/root/ansible-dashboard/.venv/bin/python /root/ansible-dashboard/app.py
Restart=on-failure
RestartSec=5
UMask=0077

[Install]
WantedBy=multi-user.target
```

Aktivér servicen:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now ansible-dashboard
sudo systemctl status ansible-dashboard
```

Se logs:

```bash
sudo journalctl -u ansible-dashboard -f
```

Genstart eller stop:

```bash
sudo systemctl restart ansible-dashboard
sudo systemctl stop ansible-dashboard
```

## Sikkerhed

- Dashboardet binder til `0.0.0.0:5000` og kræver session-login.
- Appen nægter at starte på `0.0.0.0` uden `DASHBOARD_PASSWORD` og `DASHBOARD_SECRET_KEY`.
- `.env` indeholder login-oplysningerne og bør have rettigheder `600`.
- Playbook-stier valideres, så de altid ligger under `/root/ansible`.
- Der bruges `subprocess.Popen` med argumentliste og aldrig `shell=True`.
- Playbook-kørsler bruger faste argumentlister; den lokale Shell er bevidst undtagelsen.
- Samme playbook kan ikke køre flere gange samtidigt.
- Hosts-editoren kræver gyldig `ansible-inventory`-parsing og bruger atomisk lagring.
- SSH-adgangskoder gemmes ikke, logges ikke og sendes kun til den valgte server.
- Ukendte SSH-host-keys skal godkendes via fingerprint; ændrede host-keys afvises.
- Shell er lokal på Ansible-serveren og kan slås helt fra med `SHELL_ENABLED=false`.
- Shell kører med dashboardets rettigheder (pt. `root`) og bør kun være tilgængelig via HTTPS, VPN eller SSH-tunnel.
- SSH-nøgle-knappen bruger host-key-verifikation via `known_hosts`.
- Ping bruger `ipaddress`-validering, argumentlister og højst `PING_MAX_SESSIONS` samtidige sessioner pr. klient.
- Vault-adgangskoder holdes kun i hukommelsen og genbruges kun i den åbne modal.
- `vault.yml` skrives altid krypteret med mode `600`, og plaintext gemmes ikke på disk.
- Session-login krypterer ikke trafikken. Brug HTTPS, VPN eller SSH-tunnel ved
  adgang over internettet.
- Begræns desuden gerne port `5000` i firewallen til de netværk, der skal have
  adgang.

## Fejlfinding

**Ingen playbooks i træet**

Kontrollér at `/root/ansible` findes, og at filerne er `.yml` eller `.yaml`.
Alle `.yml`/`.yaml`-filer vises. Filer uden `hosts` eller `import_playbook` markeres
ikke som playbooks, men kan stadig åbnes og redigeres. Filer med YAML-fejl vises
også, så de kan rettes og fejlsøges.

**`ansible-playbook: command not found`**

```bash
sudo apt install ansible
which ansible-playbook
```

**Playbook fejler med unreachable host**

Kontrollér `/etc/ansible/hosts`, SSH-adgang og `ansible_user`. Dashboardet viser
Ansible-output og exit code i terminalen.

**Port 5000 er optaget**

Start med en anden port:

```bash
DASHBOARD_PORT=8080 .venv/bin/python app.py
```

**Database eller logs skal nulstilles**

Stop dashboardet, og slet:

```bash
rm -f ansible_dashboard.db ansible_dashboard.db-wal ansible_dashboard.db-shm
rm -f logs/*.log
```

Databasen og `logs/` oprettes automatisk igen ved næste start.
