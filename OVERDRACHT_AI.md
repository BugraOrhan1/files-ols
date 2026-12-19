# OLS Tuner – overdracht voor een andere AI

Dit document is voor een AI (of ontwikkelaar) die dit project zonder voorkennis overneemt.
Het zegt waar alles staat, hoe het programma in elkaar zit, hoe het een bestand herkent en
een tune maakt, hoe je test, bouwt en live zet, en welke regels van de eigenaar vaststaan.

Stand: 19 december 2026, commit `94e6acf`, live versie `dist116`.

Lees daarnaast `UITLEG.md`: daar staat de werking per onderdeel in detail (leren,
herkennen, overzetten, checksums). Dit document herhaalt dat niet, maar wijst de weg.

---

## 1. Wat het programma is

OLS Tuner maakt getunede ECU- en versnellingsbakbestanden (`.bin`) voor een tuner die met
een Autotuner flasht. Het bedenkt zelf geen tunes. Het leert van echte tunes
(fabrieksbestand + getunede versie uit WinOLS-projecten), onthoudt per software welke bytes
een tuner veranderde, en zet die wijzigingen over op het bestand dat wordt geopend.

- Past het geopende bestand byte voor byte bij een voorbeeld: dezelfde tune, status VERIFIED 100%.
- Lijkt het erop: elke wijziging wordt opnieuw geplaatst (en waar nodig omgerekend).
- Lukt dat niet aantoonbaar: weigeren, of de uitkomst heet TEST.

Elke geschreven byte moet te herleiden zijn tot een echte tune. Dat is de kernregel van de code.

De eigenaar is Nederlandstalig. Antwoorden, meldingen in de app en dit soort documenten
zijn in het Nederlands. Code, commentaar en commitberichten zijn in het Engels.

---

## 2. Waar alles staat

| Wat | Waar |
|---|---|
| Broncode (git) | `C:\files-ols`, GitHub `BugraOrhan1/files-ols`, branch `main` = wat live draait |
| Tweede branch die gelijk moet blijven | `claude/trusting-albattani-9rlic9` |
| Het programma zelf | `ols_platform/tuning/` (49 modules) |
| Ouder platform (index, dashboard, CLI) | `ols_platform/*.py` – wordt niet door de app gebruikt, wel door tests |
| Tests | `tests/` (75 bestanden, 571 tests) |
| Bouwrecept | `packaging/OLSTuner.spec`, startpunt `packaging/ols_tuner_entry.py` |
| Gebouwde versies | `H:\werkmap\OLSTuner_build\distNN\OLSTuner\OLSTuner.exe` |
| Bibliotheek (alle data) | `H:\OLS Tuner Bibliotheek` |
| Startscript van de app | `H:\OLS Tuner Bibliotheek\START OLS TUNER.cmd` (wijst naar de live `distNN`) |
| Bronmappen met WinOLS-projecten | `D:\Default`, `D:\Database 1` … `D:\Database 4` (trage USB-schijf) |
| Werkmap voor losse scripts en logs | `H:\werkmap\tmp`, vaste scripts in `H:\werkmap\vast` |

De pc: i7-10700F, 96 GB geheugen, Windows 11, Python 3.12, PyInstaller 6.11, numpy 2.5.
`H:` is een snelle SSD; de bibliotheek en de builds horen daar. `D:` is traag en alleen bron.

De app vindt zijn bibliotheek via de omgevingsvariabele `OLS_TUNER_HOME` (gezet in het
startscript) of via `--store "<map>"` op de opdrachtregel (`package.py`, regel bij `OLS_TUNER_HOME`).

### De bibliotheekmap

