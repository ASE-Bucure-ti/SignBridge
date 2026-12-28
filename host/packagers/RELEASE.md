# SignBridge — actualizarea hostului nativ

Comenzile de mai jos pornesc din `host/`. Extensia rămâne neschimbată. 1.0.0 nu
conține updater: prima trecere necesită instalarea pachetului de către utilizator
sau distribuție IT. Păstrați același AppId Inno și același identificator macOS.
Pentru Linux folosiți managerul de pachete. Procedura de operare a depozitului
Linux este în `deploy/packages/`, în proiectul intern de distribuție.

## 1. Identitatea pentru actualizări (o singură dată)

GitHub găzduiește fișierele, dar accesul la repository nu autorizează instalarea.
Pentru ASE folosiți două identități FIDO2 Ed25519-SK **independente**, fiecare generată pe
propriul YubiKey. O singură semnătură validă de la oricare dintre cele două
este suficientă. Nu este o schemă cu aprobare dublă; păstrați rezerva separat,
offline, sub controlul instituției. Nici GitHub Actions, nici GitLab CI, nici serverul de producție nu
primesc permisiuni de semnare. Folosiți o copie verificată a utilitarului pe
stația de aprobare, nu cod neverificat dintr-un pull request.

### YubiKey FIDO2 prin OpenSSH

Pe Windows, folosiți OpenSSH cu suport `ed25519-sk` și `ssh-keygen -Y sign`.
YubiKit identifică dispozitivul prin CCID; nu se accesează sloturile PIV.
Clienții nu au nevoie de OpenSSH sau YubiKit. Creați o singură dată un mediu
separat pentru operator, diferit de cel folosit la împachetarea hostului:

```powershell
.\venv\Scripts\python.exe -m venv .\tmp\release-tools\venv
$approval = '.\tmp\release-tools\venv\Scripts\python.exe'
& $approval -m pip install --only-binary=:all: yubikey-manager==5.9.2 requests
& $approval -m unittest discover -s tests -p test_release.py -v
& $approval -m unittest discover -s tests -p test_fido_release.py -v
```

Într-o consolă locală privată, conectați numai dispozitivul principal:

```powershell
& $approval .\packagers\release_manifest.py --fido pair
```

1. Verificați terminația seriei înainte de `GENERATE`. Confirmați în OpenSSH
   cu PIN-ul FIDO2 și atingere. Parola fișierului local (`passphrase`) este
   separată de PIN. Nu introduceți secrete în argumentele comenzilor.
2. Atingeți din nou pentru semnarea provocării aleatorii de înrolare. Așteptați
   `Verified primary key` înainte să schimbați dispozitivul.
3. Scoateți primul YubiKey, conectați numai rezerva, tastați `BACKUP` și repetați.
   Nu schimbați tokenul în timpul unei operații. Marcajul local al dispozitivului
   previne confuziile accidentale, nu constituie atestare hardware.
4. Verificați independent `host/release.pub` și `host/release-backup.pub`
   înainte de commit. Sunt singurele fișiere de identitate destinate distribuirii.

Identitățile sunt **nerezidente**. Salvați separat, pe un suport criptat, fișierele
`~/.ssh/signbridge-release-primary-sk` și `~/.ssh/signbridge-release-backup-sk`,
fiecare împreună cu propriul `.pub` local, inclusiv comentariul. Sunt necesare
atât fișierele locale, cât și tokenul corespunzător pentru a semna. Nu le puneți în
Git, CI, `authorized_keys` sau distribuții. Nu utilizați identitățile SSH de login.

Dacă o operație s-a întrerupt după crearea fișierelor locale, folosiți
`--fido init` sau `--fido init --backup` pe același dispozitiv pentru a relua doar
verificarea. Pentru o rezervă încă negenerată, după înrolarea primului token,
folosiți `--fido provision --backup`. Nu suprascrieți fișierele existente.

Cheile FIDO2 au aplicația `ssh:signbridge-release`. Semnăturile SSHSIG v1 folosesc
SHA-512 și domenii diferite pentru înrolare și actualizare. Verificatorul din host
impune o cheie locală autorizată, prezența și verificarea utilizatorului. Nu există
fallback la semnături Ed25519 simple pentru o pereche de chei FIDO2.

