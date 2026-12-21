# OLS Tuner – hoe het programma werkt

Dit document legt het hele programma uit: wat het doet, hoe het leert, hoe het een
bestand herkent, hoe het een tune maakt en welke beveiligingen erin zitten.
Het is geschreven vanuit de code zelf (map `ols_platform/tuning`); getallen die
hier staan zijn de instellingen in de code of metingen die in de code zijn vastgelegd.

---

## 1. In één alinea

OLS Tuner bedenkt zelf geen tunes. Het verzamelt echte tunes die tuners hebben
gemaakt (een fabrieksbestand plus de getunede versie ervan), onthoudt per ECU-software
precies welke bytes zij veranderden, en zet die veranderingen over op het bestand dat
jij opent. Past jouw bestand exact bij een voorbeeld, dan krijg je dezelfde tune.
Lijkt het er alleen op, dan wordt elke wijziging opnieuw geplaatst en waar nodig
omgerekend. Lukt dat niet aantoonbaar, dan weigert het programma of noemt het de
uitkomst een TEST. Elke geschreven byte is te herleiden tot een echte tune.

---

## 2. De onderdelen

| Onderdeel | Wat het is | Waar |
|---|---|---|
| Bibliotheek | Alle voorbeelden, de leerresultaten en de pakketten | `H:\OLS Tuner Bibliotheek` |
| Learner | Achtergrondproces dat bronmappen inleest, leert en oefent | `OLSTuner.exe update-library` / `practice` |
| Pakket | Bevroren, genummerde versie van alles wat geleerd is (`.olstune`) | `packages\` in de bibliotheek |
| App | Het venster op de server-pc: origineel kiezen, tuning kiezen, BIN maken | `app.py` |
| Webpagina | Hetzelfde in de browser van een ander apparaat | `web.py`, poort 8765 |
| Rekenhulpen | Drie extra processen die keuzes tegelijk uitrekenen | `workers.py` |

De app en de learner gebruiken elk veel geheugen (de app 8–12 GB plus drie
rekenhulpen van ± 10 GB, de learner ± 73 GB met 7 processen). Daarom draait er
steeds maar één van de twee.

---

## 3. Waar de kennis vandaan komt

### 3.1 WinOLS-projecten (`ols_native.py`, `ols_versions.py`)

De bronmappen bevatten WinOLS-projecten (`.ols`). Het programma heeft een eigen
lezer; WinOLS zelf is niet nodig. Uit elk project haalt het:

- de kopgegevens: merk, model, ECU-type, hardware- en softwarenummer;
- de **RevisionTag**: de lijst met versienamen in volgorde, bijvoorbeeld
  `1 (Original, Stage 1: NOCS)`;
- de **versiebeelden**: de ruwe bytes van elke versie (origineel, Stage 1, ...).

Dat de volgorde van namen en beelden klopt is gecontroleerd tegen onafhankelijke
exports uit WinOLS (zelfde SHA-256).

### 3.2 Welke tuning is een versie? (`classify_profile`)

De versienaam bepaalt het soort tuning. `Stage 1`, `Stufe 2`, `st1`, `pop & bang`,
`Vmax off`, `E85`, `start/stop off` enzovoort worden herkend en omgezet naar een
vast profiel (`stage1`, `stage2`, `pop_bang`, `vmax`, ...). Combinaties blijven
combinaties (`stage1+vmax`). Bij pops wordt ook de sterkte gelezen (zacht, hard,
burble / −15°). Een naam als "limiter" of een vaste snelheid telt niet als Vmax.
Versies waarvan de naam niets zegt, worden niet als voorbeeld van een tuning gebruikt;
ze helpen alleen om te zien of een bestand al bewerkt is.

#### Herkende soorten en combinaties

Voorbeelden zijn onder meer Stage 1–4, Pop & Bang, Vmax, launch control,
hardcut, Nmax, E85/Flex, start/stop, EGR-, DPF-, OPF-, AdBlue- en KAT OFF. Ook
namen als Eco tuning, Anti-lag, No-lift/Flat shift en Map switching worden
herkend. De lijst is niet uitputtend: een naam bewijst nooit wat daadwerkelijk
in de versie is aangepast.

Herkende onderdelen in één naam worden als één combinatie bewaard, bijvoorbeeld
`Stage 1 + EGR OFF + DPF OFF + AdBlue OFF` of `Stage 2 + OPF OFF + KAT OFF`.
Een echt combinatievoorbeeld heeft voorrang. Sommige bestaande, onafhankelijke
functies kunnen ook uit losse voorbeelden worden samengevoegd als hun wijzigingen
verenigbaar zijn; dit geldt niet automatisch voor alle onderdelen. Voor OFF, Nmax en
functies die programmacode of schakelaars kunnen bevatten wordt geen nieuwe
TEST-tune bedacht of uit losse functies samengesteld. Een geschikt voorbeeld
blijft noodzakelijk en de uitkomst moet gecontroleerd worden.

### 3.3 Losse voorbeelden (`binpairs.py`)

In de map `voorbeelden` in de bibliotheek mogen losse `.bin`-bestanden staan.
Een bestand waarvan de naam een tuning noemt, wordt bij voorkeur gekoppeld aan
een passend origineel in dezelfde submap: zelfde grootte, overeenkomende
identificatieteksten en hoogstens 10 % andere bytes. Zijn daar geen passende
origineelkandidaten, dan zoekt de app ook in de overige voorbeeldmappen.
Bij gelijke afstand tot verschillende originelen wordt geen koppeling gegokt.
Binnen dezelfde map krijgt een herkenbaar origineel voorrang. Een naam zoals
`Rev Limiter`, een bewerkte versie of een kopie van een bekende tune valt af.
Bij een neutrale naam zoekt het programma naar gedeelde identificatietekst
of een aanwijzing dat het bestand een uitlezing is.

Bij elke scan vergelijkt het programma de inhoud van beide bestanden met de
vorige koppeling. Een beter passend origineel kan een eerdere koppeling
vervangen, zelfs als de tune ongewijzigd is. Verouderde koppelingen zonder
andere bron gaan naar het archief. De bestanden blijven beschikbaar voor herstel.

Maak daarom per gekocht origineel/tuningpaar een eigen submap. Ook een grote
voorbeeldenmap wordt bij het bijwerken opnieuw op nieuwe bestanden doorzocht. Tunes met EGR-, DPF-, OPF-,
AdBlue- of KAT OFF worden ook geleerd. Een OFF-combinatie met expliciet DTC OFF
in de naam wordt als combinatie geleerd, niet als losse OFF-tune; alleen DTC OFF
wordt niet uit losse voorbeelden geleerd.

Voor OFF-tunes blijft een passend echt voorbeeld nodig; er wordt geen TEST-tune
bedacht. DPF en OPF zijn aparte profielen. Controleer altijd de naam en herkomst
van het voorbeeld. Exact bekende OFF-versies zijn ook afzonderlijk te kiezen.
Na een wijziging in de programmaversie moet de bibliotheek opnieuw worden
geleerd; voor nieuwe losse voorbeelden moet ook opnieuw worden ingelezen.

De kaartkennis die waarden van kaarten verplaatst of omrekent wordt niet op
OFF-tunes toegepast: deze kunnen schakelaars of programmacode bevatten in plaats
van gewone kaarten. Dat blokkeert het leren van voorbeelden en het reproduceren
of zorgvuldig overzetten van hun wijzigingen niet. Onduidelijke namen en
combinaties die niet expliciet zijn beschreven worden niet gegokt.

### 3.4 Afgeleide tunings (`derive.py`)

Veel originelen hebben Vmax of pops alleen in een combinatie ("Stage 1 + Vmax")
terwijl hetzelfde origineel ook de kale "Stage 1" heeft. Zit die kale versie
ongewijzigd in de combinatie, dan zijn de cellen die er bovenop komen de losse
tuning. Die wordt als eigen voorbeeld opgeslagen (versienaam begint met `afgeleid:`).
Er wordt niets afgeleid als de rest groter is dan zo'n tuning ooit is, bij
combinaties die ook iets uitschakelen, of bij pops op een diesel.

### 3.5 Damos (`damos.py`, `damos_maps.py`)

Een damos (A2L-bestand) beschrijft één softwareversie: elke kaart met naam,
omschrijving en adres, plus de softwarestempel (EPK) met zijn adres. Het programma
leest damos alleen als tekst, ook rechtstreeks uit een zip; er wordt niets
uitgevoerd of uitgepakt.

- De **index** (`damos_index2.json.gz`) bevat per damos alleen de stempel, het
  stempeladres en een steekproef van adressen. De volledige namenlijst staat per
  damos in een eigen klein cachebestand.
- Een damos hoort bij een bestand als de stempel letterlijk in het bestand staat.
  Uit de plek waar hij staat volgt de verschuiving tussen ECU-adres en bestandspositie.
  Een damos wordt nooit op naam gekoppeld.
- Bij het starten laadt de app eerst de opgeslagen index en pas na de bibliotheek
  worden nieuwe damos ingelezen, op de achtergrond.

Damos worden gebruikt om wijzigingen een naam te geven ("KFMIRL – Sollfüllung"),
om pops schoon te maken (§ 8.4) en voor de damos-TEST (§ 9.3).

---

## 4. Hoe het leert

Het leren gebeurt in vier stappen. De learner doet ze op de achtergrond en schrijft
zijn voortgang elke 3 seconden naar `library_status.json`.

### 4.1 Inlezen (`library.py`)

- Bronmappen worden alleen gelezen, nooit gewijzigd.
- Een kleine groep werkprocessen leest de projecten; het hoofdproces legt elk
  afgerond project direct vast in SQLite (`library.sqlite3`). Een onderbroken
  ronde gaat dus verder waar hij was.
- Per project worden paren gemaakt: **origineel + getunede versie + profiel**.
  Het origineel wordt één keer opgeslagen (`originals\<sha>.bin.gz`), van de tune
  alleen de verschillen.
- **Vervuiling** wordt opgespoord: een beeld dat in het ene project origineel is en
  in een ander een tune ("terug naar standaard", een getunede uitlezing opgeslagen
  als origineel) wordt niet als voorbeeld gebruikt.
- Projecten zonder ECU-type krijgen de familie die hetzelfde origineel elders heeft,
  als alle projecten met een naam het eens zijn.

### 4.2 Leren per softwareversie (`learn.py`, `package.py`)

Voorbeelden worden gegroepeerd per ECU-familie en softwareversie (grootte plus
identiteitsnummers). Per groep en per profiel:

1. **Verschillen zoeken.** Elk paar wordt vergeleken; veranderde bytes die dicht bij
   elkaar liggen worden één gebied.
2. **Gebieden verenigen.** Een gebied hoort bij het profiel als het in voldoende
   paren verandert. Zo ontstaat de set "welke kaarten veranderen samen".
3. **Soort bepalen.** Een gebied is *kalibratie* als het uit vloeiende 16-bit cellen
   bestaat (in beide bytevolgordes gecontroleerd), anders een *patch* (schakelaar,
   code, onverklaarde bytes).
4. **Regel per cel.** Voor kalibratiecellen wordt de exacte afbeelding
   origineel → tune bewaard, plus een overdrachtsregel: `ratio` (verhouding) of
   `delta` (verschil). Welke van de twee wordt gekozen door telkens één paar weg te
   laten en te kijken welke regel dat paar het best voorspelt. Grenzen komen uit de
   waargenomen tunewaarden.
5. **Patches** worden alleen letterlijk toegepast op identieke invoerbytes.

Daarnaast worden per softwareversie bewaard:

- de **exacte wijzigingen van elk bekend paar**, met 24 bytes context ervoor en erna,
  zodat een kaart teruggevonden kan worden als hij verschoven is;
- een **vingerafdruk**: 4 bytes op 1.024 gelijk verdeelde plekken (vergelijkbaar met
  het matchpercentage van WinOLS);
- **64 ankers**: informatieve stukjes van 16 bytes, om verwante bestanden te vinden
  ook als alles verschoven is;
- **wijzigingszones**: gebieden die andere versies veranderen, om gemengde of al
  bewerkte invoer te herkennen.

### 4.3 Kaartkennis (`maps.py`, `consensus.py`)

- Uit projecten met een kaartpakket wordt per gewijzigde kaart een record bewaard:
  de originele en getunede kaartbytes en de bytes van de **assen** (toerental, last,
  druk) met hun plek ten opzichte van de kaart. In andere software blijven de assen
  vaak gelijk terwijl de waarden verschillen; zo wordt de kaart daar teruggevonden.
- Ook zonder kaartpakket worden tabellen herkend aan hun eigen opbouw
  (Bosch-kop: afmetingen, twee stijgende assen, dan de cellen).

### 4.4 Pakket bouwen (`package.py`)

Alles wat geleerd is gaat in een **pakket** (`.olstune`, een zip):

- `manifest.json`: pakket-id, instellingen, families, softwareversies met hun
  identiteitsnummers, grootte en statistiek, en de SHA-256 van elk variantbestand;
- `variants/<id>.json`: per softwareversie de geleerde profielen, de exacte
  wijzigingen van elk bekend paar en de wijzigingszones.

De app leest het manifest, kiest de softwareversie op nummers en grootte en laadt
alleen dat ene variantbestand. Er is altijd één actief pakket; oudere blijven
bewaard om terug te kunnen. Tijdens het inlezen wordt regelmatig een tussenpakket
uitgebracht, zodat wat al gelezen is meteen bruikbaar is.

### 4.5 Oefenen (`practice.py`)

Dit is het deel dat nu elke nacht draait. De bibliotheek test zichzelf:

1. Neem één echt voorbeeld (origineel + echte tune).
2. **Verberg** dat voorbeeld, zijn hele project, de dubbelen en alles wat ermee
   verbonden is via hetzelfde origineel of dezelfde tune.
3. Tune het origineel met de rest van de bibliotheek, via de gewone overdracht (§ 7).
4. Vergelijk de uitkomst byte voor byte met de echte tune.

Per voorbeeld wordt vastgelegd:

- **celscore**: hoeveel cellen die de echte tune verandert zijn gereproduceerd
  (gelijk, of binnen 0,5 % door afronding), en hoeveel cellen wij veranderden die de
  echte tune niet aanraakt;
- **plaatsingsscore**: zijn de juiste *plekken* veranderd, los van de waarden.

Samengevat per ECU-familie en tuningsoort levert dat:

- aantallen oefentests en gemiddelde celscore, ook apart voor de gekozen tuning;
- plaatsing telt alleen mee als de celscore minimaal 99% is, of als zowel
  plaatsingsprecisie, volledigheid als richting minimaal 90% zijn;
- een **geleerde ondergrens** per familie als de beschikbare resultaten die
  ondersteunen: minstens 95% voldoende plaatsing vanaf die gelijkenis, met
  minstens vijf resultaten. Gelijke gelijkenis telt altijd samen.

Per profiel kan de ondergrens verder omhoog. Elk origineel telt daarbij
eenmaal, met de minst gunstige plaatsing van zijn versies. Vanaf de gekozen
grens moeten minstens vijf verschillende originelen overblijven en moet bij
minstens 95% de plaatsing voldoen. De hoogste van de ingestelde grens, de
familiegrens en de profielgrens geldt bij het zoeken naar een passend voorbeeld.

`evaluate-matching` vermeldt hoeveel originelen een tweede referentie uit
dezelfde familie hebben. Zonder zulke referenties kan de test geen uitspraak
doen over de herkenning van nieuwe varianten in die familie.

Alleen resultaten van de huidige pakketversie worden samengevat. Een celscore
staat een kleine afwijking toe en is geen bewijs dat een tune op een echte auto
werkt. Een klein aantal tests geeft beperkte zekerheid; geen geleerde grens
betekent niet dat de overdracht veilig is. Oefenen maakt geen nieuwe tunes: het
meet overdrachten naar verborgen voorbeelden en helpt grenzen bepalen. Het tempo
is ± 4.300 tests per uur.

**Aantal processen.** De learner kiest zelf: hoogstens de helft van de
processordraden min één (7 op deze pc), en niet meer dan in het geheugen past
(10 GB per proces, 16 GB vrijhouden, 6 GB marge op wat nu vrij is). Meer vragen
dan dat heeft geen effect.

### 4.6 Besturing van de learner (`background.py`)

- Starten: los van de app, zodat de app sluiten hem niet stopt.
- Stoppen: een bestand `library.stop` in de bibliotheek. Lopende werkprocessen maken
  hun werk af, er blijft niets half vastgelegd.
- `library.resume` zou het leren bij de volgende app-start hervatten; dat wordt niet
  gebruikt, de gebruiker zegt zelf wanneer er geleerd wordt.

---

## 5. De app starten

1. `START OLS TUNER.cmd` start de huidige build.
2. De webserver is binnen enkele seconden bereikbaar.
3. Het actieve pakket wordt geladen (manifest en vingerafdrukken) en de indexen voor
   herkenning worden klaargezet. Dat duurt 1–2 minuten.
4. Drie rekenhulpen laden elk hetzelfde pakket. In het logboek staat dan
   "Rekenhulpen klaar".
5. Daarna pas worden nieuwe damos ingelezen.

Vraagt iemand in die 1–2 minuten iets aan de webpagina, dan antwoordt de server met
"bibliotheek wordt nog geladen" en de pagina probeert het zelf elke 4 seconden opnieuw.

---

## 6. Een bestand openen: herkennen

### 6.1 Is het een bruikbaar bestand? (`identity.py`, `other_unit.py`)

De bytes worden beoordeeld: leeg, versleuteld (hoge entropie), een projectbestand of
een echt ECU-beeld. Bestandsnamen worden nooit vertrouwd voor de identiteit. Is de ECU
niet te herkennen, dan wordt gekeken of het een andere regeleenheid is (airbag, radio,
parkeerhulp) en dat wordt dan gezegd.

### 6.2 Trappen van herkenning

| Trap | Bewijs | Module |
|---|---|---|
| 1. Exact | Het bestand is byte voor byte het origineel van een bibliotheekproject | `exact.py` |
| 2. Softwareversie | Grootte klopt en de hardware-/softwarenummers staan letterlijk in het bestand | `generate.py`, `identity.py` |
| 3. Gelijkenis | Vingerafdruk en ankers lijken op een bibliotheekorigineel | `transfer.py` |
| 4. Damos | De softwarestempel van een damos staat in het bestand | `damos.py` |

Nummers tellen alleen als ze als heel getal in het bestand staan en specifiek genoeg
zijn. Telrijen (`0123456789`) en algemene familienamen tellen niet.

### 6.3 Herkenningsdatabase (`identdb.py`)

`herkenning.sqlite3` bevat elk hardware- en softwarenummer dat ooit in een echt
bestand is gezien, met merk, voertuig, ECU en beschikbare tunings. Een nummer is
*geverifieerd* als het letterlijk in het beeld stond waarmee het is ingelezen;
anders blijft het "ongeverifieerd".

### 6.4 Is het bestand al getuned?

Voor elk kandidaat-voorbeeld wordt gekeken of de getunede waarden al in het bestand
staan (helemaal, gedeeltelijk of "op weg ernaartoe"). Om vals alarm te voorkomen
geldt: staan dezelfde bytes ook in minstens twee andere fabrieksoriginelen van andere
projecten, dan zijn het gewoon fabriekswaarden van verwante software. Checksum- en
handtekeningvelden tellen nooit als bewijs van een tune.

---

## 7. Een tune maken

`generate.py` probeert in deze volgorde:

### 7.1 Bekend paar

Komt het bestand in elke byte die de tune verandert overeen met een voorbeeld-origineel,
dan krijgt het precies de wijzigingen van dat voorbeeld. Identiek origineel geeft
identieke tune. Status: **VERIFIED 100 %**.

### 7.2 Geleerde softwareversie

Past het bestand bij een softwareversie uit het pakket (grootte en nummers), dan
worden de geleerde gebieden toegepast: patches alleen op identieke bytes,
kalibratiecellen via hun regel en binnen de waargenomen grenzen.

### 7.3 Overzetten van een verwant origineel (`transfer.py`)

Is er geen exacte softwareversie, dan worden de meest gelijkende originelen gezocht:

1. **Voorselectie**: voor alle originelen in het pakket (± 140.000, een halve seconde)
   het aandeel ankers dat ergens in het bestand voorkomt.
2. **Volledige vergelijking** van de beste kandidaten met de vingerafdruk. Woorden uit
   voertuig, ECU en projectnaam beslissen bij gelijke stand. Uitlezingen in een andere
   vorm (andere grootte) mogen meedoen als de groottes bij elkaar passen.
3. Onder kandidaten die even gelijk zijn komt degene eerst waarvan de kaartwaarden het
   dichtst bij dit bestand liggen.

Elke wijziging van de donortune wordt daarna in het bestand geplaatst:

| Situatie | Wat er gebeurt |
|---|---|
| Zelfde plek, zelfde originele bytes | Donorbytes kopiëren |
| Zelfde originele bytes, andere plek | Kopiëren op de verschoven plek, gevonden via de context eromheen |
| Zelfde plek of anker, andere waarden | Per cel omrekenen met de verhouding van de donor (16-bit) |
| Kaart binnen zijn blok verschoven | Stukjes van 8 bytes rond de wijziging "stemmen" op een verschuiving; alleen bij één duidelijke winnaar |
| Via byte-ankers niet te plaatsen | Kaart zoeken via zijn assen (§ 4.3) |
| Niet gevonden | Gemeld als ontbrekend |

Bijzondere gevallen:

- Zette de donor alle cellen op **één vaste waarde** (bijvoorbeeld ontsteking op −15°),
  dan is dat een instelling en geen verhouding: dezelfde waarde komt hier.
- **Checksum- en handtekeningvelden** worden niet overgezet en niet als ontbrekend geteld.
- Bij omrekenen moet elke cel binnen de tolerantie van de donorwaarden liggen
  (`VALUE_TOLERANCE` 0,6), anders wordt de kaart niet geschreven.

**Tweede mening.** Er worden meerdere donors geprobeerd (tot 8, bij tegenvallen 24).
De gekozen overdracht wordt vergeleken met die van andere donors: veranderen ze
dezelfde cellen in dezelfde richting? Twee overdrachten die in feite dezelfde tune
zijn (hetzelfde project twee keer opgeslagen) tellen niet als tweede mening.

**Grenzen.** Standaard is minstens 70 % gelijkenis nodig en moet 100 % van de
wijzigingen geplaatst zijn. Voor families waar geoefend is geldt de geleerde
ondergrens uit § 4.5.

### 7.4 Combinaties (`compose.py`)

Bestaat er geen voorbeeld van een combinatie (bijvoorbeeld Stage 1 + Vmax), dan wordt
elk deel apart gemaakt uit dezelfde invoer en samengevoegd. Willen twee delen een
andere waarde voor dezelfde cel, dan kan het niet; er wordt niets gemiddeld.
Eén uitzondering: bij hoogstens 32 botsende cellen wint de losse Pop & Bang-tune.

### 7.5 Erbij zetten op een bestaande tune (`on_top.py`)

Zit er al een tune in het bestand, dan kan een tuning erbij:

1. Zoek het fabrieksbestand in de bibliotheek: zelfde grootte, hoogstens 3 % andere bytes.
2. Maak de gevraagde tuning op dat fabrieksbestand. Dat moet een bewezen tuning zijn,
   nooit een TEST.
3. Zet alleen die wijzigingen in het getunede bestand, en alleen als de bestaande tune
   de kaarten van de nieuwe tuning met rust liet.

### 7.6 Sterker of zachter (`strength.py`)

Pops kunnen in stappen van 15 % zachter of harder (25 % tot 200 %):

    nieuw = fabriek + factor × (tune − fabriek)

Alleen cellen in vloeiende tabellen worden geschaald. Losse waarden, schakelaars en
code blijven exact zoals in de echte tune; begrenzers bewegen dus nooit mee.

---

## 8. Wat de keuzelijst laat zien (`choices.py`)

### 8.1 Alleen wat lukt

Bij het openen wordt elke kandidaat-tuning echt gemaakt. Alleen wat gelukt is komt
in de lijst, en het resultaat wordt bewaard, zodat kiezen daarna direct gaat.
De rekenhulpen maken meerdere keuzes tegelijk. Uitkomsten worden ook op schijf
onthouden (`result_cache.py`): hetzelfde bestand opnieuw openen geeft meteen dezelfde
antwoorden zolang bibliotheek, code, checksumregels, A2L-index en instellingen
gelijk zijn. Na een nieuwe indexering worden oude afwijzingen opnieuw beoordeeld.

### 8.2 Volgorde

Stage 1 eerst, dan de bewezen tunings, dan elke aparte versie van dit exacte origineel,
als laatste wat alleen als TEST kan. Achter elke keuze staat de match.

### 8.3 Vaste regels

- Pop & Bang wordt nooit samen met Vmax aangeboden; Vmax alleen bij een stage.
- Pops of Burble op een diesel bestaat niet ("Popcorn" is een gewijzigde
  toerenbegrenzer en wordt niet aangeboden).
- Bij een versnellingsbakbestand (DSG, ZF) worden alleen baktunes getoond.
- Is het bestand al getuned, dan wordt dat gemeld en wordt geen TEST gemaakt.

### 8.4 Pops en Burble met damos (`pops_damos.py`)

Echte pops-tunes doen vaak meer dan pops: toerenbegrenzer omhoog, Vmax open,
katalysatordiagnose uit. Is de damos van de eigen software bekend, dan worden die
kaarten op naam herkend en op fabriekswaarde gelaten: een pops-bestand is dan alleen
pops. **Burble** is dezelfde pops, maar geen ontstekingshoek later dan −15° waar de
pops hem later zette. Burble wordt alleen aangeboden als hij aantoonbaar werkt
(damos, of een burble-versie van dezelfde software).

### 8.5 Kant-en-klaar (`ready_made.py`)

Tussen het gebruik door maakt de app vooraf Stage 1 + Vmax, Pop & Bang en Burble voor
elke ECU-software in de bibliotheek, daarna de rest die kan. Alleen bewezen tunes
worden bewaard. Het pauzeert als de app of pagina in de laatste 3 minuten is gebruikt
en houdt de stand bij in `kant-en-klaar\overzicht.csv`.

---

## 9. Zekerheid en TEST

### 9.1 Statussen

| Status | Betekenis |
|---|---|
| VERIFIED 100 % | De tune komt van precies deze software en landde op identieke bytes |
| PARTIAL | Overgezet van verwante software; de match staat erbij |
| UNVERIFIED | Niet bewezen voor dit bestand |
| INCOMPATIBLE | Past niet |

Een match van 97 % wordt nooit als 100 % getoond.

### 9.2 TEST (`strength.py`)

Kan de bibliotheek een gevraagde tuning niet bewijzen, dan mag een TEST: een bredere
zoektocht naar een voorbeeld (gelijkenis vanaf 30 %, minstens 90 % van de wijzigingen
geplaatst). Het bestand heet dan altijd TEST en moet eerst op de auto worden gecontroleerd.
Stage 2 wordt nooit gemaakt door Stage 1 verder op te hogen: in 22.800 kaarten die
beide veranderen gaat Stage 2 maar in 29 % verder dan Stage 1.

### 9.3 Damos-TEST (`damos_test.py`)

Voor software waarvan de bibliotheek geen tune heeft, maar wel een damos:

- zoek tunes van *andere* software waarvan de damos minstens de helft van de
  kaartnamen deelt (zelfde ECU-type), minstens 2 donors;
- neem alleen kaarten die de meeste van die tunes veranderen;
- zet de wijziging over in natuurkundige eenheden: als verhouding voor positieve
  grootheden, als verschil voor bijvoorbeeld ontstekingshoeken; bij andere aspunten
  wordt de wijziging afgelezen op die punten (bilineair, nooit buiten de randen);
- het resultaat blijft binnen de damos-grenzen en het celtype.

### 9.4 Kaartvoorstel (`consensus.py`)

Zonder gelijkend origineel kan het programma een *voorstel* maken: kaarten waar
minstens 4 onafhankelijke originelen via hun assen naar dezelfde plek wijzen, in
dezelfde richting. Dat wordt een CSV om in WinOLS te bekijken, nooit een flashbestand.

---

## 10. Wat nooit gebeurt

- Emissietunes (EGR, DPF, AdBlue, OPF, kat, EVAP) en foutcodeverwijdering worden niet
  aangeboden, niet als TEST gemaakt en niet uit losse voorbeelden geleerd.
- Kaarten voor emissiesystemen, diagnose, toeren- en snelheidsbegrenzers,
  startonderbreker en checksums worden door de damos-TEST nooit aangeraakt.
- Geen wijziging van de toerenbegrenzer (hardcut, Nmax, "Popcorn").
- Geen TEST bovenop een getuned bestand.
- Het programma verzint geen bytes: elke geschreven byte is een donorbyte op identieke
  originele bytes, of een donorverhouding toegepast op de waarde van dit bestand.
- Bronbestanden, damos en geüploade bestanden worden alleen gelezen.

---

## 11. Checksums (`checksums.py`, `me7_checksums.py`)

Een getuned bestand wordt door de flashtool geschreven. Een verkeerde checksum kan de
ECU laten weigeren, dus het programma controleert wat het kan:

- **ME7 multipoint**: tabel met records van 16 bytes (begin, eind, som, inverse).
- **MED17/EDC17**: blokken met een kop van tot 8 checksumstructuren (CRC32 of ADD32).

Voor **ME7** wordt de volledige checksumset zelf gecorrigeerd (ROMSYS, hoofd-CRC's,
programmapagina's, achtergrondsommen, multipoint), maar alleen als het origineel
volledig klopt en de tune de indeling gelijk liet. Gemeten: 304 van 307 tunes
byte-gelijk aan WinOLS. De RSA-handtekening wordt alleen gecontroleerd; een tune die
hem breekt wordt geweigerd, er wordt nooit opnieuw ondertekend.

Voor andere ECU's geldt een **checksumcontract** per familie: de gebruiker legt vast
dat de flashtool (Autotuner) de checksum van dat ECU-type corrigeert. Het programma
zegt welke gebieden de tune breekt en beweert nooit dat een bestand veilig is.
Bevestiging bewaart de gekozen versie en instellingen. De achtergrondtaak
wacht op een bevestiging en kan een ingetrokken regel niet zelf herstellen.

---

## 12. Het bestand wegschrijven (`export.py`)

- De bestandsnaam bevat tuning, sterkte, TEST, versie en het begin van de hash.
- Schrijven gebeurt atomair: eerst een tijdelijk bestand, dan verplaatsen. Een
  bestaand bestand wordt nooit overschreven en er blijft geen half bestand achter.
- Daarna worden beide bestanden opnieuw van schijf gelezen en vergeleken, als
  onafhankelijke controle.
- Er komt een rapport bij: herkenning, match, gebruikte voorbeeld, geplaatste
  wijzigingen, damos-kaartnamen en de checksumstatus.
- Ook bij een herhaalde download controleert de webapp het origineel, de BIN,
  het bijbehorende rapport, de pakketversie en de actuele checksumregel.
  Een afwijking blokkeert de download. De bestaande bestanden blijven staan.

---

## 13. Terugkoppeling van de auto (`audit.py`)

- **Nieuwe versie**: rijdt versie 1 niet goed, dan maakt "nieuwe versie" de tune uit
  een ander voorbeeld; bron en tune van de vorige versie worden vermeden.
- **Afgekeurd** (`afgekeurd.json`): voorbeelden die op een auto of in een controle
  faalden worden nooit meer gebruikt.
- **Bewezen**: een tune die goed reed wordt voor dat bestand voortaan als eerste gebruikt.
- **Vulfout-controle** (`fill_overrun`): vindt voorbeelden waarin een tuner een blok
  met één waarde vulde dat doorloopt over cellen die niet bij de kaart horen. Dat
  was de oorzaak van een BMW G20-tune die niet reed.

---

## 14. De webpagina (`web.py`)

- De server luistert alleen op de pc zelf (127.0.0.1) en op het Tailscale-adres
  (100.64.0.0/10). Elk ander clientadres wordt geweigerd.
- Al het werk gebeurt op de server-pc; het andere apparaat uploadt een origineel
  (maximaal 32 MB) en downloadt de getunede BIN. Niets van de bibliotheek verlaat de pc.
- De pagina kan hetzelfde als het hoofdscherm: herkennen, tunen (met versies en
  pops-sterkte), checksum vastleggen en controleren, uitleg over de referenties,
  een kaartvoorstel en het rapport.

---

## 15. Logboeken en veiligheid van gegevens

| Bestand | Inhoud |
|---|---|
| `app.log` | Wat de gebruiker deed en waarom iets geweigerd werd |
| `crash.log` | Echte crashes; een nette afsluiting schrijft een eigen regel |
| `library_status.json` | Stand van de learner |
| `library_worker.log` | Logboek van de learner |
| `practice_stats.json` | Oefenresultaten per ECU-familie |

De diagnosebundel bevat logboeken en *aantallen*, geen pakketten, voorbeelden of
bytes uit klantbestanden.

---

## 16. Grenzen van het programma

- Het kan alleen tunen waar een echt voorbeeld (of een damos met verwante tunes) voor
  is. Voor software zonder voorbeeld blijft het TEST of "niet mogelijk".
- Een goede match bewijst dat de wijzigingen op de juiste plek staan, niet dat de
  tuner van het voorbeeld goed werk leverde. Daarom bestaan de afkeurlijst en de
  terugkoppeling van de auto.
- De checksum wordt alleen voor ME7 volledig zelf gecorrigeerd; voor de rest rekent
  het programma op de flashtool.

### DTC-analyse (alleen lezen)

Met **DTC-analyse…** kies je ook zonder tuningvoorbeeld een BIN. De app zoekt
naar tekst die op een OBD-foutcode lijkt en naar diagnosegerelateerde namen in
een lokaal geïndexeerde A2L waarvan de softwarestempel bij het bestand past.
Een tekstcode of A2L-naam is slechts een aanknopingspunt: geen bewijs voor een
DTC-tabel, een actieve storing, een correcte betekenis of een veilige wijziging.
Er wordt geen binaire DTC-tabel afgeleid, niets aan de BIN gewijzigd en geen
DTC uitgeschakeld. Geen resultaat betekent niet dat er geen tabel bestaat.
Controleer de A2L-overeenkomst en locaties onafhankelijk in WinOLS. De analyse
haalt geen bestanden of gegevens van internet op.

Een extra A2L-map kies je op de server-pc via **Bibliotheek → Instellingen →
Extra map met A2L/DAMOS → Kies… → Opslaan**. De map wordt naast de bestaande
A2L-bronnen op de achtergrond geïndexeerd; de app en webserver delen die index.
A2L-bestanden in ZIP worden ook gelezen, gesloten `.dam`- en `.kp`-bestanden
niet. In de browser staat DTC-analyse in een eigen onderdeel met een eigen
resultatentabel, los van de tuningkeuzes; de map kies je op de server-pc.