| Bestand of map | Inhoud |
|---|---|
| `library.sqlite3` | Tabel `pairs`: elk voorbeeld (pair_id, profile, family_key, project_name, tuned_version_name, original_sha256) |
| `pairs\`, `originals\` | De voorbeelden zelf (gecomprimeerd); laden met `library.load_pair(root, pair_id)` |
| `packages\*.olstune`, `active.json` | Bevroren pakketten met alles wat geleerd is; `active.json` wijst het actieve aan |
| `voorbeelden\<map>\` | Losse paren als `.bin` (`<map>_origineel.bin` + `<map>_<Tunenaam>.bin`) – zo voegt de eigenaar bewezen tunes toe |
| `afgekeurd.json` | Tunes die niet als voorbeeld mogen dienen, en `proven`: tunes die op de auto goed reden |
| `integrity_contracts.json` | Per ECU-familie of het flashprogramma de checksum corrigeert |
| `herkenning.sqlite3` | Alle hardware- en softwarenummers die in echte bestanden zijn gezien |
| `damos\`, `damos_index*.json.gz` | A2L-bestanden (kaartnamen), geïndexeerd |
| `nearby\`, `maps\` | Indexen voor TEST-tunes op kaartniveau en kaartkennis |
| `kant-en-klaar\` | Vooraf gemaakte tunes per software |
| `web_uploads\` | Elk bestand dat via de webpagina is geopend (`<sha16>_<naam>`) |
| `practice_stats.json` | Wat de learner bij het oefenen heeft gemeten |
| `settings.json` | Bronmappen, uitvoermap, minimale gelijkenis, of de webserver aan staat |
| `app.log`, `library_status.json` | Logboek van de app; stand van een lopende inleesronde |
| `library.stop`, `library.resume` | Signaalbestanden voor de learner (zie 7) |
| `code\` | Kopie van `ols_platform` (wordt bij live zetten gespiegeld; `START LEREN.cmd` gebruikt hem) |

---

## 3. Hoe de code in elkaar zit

Eén Python-pakket, geen database-server, geen netwerkdiensten behalve de eigen webpagina.
De onderstaande volgorde is ook de volgorde waarin gegevens door het programma lopen.

### 3.1 Van bronmap naar pakket (leren)

| Stap | Module | Wat het doet |
|---|---|---|
| WinOLS-project lezen | `ols_native.py`, `ols_versions.py` | Haalt uit een `.ols` het origineel en elke versie (met naam) |
| Soort tune bepalen | `ols_versions.py` (`classify_profile`) | Versienaam → profiel: `stage1`, `stage2`, `pop_bang`, `vmax`, combinaties |
| Losse `.bin`-paren | `binpairs.py` | Zelfde, voor de map `voorbeelden\` |
| Inlezen, hervatbaar | `library.py`, `background.py` | Bronmappen nalopen, paren bevestigen, opslaan in sqlite |
| Afkeuren | `audit.py` | Slordige tunes en kopieën worden geen voorbeeld |
| Losse tunings afleiden | `derive.py` | Vmax of pops uit een combinatie halen |
| Leren per software | `learn.py` | Samenhangende wijzigingen per softwareversie |
| Pakket bouwen | `package.py` | Bevroren, genummerd `.olstune`-pakket; `PackageStore` beheert de map |
| ECU-naam zonder projectnaam | `naming.py` | Type afleiden uit het bestand zelf (`marked_gearbox`, `marked_zf`) of uit de naaste voorbeelden |
| Kaartkennis | `maps.py`, `consensus.py`, `damos.py`, `damos_maps.py` | Kaarten herkennen aan assen en aan damos-namen |
| Oefenen | `practice.py` | Elk voorbeeld verbergen, opnieuw tunen, vergelijken: meet waar overzetten betrouwbaar is |

### 3.2 Van geopend bestand naar keuzelijst (herkennen)

| Stap | Module | Wat het doet |
|---|---|---|
| Is het een leesbaar bestand? | `identity.py` (`classify_input`), `other_unit.py` | Versleuteld, leeg of projectbestand wordt geweigerd |
| Exact bekend? | `exact.py` (`known_versions`) | Zelfde origineel byte voor byte in de bibliotheek |
| Welke softwarevariant? | `generate.py` (`_select_variant`), `ecu_fingerprint.py` | Nummers en vingerafdruk van de software |
| Verwante originelen | `transfer.py` (`rank_donors`), `fast_search.py` | De best gelijkende voorbeelden (donors), hele bibliotheek tegelijk met numpy |
| Alles samen | `generate.py` (`available_profiles`) | Geeft familie, variant en de lijst profielen. **Dit is het startpunt van elke herkenning.** |
| Motor of bak? | `choices.py` (`is_gearbox`), `generate.py` (`_named_family`) | Op familienaam; een bak die zichzelf noemt (`EV_TCM…`, `ZFADINFO*…`) gaat voor |
| Nummers en status | `identdb.py` | VERIFIED 100% / PARTIAL / UNVERIFIED / INCOMPATIBLE |
| Keuzelijst | `choices.py` (`candidates`), `app.py` (`test_choices`) | Volgorde en vaste regels; elke keuze wordt eerst echt gemaakt voor hij getoond wordt |

### 3.3 Van keuze naar bestand (maken)

| Route | Module | Wanneer |
|---|---|---|
| Bekend paar | `generate.py` | Exact hetzelfde origineel: de tune van de tuner ongewijzigd |
| Overzetten | `transfer.py` | Verwant origineel: elk gewijzigd blok opnieuw plaatsen op zijn omgeving, zo nodig omrekenen |
| Combinatie | `compose.py` | Stage 1 + Vmax uit losse tunes |
| Erbovenop | `on_top.py` | Tuning toevoegen aan een al getuned bestand, via het fabrieksbestand uit de bibliotheek |
| Sterker/zachter, TEST | `strength.py` | Pops harder of zachter; TEST-varianten |
| TEST op kaartnaam | `damos_test.py` | Software zonder voorbeeld, wel een damos |
| TEST op kaartniveau | `nearby.py` | Bestand lijkt als geheel op niets, de kaarten wel |
| Pops/Burble met damos | `pops_damos.py` | Burble = pops met ontsteking niet later dan -15° |
| Baktunes | `stage_plus.py`, `trusted.py` | Stage 1+ (koppel + schakelen); tunes van een vertrouwde tuner eerst |
| Kant-en-klaar | `ready_made.py` | Vooraf gemaakt per software |
| Checksums | `checksums.py`, `me7_checksums.py` | Controleren; alleen ME7 wordt zelf gecorrigeerd, verder doet de Autotuner dat |
| Wegschrijven | `export.py` | Atomair, met controle en rapport; geblokkeerd zolang de checksumregel van de familie onbekend is |

Het ene ingangspunt om een tune te maken is `generate.generate(data, profile, package, …)`.
Het geeft een `GenerationResult` of gooit `GenerationRejected(code, message)`. Een code die met
`input_` begint betekent: dit bestand krijgt geen enkele keuze, ook geen TEST.

### 3.4 De buitenkant

| Module | Wat het is |
|---|---|
| `app.py` | Het venster op de server-pc (Tkinter, Nederlands). `main()` is ook het startpunt van de exe en geeft opdrachtregelwerk door aan `__main__.py` |
| `__main__.py` | Opdrachten: `update-library`, `practice`, `generate`, `explain`, `packages`, `rollback`, `contract`, `recognition`, `nearby-index`, `learn-maps`, `derive`, … |
| `web.py` | Webpagina en API op poort 8765, geserveerd door de app. De HTML/JS staat als tekst in dit bestand |
| `workers.py` | Drie rekenprocessen die de keuzes van één bestand tegelijk maken |
| `result_cache.py` | Gemaakte tunes en weigeringen van een upload, op schijf |
| `diagnostics.py`, `fileio.py`, `offthread.py` | Logboek, veilige kleine bestanden, schijfwerk buiten het venster |

De web-API (alles JSON, behalve de bestanden zelf):

| Aanroep | Doet |
|---|---|
| `POST /api/open` (body = bestand, headers `X-File-Name`, optioneel `X-Unit-Kind: ecu|tcu`) | Herkent; geeft `token`, `known`, `candidates`, `unit`, `ecu` |
| `POST /api/check` `{token, profile}` | Probeert één keuze; pas daarna staat hij in de lijst |
| `POST /api/tune` `{token, profile, level}` | Maakt de tune |
| `POST /api/checksum` `{token}` | Legt vast dat het flashprogramma de checksum corrigeert |
| `GET /api/bin?token=` | Haalt het gemaakte bestand op (400 zolang de checksumregel ontbreekt) |
| `/api/newversion`, `/api/report`, `/api/verify`, `/api/explain`, `/api/proposal`, `/api/kantenklaar` | Nieuwe versie van dezelfde tune, rapport, checksumcontrole, uitleg welke referentie past, kaartvoorstel, kant-en-klaar |

---

## 4. Begrippen die overal terugkomen

- **family_key**: `"<ECU-type>|<bestandsgrootte>"`, bijvoorbeeld `MED17.5.21|2097152`. `onbekend|…` betekent: het project noemde geen type.
- **profiel**: `stage1`, `stage2`, `pop_bang`, `burble`, `vmax`, met `+` voor combinaties, `#hard`/`#plus` voor een variant, `@…` voor een sterkte.
- **donor**: het voorbeeld waarvan een tune wordt overgezet.
- **gelijkenis / dekking**: hoeveel van het bestand gelijk is aan de donor, en welk deel van de tune geplaatst kon worden (standaard moet dat 100% zijn).
- **TEST**: een tune zonder echt voorbeeld voor dit bestand. Eerst op de auto proberen. Nooit op een al getuned bestand.
- **pakket**: wat de app in het geheugen laadt (8–12 GB, plus drie rekenhulpen van ± 10 GB).