Pentru Linux, subcheia OpenPGP `[S]` se
poate păstra în aplicația OpenPGP, slotul `SIG`, separat de PIV; cheia primară
de certificare `[C]` rămâne offline. Urmați procedura din `deploy/packages/README.md`.
Folosiți o stație Linux cu acces la card prin GnuPG/PC-SC. Un token vizibil în
Windows nu este automat disponibil în WSL. Pe server instalați numai cheia publică.

Modurile `--key` și `--piv` nu se folosesc pentru identitățile FIDO2 ASE.
Un build fără chei (`SIGNBRIDGE_SIGNING=0`)
nu poate instala actualizări; perechile incomplete sau duplicate opresc build-ul.

### Rotație

Nu regenerați cheile la fiecare release. Dacă un dispozitiv se defectează,
înlocuiți doar cheia respectivă în următorul build și semnați cu dispozitivul
funcțional. Clienții vechi continuă să accepte ambele chei originale până la
upgrade. Dacă suspectați compromiterea unei chei, distribuiți corecția prin IT,
independent de feed; dacă pierdeți ambele dispozitive e necesară reinstalarea.

## 2. Validare și build

Rulați `python -m unittest discover -s tests -v` și scenariile din
`../tests/README.md`. Pe Windows rulați și `python tests/windows_handoff.py`.
Verificați și pe un cititor SafeNet real, cu IDEMIA activă: click după 27 s,
click în timpul scanării, două ferestre suprapuse și anulare. Verificați în log
PID-urile distincte, probele încheiate înainte de sesiune, închiderea sesiunii
înainte de ieșire și câte un singur rezultat pentru fiecare obiect.

Pentru Windows, configurația publică `windows/ase-signing.json` selectează
contul și profilul Azure. Verificați aceste valori după recrearea contului.
Este necesar dreptul de semnare pe profil, SignTool și clientul Azure Dlib.
Comenzile următoare **semnează** executabilul și apoi instalatorul, nu publică:

```powershell
$env:SIGNBRIDGE_SIGNING = '1'
$env:SIGNBRIDGE_CODESIGN_METADATA = (Resolve-Path .\packagers\windows\ase-signing.json).Path
.\build_windows.bat
if ($LASTEXITCODE) { throw 'Build sau semnare host eșuată' }
.\packagers\windows\build-installer.bat
if ($LASTEXITCODE) { throw 'Build sau semnare setup eșuată' }
.\venv\Scripts\python.exe -c "from pathlib import Path; from signbridge.updates import verify_publisher; verify_publisher(Path('installers/windows/SignBridge-Setup-1.1.0.exe').resolve(), 'Windows')"
```

Pentru pilotul prin politici Windows, rulați instalatorul verificat sub SYSTEM
cu `/ALLUSERS /VERYSILENT /SUPPRESSMSGBOXES /NORESTART`. În acest mod Inno
înregistrează hostul în HKLM și scrie manifestele în directorul aplicației.
Verificați conexiunea din browser cu un cont standard, nu cu cel de instalare.
Testați atât un cont nou, cât și unul care a folosit versiunea personală:
înregistrările HKCU vechi pot avea prioritate. Migrați-le prin politica IT,
fără a șterge profiluri sau configurații neasociate. `/CURRENTUSER` păstrează
înregistrarea în HKCU și manifestele în `%LOCALAPPDATA%\SignBridge`.

### macOS 14 sau mai nou, Apple Silicon

Rulați `./build_macos.sh` pe un Mac ARM64 cu Xcode și Python 3.12. Scriptul
folosește un Python portabil în `build/` pentru a nu redistribui biblioteci
Homebrew care cer versiunea de macOS de pe stația de build. Rulați
`./packagers/macos/build-installer.sh` pentru verificarea locală fără certificate.
Nu distribuiți pachetul de test din CI.

Pentru producție, configurați `DEVELOPER_ID_APP`, `DEVELOPER_ID_INST`,
`APPLE_TEAM_ID` și `NOTARY_PROFILE` (profil `notarytool` în Keychain), apoi
rulați `./packagers/macos/build-installer.sh --sign`. Scriptul verifică și
conținutul pachetului extras, permisiunile din BOM și protocolul pe stdio.

Testați **același pachet semnat și notarizat** pe un cont Standard curat:

1. Deschideți `.pkg` în Finder și autorizați instalarea pentru toți utilizatorii
   cu un administrator. Nu trebuie pornită aplicația manual. Installer depune
   direct `SignBridge.app` în `/Applications` și manifestele în `/Library`;
   nu rulează scripturi și nu modifică profilurile. Înregistrările personale
   din versiuni vechi pot avea prioritate; remedierea lor revine suportului IT.
