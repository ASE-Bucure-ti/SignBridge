# SignBridge — actualizarea hostului nativ

Comenzile de mai jos pornesc din `host/`. Extensia rămâne neschimbată. 1.0.0 nu
conține updater: prima trecere necesită instalarea pachetului de către utilizator
sau distribuție IT. Păstrați același AppId Inno și același identificator macOS.
Pentru Linux folosiți managerul de pachete. Procedura de operare a depozitului
Linux este în `deploy/packages/`, în proiectul intern de distribuție.

## 1. Identitatea pentru actualizări (o singură dată)

GitHub găzduiește fișierele, dar accesul la repository nu autorizează instalarea.
Păstrați o singură identitate Ed25519 a produsului. Alegeți **una** din variantele
de mai jos. Nici GitHub Actions, nici GitLab CI, nici serverul de producție nu
primesc permisiuni de semnare. Folosiți o copie verificată a utilitarului pe
stația de aprobare, nu cod neverificat dintr-un pull request.

### YubiKey PIV (slotul de semnare 9c)

Pe Windows, creați un mediu separat de cel folosit la împachetarea hostului:

```powershell
.\venv\Scripts\python.exe -m venv .\tmp\release-tools\venv
$approval = '.\tmp\release-tools\venv\Scripts\python.exe'
& $approval -m pip install --only-binary=:all: yubikey-manager==5.9.2 requests
& $approval -m unittest discover -s tests -p test_release.py -v
```

Provizionarea este o operație separată, interactivă, în custodia ASE. Verificați
dispozitivul, suportul Ed25519 PIV și faptul că **atât cheia cât și certificatul**
din 9c lipsesc. Nu resetați aplicația și nu înlocuiți o cheie existentă. Folosiți
PIN, PUK și cheie de administrare PIV diferite de valorile implicite. Impuneți
politicile PIN `ALWAYS` și touch `ALWAYS` la crearea sau importul cheii.

- Pentru recuperare pe un alt token, generați cheia pe o stație offline,
  păstrați backup-ul criptat sub controlul instituției, testați restaurarea
  și importați cheia în 9c în cadrul aceleiași proceduri offline.
- O cheie generată direct în 9c nu se poate exporta. În lipsa unui mecanism
  de recuperare, pierderea dispozitivului impune redistribuirea hostului.

După provizionare, pe un checkout fără `release.pub`, cu un singur YubiKey conectat:

```powershell
& $approval .\packagers\release_manifest.py --piv init
```

`--piv init` doar citește cheia publică din 9c; nu generează și nu scrie nimic
pe card. Verificați cheia afișată față de evidența de la provizionare înainte
de `BIND`. În repository intră numai `host/release.pub`. Dacă există deja,
comparați-l separat, nu îl ștergeți pentru a forța inițializarea.

Cheia SSH/FIDO nu este implicată. Pentru Linux, subcheia OpenPGP `[S]` se
poate păstra în aplicația OpenPGP, slotul `SIG`, separat de PIV; cheia primară
de certificare `[C]` rămâne offline. Urmați procedura din `deploy/packages/README.md`.
Folosiți o stație Linux cu acces la card prin GnuPG/PC-SC. Un token vizibil în
Windows nu este automat disponibil în WSL. Pe server instalați numai cheia publică.

### Alternativă: fișier PEM criptat offline

Pe o stație de încredere cu Python 3.12 și dependențele din `requirements.txt`:

```powershell
.\venv\Scripts\python.exe .\packagers\release_manifest.py --key "$HOME\SignBridge-release.pem" init
```

Generați o singură cheie Ed25519 dedicată. Parola se introduce interactiv. Puneți
cheia privată criptată și copia de rezervă în custodia ASE, separat de parolă și
de accesul GitHub. Mutați cheia offline. Nu încărcați PEM-ul în repo, Actions,
Azure sau `packages.ase.ro`. Verificați separat valoarea și includeți **numai**
`host/release.pub` în sursele folosite pe toate platformele. Un build de test fără
cheie (`SIGNBRIDGE_SIGNING=0`) nu poate instala actualizări.

### Rotație

Nu regenerați cheia la fiecare release. Pentru rotație planificată, livrați mai
întâi versiunea care conține cheia nouă, cu un manifest semnat de cheia veche;
planificați și migrarea clienților care sar peste ea. Dacă cheia veche se pierde
sau este compromisă, redistribuiți un installer aprobat prin IT, independent de feed.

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

Pe macOS, folosiți `./build_macos.sh`, apoi
`./packagers/macos/build-installer.sh --sign` cu identitățile Developer ID
Application/Installer și profilul `notarytool` configurate. Verificați arhitectura
executabilului și a bibliotecilor cu `lipo -archs`; nu distribuiți un pachet
specific unei arhitecturi ca pachet universal. Testați Gatekeeper și instalarea
pe un Mac curat. CI-ul de build este pentru teste, fără privilegii de publicare.

## 3. Aprobare și publicare

Folosiți o versiune nouă, stabilă `X.Y.Z` pentru fiecare build publicat. Aliniați
`signbridge/config.py`, `windows/signbridge-setup.iss` și `windows/build-installer.bat`.
Nu înlocuiți în loc fișierele unui release publicat. După ce testați instalatoarele
finale și comparați hash-urile cu cele calculate pe stațiile de build, generați
manifestul pe stația de aprobare. Pentru PIV:

```powershell
$approval = '.\tmp\release-tools\venv\Scripts\python.exe'
& $approval .\packagers\release_manifest.py --piv sign 1.1.0 --windows .\installers\windows\SignBridge-Setup-1.1.0.exe --macos .\installers\macos\SignBridge-1.1.0.pkg
```

Utilitarul compară cheia cu `release.pub` și afișează exact versiunea, hash-urile
și dimensiunile ce urmează să fie semnate. După `APPROVE`, introduceți PIN-ul PIV
în terminal și atingeți dispozitivul. O semnătură invalidă nu se salvează.
Pentru alternativa PEM înlocuiți `--piv` cu `--key "$HOME\SignBridge-release.pem"`.

Sincronizați modificările aprobate ale hostului și cheia publică în ambele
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
și aceeași cheie publică. Testați separat instalarea per utilizator și cea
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