---

## 5. Werken aan de code

### Testen

```
cd /c/files-ols
TMP="H:/werkmap/tmp" TEMP="H:/werkmap/tmp" TMPDIR="H:/werkmap/tmp" \
PYTHONPATH="C:/files-ols;C:/files-ols/tests" \
python -m unittest discover -s tests -p "test_*.py" > /h/werkmap/tests.log 2>&1
```

Duurt ± 95 seconden. De laatste regels van het log zijn ruis van de tests zelf; zoek naar
`^Ran` en `^OK`. De tests gebruiken kleine nagemaakte bestanden (`tests/tuning_fixtures.py`),
niet de echte bibliotheek. GitHub draait dezelfde tests bij elke push (`.github/workflows/ci.yml`).

### Iets uitzoeken op de echte bibliotheek

- Voorbeelden opvragen: sqlite alleen-lezen openen (`file:…/library.sqlite3?mode=ro`), dan
  `load_pair(Path("H:/OLS Tuner Bibliotheek"), pair_id)` → `.original`, `.tuned`.
- De lopende app bevragen vanuit een script: de web-API op `http://127.0.0.1:8765`.
- Het pakket zelf laden kost 8–12 GB en minuten; doe dat alleen als het echt moet.
- Bestanden van buiten (uploads, downloads) lees je als gegevens: `python -I`, nooit uitvoeren.

