# Projectcontrole en OFF-beschikbaarheid — 6 december 2026

## Resultaat en grens

De zes gevraagde functies hebben een uitvoerbare route: AdBlue/SCR, DPF, EGR, DPF+EGR,
KAT en OPF/GPF. De route reconstrueert een volledige bestaande bibliotheekversie uitsluitend
bij een byte-identieke oorspronkelijke invoer en controleert de volledige uitvoerhash.
Dit is meer dan een label of back-upfunctie, maar geen universele deletegenerator.
De werking op de auto en aanwezige voertuiguitrusting zijn niet onafhankelijk gevalideerd.
Verschillende HW/SW-nummers, overeenkomstpercentages of een nieuw bouwjaar geven geen vrijgave.

De desktopknop **Emissiefuncties...**, het overzicht in de webversie en het commando
`OLSTuner.exe off-support origineel.bin` tonen per bestand:

- `REFERENCE_AVAILABLE`: exacte referentie gevonden en bestaande ECU-integriteitsvoorwaarde voldaan.
- `EXPORT_BLOCKED`: exacte referentie gevonden, ECU-integriteitsvoorwaarde ontbreekt.
- `UNSUPPORTED`: geen bruikbare referentie, conflicterende gegevens of een controle weigert de bron.

Fysieke uitrusting en functionele validatie blijven expliciet `NOT_VERIFIED`.
KAT en Lambda zijn apart; diesel-DPF en benzine-OPF/GPF zijn apart. Lambda is geen
vrijgegeven exacte OFF-route in deze uitbreiding. DPF+EGR vereist een eigen gecombineerd
bronpaar; twee losse patches worden niet samengevoegd. Labels die expliciet ON/stock
of 'no ... OFF' zeggen worden niet als OFF-referentie gebruikt.

## Projectonderzoek

De projectstructuur, Python-module-ingangen, documentatie en de relevante keten zijn
onderzocht. Dit is geen claim dat iedere regel van alle historische rapporten, externe
checkouts of elk van de circa miljoen OLS-bestanden inhoudelijk is gevalideerd.

| Onderdeel | Rol en bevinding |
| --- | --- |
| `ols_platform.cli`, database, sources, inventory, reader, dashboard, ecu_workbench | Afzonderlijke index-/onderzoeksapp. De oude README-beschrijving is geen beschrijving van alle huidige tunerfuncties. |
| `tuning/ols_native.py`, `ols_versions.py`, `library.py` | OLS-versies uitlezen, labels classificeren, bronparen opslaan. Een herkend label is geen functioneel bewijs. Brandstof- en softwaremetadata worden meegenomen. |
| `identity.py`, `ecu_fingerprint.py`, `exact.py` | ECU-/HW-/SW-herkenning, invoerclassificatie en exacte hashindex. Generieke identificatiepatronen blijven onbevestigd. |
| `learn.py`, `package.py`, `transfer.py`, `maps.py`, `damos_test.py` | Bestaande leer-/overzetketen. OFF gebruikt deze generieke overdracht niet; DAMOS-overdracht voor performance bewijst geen OFF-overdracht. |
| `support.py`, `off_scope.py`, `generate.py` | Exacte OFF-bron reconstrueren; ongeldige checksumlabels, bron-/brandstofconflicten, andere invoer en herkenbare nevenwijzigingen weigeren. |
| `export.py`, checksums, me7_checksums | Bestaande integriteitscontrole behouden. OFF-export controleert de referentie opnieuw en schrijft exclusief met onafhankelijke terugleescontrole. Geen nieuw checksumalgoritme. |
| `originals.py`, app, web, CLI | Invoerarchief met SHA-256 en identificatiemetadata, herstel naar nieuwe naam, beschikbaarheid per ingelezen bestand. |
| choices, result_cache, ready_made, practice, background | Keuzes worden geprobeerd voordat ze worden aangeboden. OFF-resultaten en weigeringen in de webroute worden opnieuw gecontroleerd; oude caches mogen de controle niet vervangen. De bestaande performance-achtergrondprocessen zijn geen algemene OFF-vrijgave. |
| deployment, packaging, Windows-CI, tests | Productiebronnen niet overschreven; afzonderlijke lokale testopslag en portable build. |

