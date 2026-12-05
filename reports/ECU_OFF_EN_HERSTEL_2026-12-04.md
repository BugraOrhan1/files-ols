# ECU OFF en herstel ? 4 december 2026

## Actuele uitvoering

De eerdere algemene OFF-blokkade is vervangen door **exacte bibliotheekreproductie** voor:

| Keuze | Interne sleutel | Voorwaarde |
| --- | --- | --- |
| Diesel AdBlue/SCR OFF | adblue_off | Afzonderlijke overeenkomstig benoemde bronversie |
| Diesel DPF OFF | dpf_off | Afzonderlijke DPF/FAP-bronversie |
| Diesel EGR OFF | egr_off | Afzonderlijke EGR-bronversie |
| Diesel DPF + EGR OFF | egr_off+dpf_off | Bronversie van de combinatie; geen samenvoeging van losse patches |
| Benzine KAT OFF | cat_off | KAT-bronversie; Lambda/O2 alleen wordt niet als KAT geaccepteerd |
| Benzine OPF/GPF OFF | gpf_off | Afzonderlijke OPF/GPF-bronversie; diesel-DPF wordt niet geaccepteerd |

Dit is uitvoerende code: de gekozen bronwijzigingen worden toegepast en de volledige uitvoer wordt
vergeleken met de SHA-256 van de opgeslagen OFF-versie. De invoer moet byte-identiek zijn aan het
volledige oorspronkelijke image van dat bronpaar. Een afwijkend bestand, ook met dezelfde ECU/SW-nummers
of een zeer hoge gelijkenis, krijgt geen generieke OFF-patch. Er worden geen adressen, kaarten of
checksumalgoritmen verzonnen. Lambda blijft een afzonderlijke categorie en is niet een van deze zes routes.

De gebruiker verklaart dat de bibliotheekbestanden werken. Dat wordt niet gepresenteerd als onafhankelijk
bewijs. De software reproduceert wat de auteur als OFF heeft benoemd; werking, fysieke aanwezigheid van
bijvoorbeeld OPF en behoud van overige beveiligingen in de bronversie zijn niet onafhankelijk vastgesteld.
Er worden geen extra wijzigingen aan beveiligingen toegevoegd, maar een onbekende wijziging die al in de
bronversie zit kan niet met alleen een label of hash worden uitgesloten. Dit is dus geen universele,
functioneel gevalideerde oplossing voor alle voertuigen of alle bestanden.

## Bevindingen in de broncode

De geopende checkout is `C:\Users\yazan\Documents\files-ols` (remote `BugraOrhan1/files-ols`).
De tuningapp staat in `ols_platform/tuning`. In de gecontroleerde bovenliggende mappen en de bron-/testboom
zijn geen AGENTS.md-bestanden gevonden. De bestaande ongetrackte `OPUS_BOUWPROMPT_NL.md` en `werkmap/`
zijn niet gewijzigd.

De bestaande opties waren niet uitsluitend decoratieve labels: versienamen selecteerden aangeleerde
bytewijzigingen. OPF/GPF werd echter onder diesel-DPF ingedeeld en KAT/Lambda was ??n profiel.
Die indeling is gecorrigeerd. Oude pakketten worden niet blind vertrouwd: de oorspronkelijke versienaam
wordt opnieuw geclassificeerd voordat een OFF-referentie gebruikt mag worden.

De keten is: native OLS-lezer ? RevisionTag + versie-images ? originele/getunede paren ? per ECU/softwarevariant
opgeslagen pakket ? exacte referentieselectie ? volledige SHA-256-controle ? bestaande integriteitspoort ?
onafhankelijke herlezing van de export en controle op wijzigingen buiten toegestane gebieden.
Bij pakketbouw worden nu ook checksumstatus, bronhash, ECU/HW/SW, leesvorm en overige beschikbare
bronmetadata bij elk exact paar bewaard. De variantcache is verhoogd zodat bijwerken deze gegevens opneemt.
Ontbrekende metadata blijven onbekend; bronmetadata zijn niet automatisch onafhankelijk geverifieerd.

OFF gebruikt geen donoroverzetting, TEST, verhouding/delta, aanpassing van sterkte of on-top-bewerking.
GPF en Lambda zijn ook uitgesloten van de algemene kaartleer-/overzetroute. Exacte versies zijn selecteerbaar;
een volgende versie mag niet opnieuw dezelfde tune kiezen. Oude OFF-resultaatcaches worden niet gebruikt.
Bij export wordt het bronpaar uit het actieve pakket opnieuw gecontroleerd, niet alleen het resultaatlabel.
Een expliciete CS--referentie wordt geweigerd. Ook voor een bruikbare referentie blijven de bestaande
checksumcontracten en niet-overschrijfcontroles van kracht. Een bron met NOCS of onbekende checksum wordt
niet door deze wijziging automatisch geschikt verklaard om te flashen.