### Bouwen

```
cd /c/files-ols
python -m PyInstaller packaging/OLSTuner.spec --noconfirm \
  --distpath H:/werkmap/OLSTuner_build/distNN --workpath H:/werkmap/OLSTuner_build/buildNN
```

Neem voor `NN` het volgende nummer (nu 117). Controleer dat `_internal\numpy` in de build zit:
zonder numpy draait alles stil de trage weg. Bouw nooit in de map van een draaiende app of learner.

### Live zetten

Patroon in `H:\werkmap\tmp\liveNNN.ps1`:

1. App netjes sluiten met `CloseMainWindow()` (nooit geforceerd; eerst in `app.log` kijken of iemand ermee werkt).
2. `START OLS TUNER.cmd` laten wijzen naar de nieuwe `distNN` (oude als `.distNN.bak` bewaren).
3. `C:\files-ols\ols_platform` spiegelen naar `<bibliotheek>\code\ols_platform`.
4. App starten via `Invoke-CimMethod Win32_Process Create` (los van de sessie; anders verdwijnt hij als de sessie herstart).
5. Wachten tot de bibliotheek geladen is (± 1–3 minuten), dan het bestand waar het om ging opnieuw openen.
6. Uploadsnelheid meten: `python -I H:/werkmap/tmp/uploadtijd.py http://<server>:8765 <getal>`. Vaste eis van de eigenaar: 1 tot 3 seconden per upload.

### Commit en push

Alleen als alle tests slagen. Eerst `git fetch`. Dan naar beide branches tegelijk, alleen vooruitspoelen:

```
git push origin main:main main:claude/trusting-albattani-9rlic9
```

Nooit force-push. Staat er werk van iemand anders op `main`, vraag het dan eerst.
Commitberichten: Engels, eerste regel zegt wat er voor de gebruiker verandert, daaronder
de oorzaak, de gemeten getallen en het aantal tests.

### Stijl van de code

- Elke regel in de code die uit een meting of uit een voorval op een auto komt, zegt dat in
  het commentaar, met datum en getal. Houd dat vol: het is het geheugen van het project.
- Een verbetering telt alleen als ze gemeten vooruitgang geeft. Iets toevoegen waardoor
  andere bestanden slechter worden is achteruitgang, ook als de tests slagen.
- Geen verzonnen getallen. Een match van 97% heet nooit 100%.

---

## 6. De dagelijkse gang