2. Reporniți browserul cu extensia oficială și semnați două documente de test
   consecutiv, fără `sudo`. Browserul pornește `SignBridgeHost`, nu aplicația
   de administrare. Verificați și anularea unei cereri.
3. În Aplicații → SignBridge verificați mai întâi că puteți renunța, apoi
   alegeți **Dezinstalează** și confirmați ca administrator. Verificați că
   aplicația, cele trei înregistrări și chitanța `com.ase.signbridge` au
   dispărut. Mutarea în Coș nu șterge înregistrările. Extensia și datele
   utilizatorului rămân intacte. Reinstalați același pachet și retestați.

## 3. Aprobare și publicare

Folosiți o versiune nouă, stabilă `X.Y.Z` pentru fiecare build publicat. Aliniați
`signbridge/config.py`, `windows/signbridge-setup.iss` și `windows/build-installer.bat`.
Nu înlocuiți în loc fișierele unui release publicat. După ce testați instalatoarele
finale și comparați hash-urile cu cele calculate pe stațiile de build, generați
manifestul pe stația de aprobare. Pentru FIDO2:

```powershell
$approval = '.\tmp\release-tools\venv\Scripts\python.exe'
& $approval .\packagers\release_manifest.py --fido sign 1.1.0 --windows .\installers\windows\SignBridge-Setup-1.1.0.exe --macos .\installers\macos\SignBridge-1.1.0.pkg
```

Utilitarul compară cheia cu perechea aprobată și afișează exact versiunea, hash-urile
și dimensiunile ce urmează să fie semnate. După `APPROVE`, confirmați în OpenSSH
cu PIN-ul FIDO2 și atingere. Pentru rezerva păstrată separat, adăugați `--backup`
după `sign`. O semnătură invalidă nu se salvează.

Sincronizați modificările aprobate ale hostului și ambele chei publice în ambele
depozite: `github` (public) și `origin` (GitLab ASE privat). Verificați separat
diff-ul față de fiecare ramură `main`. Nu publicați istoricul privat al GitLab
pe GitHub. Comparați arborele `host/` pentru cele două commituri de release.
În GitLab, integrarea pe `main` declanșează și deploy-ul web, deci pregătiți
o ramură separată pentru revizuire și coordonați integrarea cu administratorul.

Se poate omite o platformă; clienții ei nu primesc nimic prin acel manifest.
Încărcați `signbridge-update.json` și exact acele instalatoare la un **draft**
GitHub Release `v1.1.0` în `ASE-Bucure-ti/SignBridge`. Verificați octeții
publicabili înainte de promovare la `Latest`. Manifestul expiră implicit în
180 de zile. Planificați resemnarea înainte de termen dacă nu apare o versiune
nouă. La un incident, retrageți feed-ul și livrați corecția cu număr mai mare;
nu există downgrade automat. Păstrați un installer cunoscut bun pentru IT.

## 4. Pilot și comportament

Într-o mașină virtuală instalați o versiune anterioară care include updater-ul
și aceeași pereche de chei publice. Testați separat instalarea per utilizator și cea
administrativă. La o cerere de semnare, hostul verifică în fundal manifestul de
la `https://github.com/ASE-Bucure-ti/SignBridge/releases/latest/download/signbridge-update.json`.
După o verificare reușită fără actualizare sau după predarea către installer,
următoarea verificare se amână 24 h. Nu se trimite conținutul cererii, PIN-ul
sau certificatul; GitHub vede conexiunea HTTPS. Un download întrerupt poate fi
reluat la următoarea sesiune. Eșecul verificării nu blochează semnarea.

Închiderea ferestrei predă doar pachetul verificat. Windows folosește Inno Setup
cu aceeași arie de instalare și poate cere UAC; pe macOS se deschide Installer,
cu aprobare locală. Confirmați **instalarea**, nu doar pornirea ei, prin
`SignBridge --version` și o nouă semnare în browser. În medii administrate setați
`SIGNBRIDGE_NO_UPDATE=1` în mediul browserului și distribuiți hostul prin IT.
Nu dezactivați profilul Azure înainte de încheierea pilotului și verificarea
timestamp-urilor tuturor executabilelor finale.