## Werkelijke netwerkbibliotheek

De lokale instellingen verwijzen naar `\\Dell\d\Database 1` t/m `Database 4` en `Default`.
Database 1 is bereikbaar. E?n miljoen bestanden is een gebruikersopgave; dit totaal is niet geteld.
De lokale standaardopslag had bij inspectie geen actief pakket of bibliotheekstatus.

Een alleen-lezen steekproef van de eerste 40 OLS-bestanden leverde 11 OFF-versielabels op: 3 EGR,
1 Stage 2+EGR, 1 DPF+AdBlue, 3 DPF, 1 Stage 1+DPF en 2 DPF+EGR.
Drie nader ge?nspecteerde projecten hadden geen kaartdefinities: Audi EDC16U34 / 03G906021J,
VW EDC17C46 / 03L906018 en Mercedes Delphi CRD3. Dat zegt niets over kaartdefinities elders in de bibliotheek.

Vervolgens zijn vier echte projecten lokaal gekopieerd voor een reproductieproef; de netwerkbronnen
zijn niet gewijzigd en er is geen productie-index gestart of aangepast:

| Project | Profiel | Gemeten uitkomst |
| --- | --- | --- |
| 100007.ols | EGR | Geweigerd: bron noemt CHECKSUM_INVALID_IN_REFERENCE / CS- |
| 100010000.ols | DPF | Volledige output SHA-256 gelijk aan bronversie |
| 100010002.ols | EGR | Volledige output SHA-256 gelijk aan bronversie |
| 100010002.ols | DPF+EGR | Volledige output SHA-256 gelijk aan bronversie |
| 100010023.ols | DPF | Volledige output SHA-256 gelijk aan bronversie |
| 100010023.ols | DPF+EGR | Volledige output SHA-256 gelijk aan bronversie |

Hashes en resultaten staan in `off_library_sample_2026-12-04.json`. Er zijn voor deze proef geen
checksumcontracten toegevoegd en geen BIN-exports gemaakt. Alle vijf reproducties hadden export_ready=false.
Dit vergelijkt de uitvoer met native ge?xtraheerde bronversies, niet met nieuwe onafhankelijke WinOLS-exports.
AdBlue, KAT en OPF/GPF zijn in deze vervolgstap uitsluitend met synthetische fixtures getest.

## Inname en Origineel herstellen

Desktop, web en CLI archiveren de ontvangen bytes v??r generatie onder `<store>/originals/`.
Het archief bevat de volledige bytes, SHA-256, lengte, aangetroffen ECU/HW/SW-patronen, leesvorm en
`factory_software: not_established`. Niet aantoonbare gegevens blijven unknown. Een bestandsnaam geldt
niet als bewijs voor OBD/VR/bench/boot. De werkkopie staat onder `<store>/intake/`; bestaande archieven
of werkkopie?n worden gecontroleerd of geweigerd, nooit overschreven.

**Origineel herstellen** is beschikbaar op desktop en web en als CLI `restore-original`.
Het controleert de archiefhash, payloadhash, lengte en binding aan de verwachte innamehash en schrijft
naar een nieuw bestand. Het resultaat is exact de ingelezen toestand, niet automatisch fabriekssoftware.
Compatibiliteit betekent hier de juiste inname, niet bewezen geschiktheid voor een aangesloten voertuig.
De pure in-memory functie `generate(bytes, ...)` archiveert niet zelf; API-aanroepers gebruiken eerst intake.
Het archief blijft bewaard na sessieverloop. SHA-256 is geen externe ondertekende attestatie.

## Instructieconflict en resterende grenzen

`OPUS_BOUWPROMPT_NL.md:49` verlangt: ?Houd diagnose, emissievoorzieningen en fabrieksbeveiligingen functioneel.?
Het emissiedeel botst met de nieuwe gebruikersopdracht; die heeft daarvoor voorrang. Behoud van overige
beveiligingen blijft een eis. Alleen exacte reproductie is hier aangetoond, geen inhoudelijke controle van
iedere bronbewerking. De circuit-/toestemmingsverklaring en de verklaring dat alle bestanden werken
blijven gebruikersverklaringen. Er worden geen juridische uitspraken gedaan.