| Wanneer | Wat |
|---|---|
| Overdag (klanten vanaf 10:30) | De app draait en moet ongestoord blijven. Geen inleesrondes, geen herstart zonder noodzaak |
| 23:00, elke avond | Windows-taak "OLS Tuner inlezen 23u" draait `H:\werkmap\vast\inlezen2300.ps1`: `update-library --no-practice`. Leest alleen wat nieuw is (`D:\Default` en `voorbeelden\`). Log: `H:\werkmap\vast\inlezen2300.log` |
| 's Nachts, alleen als de eigenaar het zegt | App dicht, learner in `practice` (zie 7), op het afgesproken uur learner stoppen en app weer starten |

Een nieuwe bewezen tune toevoegen: het paar als `.bin` in `voorbeelden\<map>\` zetten en in
`afgekeurd.json` onder `proven` noteren (sleutel = sha256 van het bestand waarvan geflasht is;
schrijven via een tijdelijk bestand en `os.replace`, eerst een kopie bewaren). De taak van
23:00 leert het.

---

## 7. De learner

- Starten: `OLSTuner.exe --store "H:\OLS Tuner Bibliotheek" practice --workers 9` (geeft 8
  processen, ± 79 GB). App en learner passen niet samen in het geheugen: één tegelijk.
- Stoppen: het bestand `library.stop` in de bibliotheek zetten; de learner slaat op en stopt
  binnen enkele minuten. Daarna `library.stop` weghalen.
- `library.resume` mag niet bestaan: de eigenaar bepaalt zelf wanneer er geleerd wordt.
- Voorbeeldscripts: `H:\werkmap\tmp\nachtstart2012.ps1` (app dicht, learner aan, wekker
  starten) en `nacht2012.ps1` (op het uur: stoppen en de app starten).
- `update-library --continuous` alleen als er nieuwe bestanden in een bronmap staan;
  `--full` loopt ook Database 1–4 opnieuw na (uren).

---

## 8. Vaste regels van de eigenaar

Deze gelden altijd, ook als een opdracht anders lijkt te vragen.

**Wordt niet gemaakt, in geen enkele vorm of combinatie:**

- DPF, EGR, AdBlue, OPF of katalysator uit, en verder bouwen op bestanden waar dat in zit.
- Foutcodes wissen, foutdetectie of bewaking uitschakelen, startbeveiliging omzeilen.
- Toerenbegrenzer wijzigen (ook hardcut, ook via de bak).
- Een zelf verzonnen maximum zonder voorbeeld ("extreem", blind Stage 2), onbekende kaarten blind toevoegen.
- Versleutelde bestanden kraken, handtekeningen of beveiligingen omzeilen.

**Regels van de keuzelijst:**

- Alleen tonen wat echt gemaakt kon worden.
- Geen pops + Vmax. Geen losse Vmax (alleen samen met een stage).
- Geen TEST-Burble: Burble alleen met damos of met een burble-versie van dezelfde software.
- Nooit een TEST op een al getuned bestand.
- Een bak heeft geen pops, Vmax of E85; een motorbestand krijgt geen baktunes.

**Omgang met de pc en de gegevens:**

- Geen bestanden van de gebruiker wijzigen of verwijderen. Herstelpunt (kopie) vóór elke wijziging aan productiegegevens.
- Geen programma's installeren of uitvoeren van buiten, geen beveiligings- of BIOS-instellingen wijzigen.
- Alleen processen stoppen die je zelf gestart hebt.
- Alleen melden wat echt gedaan en gemeten is.

---

## 9. Bekende open punten (19 december 2026)

| Punt | Stand |
|---|---|
| Siemens MS43 (BMW E46) wordt als versnellingsbak gezien | Fout in de herkenning, niet hersteld |
| Temic DQ200G2 van 1.540.096 bytes wordt als DQ250/DQ500 gezien | Niet hersteld; blokken worden verschoven geplaatst |
| Omrekening van pops bij BMW MG1CS201 (320i) gaf rommel in drie blokken | Niet hersteld; met de hand gecorrigeerd |
| Harder-knop voor pops (`strength.scale`) schaalt ongelijk | Reparatie wacht op toestemming |
| `stage1+vmax` op een bench-uitlezing van MD1CS001 komt niet vrij | Checksumregel blijft "niet vastgelegd" |
| ZF 8HP derde generatie (BMW, 4 MB) | Wordt sinds dist116 herkend en geweigerd; er is geen enkel voorbeeld |
| Baktunes die een toerengrens verhogen | Worden nog aangeboden; de eigenaar wil ze niet |

Voor alle open punten geldt: geen wijziging aan de app zonder ja van de eigenaar, en
alleen buiten klanttijd.

---

## 10. Als je maar vijf dingen onthoudt

1. De code maakt niets wat niet uit een echte tune komt. Houd dat zo.
2. Begin elk herkenningsprobleem bij `generate.available_profiles` en elk maakprobleem bij `generate.generate` en `transfer.py`.
3. Meet op de echte bibliotheek voordat je een regel toevoegt, en schrijf de meting in het commentaar.
4. Tests groen → bouwen → live zetten → hetzelfde bestand opnieuw openen → snelheid meten → pas dan pushen naar beide branches.
5. De app moet overdag draaien; alles wat de app sluit of de bibliotheek bijwerkt gebeurt 's avonds of op verzoek.