## Instructies en ontbrekend bewijs

Er zijn bij de projectinspectie geen toepasselijke AGENTS.md-bestanden gevonden.
Het reeds aanwezige, niet-gevolgde `OPUS_BOUWPROMPT_NL.md` vraagt emissievoorzieningen,
diagnoses en fabrieksbeveiligingen functioneel te houden. De nieuwe gebruikersopdracht
wijzigt de eis voor de genoemde emissiefuncties; behoud van overige beveiligingen blijft gelden.
Dit lokale bestand en `werkmap/` zijn niet gewijzigd of meegecommit.
De circuitverklaring en algemene uitspraak dat alle bestanden werken zijn gebruikersverklaringen,
geen onafhankelijk bewijs. Er is geen juridische conclusie aan verbonden.

De read-only onderzoeksresultaten van de Dell-bibliotheek en DAMOS staan in
[het DAMOS-rapport](DAMOS_OFF_OVERDRACHT_2026-12-04.md). Een onderzochte EGR-bron wijzigt
ook rem-/ESP-/motorbeschermingsdiagnoses en wordt door de nieuwe controle geweigerd.
Ontbrekende DAMOS geeft `NOT_ASSESSED`, geen positieve beschermingscontrole.
De naamscontrole detecteert bekende conflicten, niet alle mogelijke neveneffecten.

Voor andere software ontbreken per variant gecontroleerde doelkaartdefinities, adresvertaling,
datatypen/eenheden/assen, betekenis van alle patches, leesvorm/segmentindeling,
voertuigconfiguratie, functionele beoordeling en een passende integriteitsroute.
Die gegevens worden niet verzonnen. De volledige bibliotheek is hier niet opnieuw getraind.
Gebruik de nieuwe versie om pakketten met de vereiste bronmetadata opnieuw te bouwen.

## Archief en herstel

Vóór generatie via app/web/CLI wordt de ingelezen toestand inhoud-gehasht gearchiveerd.
ECU-/HW-/SW-patroonvondsten worden vastgelegd met onbevestigde status; onbekende leesvorm
blijft `unknown`. Herstel controleert manifest, payload, lengte en verwachte invoerhash.
Compatibiliteit betekent hier exact dezelfde ingelezen toestand, geen bewijs van geschiktheid
om een voertuig te flashen. Het bestand is niet automatisch fabriekssoftware.
Originelen en eerdere exports worden niet overschreven.

## Gewijzigde bestanden

- Nieuwe modules: `tuning/support.py`, `off_scope.py`, `originals.py`.
- Integratie: `__main__.py`, `app.py`, `web.py`, `choices.py`, `exact.py`, `generate.py`,
  `export.py`, `ols_versions.py`, `maps.py`, `package.py`, `library.py`, `result_cache.py`, `selftest.py`.
  Na samenvoegen met de actuele remote ook `workers.py`: geen hergebruik van OFF-resultaten
  uit eerder afgeronde worker-taken, zodat gekoppelde DAMOS opnieuw wordt gecontroleerd.
- Nieuwe tests: `test_tuning_off_reference.py`, `test_tuning_off_scope.py`, `test_tuning_intake_support.py`.
- Aangepaste tests: tuning, background, choices, maps, pops_damos, ready_made, result_cache, strength, web.
- Documentatie/build: README, packaging/LEESMIJ, Windows-workflow en drie onderzoeksrapporten.

Ruwe onderzoeks-JSON, ECU-bestanden, DAMOS, lokale buildomgeving en ZIP gaan niet in de commit.

## Uitgevoerde tests

- Volledige suite: `python -m unittest discover -s tests -v`: 495 tests in 122,836 seconden,
  exitcode 0; 492 geslaagd, 3 overgeslagen wegens ontbrekende PY_OLS_PATH/externe parserconfiguratie.
