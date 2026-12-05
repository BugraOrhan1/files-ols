# DAMOS en overdracht tussen softwarevarianten — 4 december 2026

De gewenste vervolgstap is leren op kaart-/functieniveau, met eigen definities voor de doelsoftware,
zodat een donor en doelbestand verschillende software- of hardwarenummers kunnen hebben.
De huidige OFF-uitvoering blijft exacte reproductie. Universele OFF-overdracht voor alle auto's,
willekeurige hardware en onbekende software is niet geïmplementeerd of aangetoond.
Een DAMOS beschrijft kalibratieobjecten voor bepaalde software; het is geen universeel OFF-recept.

## Alleen-lezen inventaris

De opgegeven bibliotheek op Dell is bereikbaar. Het opgeslagen bibliotheekoverzicht noemt
1.074.706 bronprojecten en een gepubliceerd pakket met 705.524 paren. Dit zijn opgeslagen tellingen;
de volledige broncollectie is in deze sessie niet opnieuw geteld of verwerkt.
De A2L-index bevat 4.841 records: 3.140 bruikbaar volgens de bestaande indexer en 1.701 overgeslagen.
Er zijn 8.668 opgeslagen koppelingen tussen originele BIN-hashes en A2L-bestanden.

Een read-only SQL-selectie van de bestaande bibliotheek gaf:

| Bestaande categorie | Opgeslagen paren | Daarvan met opgeslagen DAMOS-koppeling |
| --- | ---: | ---: |
| EGR OFF | 72.924 | 4.671 |
| DPF OFF | 64.623 | 4.030 |
| AdBlue OFF | 27.142 | 374 |
| DPF+EGR OFF | 9.790 | 935 |
| KAT OFF (oude, gemengde categorie) | 15.553 | 1.379 |
| OPF/GPF OFF (nieuwe categorie) | 0 | 0 |

Nul in de nieuwe GPF-categorie bewijst niet dat er geen GPF-voorbeelden zijn: de bestaande bibliotheek
is opgebouwd met de oude indeling waarin OPF/GPF onder DPF viel. Ook KAT/Lambda moet opnieuw worden
ingedeeld. De tellingen zijn niet gededupliceerd tot onafhankelijke voertuigproeven en bewijzen geen werking.

## Steekproef van vijf OFF-paren met gekoppelde DAMOS

De originele hash en de EPK-softwarestempel op het verwachte adres zijn gecontroleerd. De bestaande
A2L-parser is gebruikt om gewijzigde bytes aan kalibratieobjecten toe te wijzen:

| Profiel / familie | Gewijzigde bytes | Aan objecten toe te wijzen | Niet toegewezen |
| --- | ---: | ---: | ---: |
| EGR / EDC17CP14 | 602 | 602 | 0 |
| DPF / EDC17CP20 | 525 | 525 | 0 |
| AdBlue / EDC17CP20 | 506 | 282 | 224 |
| DPF+EGR / EDC17CP14 | 961 | 961 | 0 |
| KAT / MG1CS003 | 270 | 270 | 0 |

Volledige toewijzing is geen functionele validatie. In het geselecteerde EGR-voorbeeld wijzigt de
bron onder meer foutklassen en uitschakelmaskers waarvan de DAMOS-namen verwijzen naar rem-/ESP-
en motorbeschermingsdiagnoses. Daarom is een profielnaam geen bewijs dat uitsluitend die functie
verandert. Het AdBlue-voorbeeld bevat daarnaast 224 bytes die deze parser niet aan ondersteunde
kalibratieobjecten kon toewijzen. Die kunnen niet als onderbouwde kaartregel worden overgezet.

De gedetailleerde, lokale JSON-onderzoeksbestanden bevatten bronverwijzingen en DAMOS-extracten.
Ze worden niet meegecommit. Er zijn geen ECU-images of DAMOS-bestanden aan de repository toegevoegd.

## Uitgevoerde codewijziging

`off_scope.py` voegt een negatieve controle toe aan exacte OFF-generatie en export:

- Bij een gekoppelde DAMOS worden bronstempel, EPK en adresvertaling opnieuw gecontroleerd.
- Gewijzigde kaarten met herkenbare namen voor rem-, ESP-, motorbeschermings-, startonderbreker-
  of snelheids/toerentalbeveiligingsfuncties leiden tot weigering. De namen worden uitsluitend gebruikt
  om te weigeren, nooit om een OFF-wijziging te verzinnen.
- Een verouderde of onleesbare gekoppelde DAMOS leidt tot weigering.
- Geen DAMOS betekent expliciet NOT_ASSESSED, geen bevestiging van veiligheid of werking.
- De controle schrijft niet naar de gedeelde DAMOS-cache. Windows-drivepaden worden alleen naar een
  UNC-pad vertaald wanneer het expliciet dezelfde drive-share is.

De nieuwe controle heeft het hierboven genoemde echte EGR-paar geweigerd met off_protected_maps.
Er zijn vier gerichte tests toegevoegd voor naamdetectie, padvertaling, daadwerkelijke A2L-parsing,
verouderde bronnen en ontbrekend bewijs; alle vier slagen. Geen voertuigvalidatie uitgevoerd.

## Wat nog ontbreekt voor overdracht

Per doelfamilie moeten alle relevante wijzigingen naar eenduidige doeldefinities worden vertaald,
met gecontroleerde datatype-/eenheid-/ascompatibiliteit, geldige oorspronkelijke waarden,
verklaarde afhankelijkheden, behoud van overige beveiligingen en passende checksum-/signatuurcontrole.
Onverklaarde codepatches en onbekende doelvarianten krijgen geen generieke vervanging.
De bestaande DAMOS-overdracht voor Stage 1/2 is geen bewijs dat OFF-overdracht al werkt.
De controle en de gemeten dekking zijn een concrete vervolgstap, geen volledige uitvoering van
het verzoek om alle auto's en willekeurige HW/SW-combinaties automatisch te tunen.