Voor ondersteuning van niet-identieke uitlezingen ontbreken per variant beoordeelde kaart-/patchdefinities,
leesprotocol/segmentindeling, adresvertaling, datatype/eenheden en uitleg van alle gewijzigde bytes,
bewijs van behoud van overige diagnoses/beveiligingen, een geverifieerde integriteitsroute en onafhankelijke
functionele validatie. Ook volledige dekking en prestaties op ??n miljoen bestanden zijn niet getest.

## Gewijzigde bestanden

Onder `ols_platform/tuning/`: `support.py`, `originals.py`, `ols_versions.py`, `generate.py`, `export.py`,
`choices.py`, `exact.py`, `maps.py`, `package.py`, `library.py`, `result_cache.py`, `app.py`, `web.py`,
`__main__.py`, `selftest.py`. Tevens `.github/workflows/windows-build.yml` (CS--referentie hoort te worden geweigerd).
Tests: `test_tuning_off_reference.py`, `test_tuning_intake_support.py`, `test_tuning.py`,
`test_tuning_background.py`, `test_tuning_choices.py`, `test_tuning_web.py`, `test_tuning_result_cache.py`,
`test_tuning_maps.py`. Dit rapport en het JSON-steekproefrapport leggen de meetresultaten vast.

## Tests op de broncode

- 64 tests (v??r toevoeging van ??n extra CLI-bestandsnaamtest): off_reference, intake_support, choices, web, family_key, result_cache, maps en compose: OK.
- 31 tests in test_tuning: OK, ??n skip omdat PY_OLS_PATH niet is ingesteld.
- 8 tests in test_tuning_background: OK.
- Totaal: 104 tests, 103 geslaagd en ??n overgeslagen. Geen volledige repositorysuite uitgevoerd.
- Daarna off_reference + maps opnieuw na behoud van inputclassificatie en uitsluiting van GPF/Lambda:
  15 tests, OK (onderdeel van bovenstaande modules).
- Uitgebreide selftest: zes synthetische OFF-exports, weigering van afwijkende input, herstel,
  niet-overschrijven en bestaande Stage 1-controles: alle controles geslaagd in Python.
- compileall en git diff --check: geslaagd bij controle van de bronwijzigingen.

Tijdens tests verschenen ResourceWarnings over tijdelijke pakketbestanden/detached subprocesses.
Een eerdere aanroep via Python-stdin gaf twee Windows spawn-fouten; via python -m unittest slaagden
beide modules. Reproductie- en softwaretests zijn geen voertuig-, flash- of testbankvalidatie.

- Extra CLI-test: de standaardnaam van een KAT-export bevat cat_off, niet stage1; geslaagd.
- De ingebouwde selftest en CLI-dispatch voor restore-original zijn uitgebreid voor de portable EXE.
- packaging/LEESMIJ.txt beschrijft de zes exacte OFF-routes, bijwerken van pakketten en herstel.

## Geteste Windows-build

Portable ZIP: `dist/OLSTuner-off-reference-20261204-final.zip`.
SHA-256: `551a7fb7a7ae9417276d747e1a63058045887d1c1bcb4a4c282b426594acea11`.
Gebouwd met Python 3.12.10 en PyInstaller 6.11.1 in een afzonderlijke buildomgeving.
De complete map inclusief `_internal` moet worden uitgepakt. De bestaande installatie is niet vervangen.
Werk de bibliotheek bij met deze versie: bestaande paargegevens worden opnieuw verpakt met de vereiste
bronmetadata. De eerste verwerking van de volledige bibliotheek is hier niet uitgevoerd.

De uiteindelijke ZIP is opnieuw uitgepakt en de EXE is gestart met een geïsoleerde opslag en zonder
Python op het PATH van het proces. Alle 13 aanroepen leverden de verwachte exitcode op:
selftest, GUI-smoke, lege pakketlijst, training op vier echte lokaal gekopieerde OLS-projecten,
vijf byte-identieke OFF-dry-runs, één weigering van een CS--referentie, één exportweigering zonder
checksumcontract, herstel via restore-original en weigering van een tweede herstel naar dezelfde naam.
De volledige uitvoerhash van elke geslaagde echte dry-run kwam overeen met de referentie.
De selftest exporteerde alle zes OFF-profielen uitsluitend met synthetische testgegevens en testcontracten.
Voor echte ECU-families zijn geen checksumcontracten toegevoegd en geen BIN-exports gemaakt.
GUI-smoke test het construeren en openen van de schermen; er is geen visuele layoutbeoordeling uitgevoerd.
Dit is een test op deze ontwikkel-pc, niet op een schone pc zonder geïnstalleerde Python-runtime.
Details: `off_windows_build_2026-12-04.json`. Er is geen voertuig-, flash- of testbankvalidatie uitgevoerd.