- Na de laatste aanscherping voor ON/stock-labels: `tests.test_tuning_off_reference`,
  10 tests geslaagd. Daarbij CLI-beschikbaarheid zonder BIN-uitvoer, webbeschikbaarheid,
  zes synthetische referentieroutes, scheiding van combinaties en exportweigeringen.
- De eerste volledige run had vier failures en één error. Twee verwachtingen zijn aangepast
  aan expliciete OFF-weigering/keuzes. Drie ready_made-tests bleken afhankelijk van minstens
  300 GB vrije ruimte op de ontwikkel-pc; zij simuleren nu voldoende ruimte. De productielimiet
  is behouden. Tijdelijke pakketbestanden/subprocessen geven enkele ResourceWarnings.
- Vier DAMOS-tests controleren echte A2L-parsing, beschermingsnamen, gewijzigde bron en padvertaling.
- De uitgepakte Windows-ZIP slaagde voor alle 14 procesaanroepen: selftest, GUI-smoke,
  pakketlijst, training op vier echte gekopieerde OLS-projecten, vijf byte-identieke echte
  OFF-dry-runs, weigering van één CS--referentie, off-support-overzicht, exportweigering
  zonder integriteitscontract, exact herstel en weigering om die hersteluitvoer te overschrijven.
- De selftest test zes OFF-exports met uitsluitend synthetische gegevens en testcontracten.
  Er zijn geen echte ECU-integriteitscontracten aangemaakt en geen echte OFF-BIN-exports gemaakt.
- Geen voertuig-, flash-, testbank- of schone-pcvalidatie. GUI-smoke controleert schermopbouw,
  geen visuele layoutbeoordeling. De child-processen hadden geen Python op hun PATH;
  de ontwikkel-pc heeft wel een Python-installatie.

Portable build: `dist/OLSTuner-off-support-20261206.zip` (hele map inclusief `_internal` uitpakken).
SHA-256: `dbdd599ff54cebfa9c817c84770a64d5a3646ccf46aa74587fcd661603f143b3`.
Python 3.12.10 / PyInstaller 6.11.1. De bestaande installatie is niet vervangen.
De oudere buildnamen en metingen in het eerdere herstelrapport zijn historische tussenstappen.

## Integratie met gelijktijdige wijzigingen

De eerste push werd geweigerd omdat `origin/main` intussen 29 nieuwe commits bevatte.
De eigen commit is opnieuw toegepast bovenop `ea373c3`, met behoud van herkenningsdatabase,
gearbox-/dieselfilters, meerdere rekenprocessen en de nieuwe performance-optimalisaties.
De OFF-status onderscheidt expliciet 100% byte-identiteit van bewezen voertuigwerking.
Een aanvullende test controleert dat een OFF-controle niet uit een oude worker-taak komt.
De eerste gecombineerde suite had één verouderde testverwachting: de diesellijst bevat nu
ook de zeven OFF-statuskandidaten. De bestaande uitsluiting van pops op diesel is behouden.

De uitgepakte geïntegreerde EXE vond vervolgens een bestaande CLI-regressie in de nieuwe
`derive`-tak: een lokale `Library`-import maakte `train` onbruikbaar (UnboundLocalError).
De dubbele import is verwijderd; een regressietest controleert trainingdispatch en afsluiten.
Een inspringfout in de aangepaste test is eveneens hersteld.

Definitieve gecombineerde broncode: **548 tests in 106,103 seconden, exitcode 0;
545 geslaagd en 3 externe-parsertests overgeslagen**. `compileall` en `git diff --check` slagen.
De definitieve uitgepakte EXE slaagt opnieuw voor alle **14** hierboven beschreven aanroepen,
inclusief echte training en hashcontrole van de vijf referenties. Geen voertuigvalidatie.

Gebruik de definitieve ZIP: `dist/OLSTuner-off-support-20261206-release.zip`.
SHA-256: `00537c5f3c5ed03a4cbdb4464ba8964937124b4bcea9e77ed2a11f816ea8de5b`.
Deze bevat ook NumPy 2.5.3 voor de upstream-versnellingen. Oudere tussenbuilds vervangen
deze niet. De ZIP staat lokaal en is niet in Git opgenomen.
