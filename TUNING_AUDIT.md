# Controle tuningroute – 20 december 2026

## Omvang en beperking

De tuningroute is gericht gecontroleerd: namen herkennen, losse voorbeelden en
WinOLS-projecten inlezen, bibliotheek en pakketten leren, kandidaten aanbieden,
een voorbeeld reproduceren of overzetten, oefenresultaten en uitvoer. Daarnaast
zijn alle Pythonbestanden in `ols_platform`, `tests` en `deployment` automatisch
gecontroleerd op syntax en een aantal fouten zoals ongedefinieerde variabelen.
Dit is geen volledige handmatige regel-voor-regel-audit van de hele codebasis en
bewijst niet dat een bestand op een echte auto werkt.

## Aangepast

- Een combinatie met Pop & Bang en Vmax wordt niet meer op voorhand verborgen.
  Hij wordt nog steeds alleen getoond als hij voor het geopende bestand gemaakt
  kan worden. Een losse Vmax blijft bewust verborgen.
- Afwijzingen worden duidelijker getoond en in het diagnoselog opgenomen.
- OFF-tunes en Nmax/codefuncties gebruiken geen algemene kaartomrekening; voor
  overdracht moeten de wijzigingen van een passend voorbeeld volledig geplaatst
  worden. De app verzint geen TEST-tune voor deze profielen.
- Wanneer verschillende losse originelen even goed bij een tune passen, wordt
  die koppeling niet gegokt; identieke kopieën zijn wel toegestaan.
- Namen die expliciet zeggen dat een emissiesysteem aan of origineel blijft,
  worden niet als OFF-tune ingedeeld.
- Oefenresultaten en gelijkenisgrenzen van een ander modelpakket worden niet op
  het actieve pakket toegepast.
- Het `train`-commando op de opdrachtregel werkt weer; gegenereerde bestanden
  krijgen standaard de gevraagde tuningsoort in de naam.

## Wat bewust niet automatisch gebeurt

- Een losse DTC OFF wordt bij losse voorbeelden niet geleerd; een expliciet
  benoemde combinatie met een OFF-tuning blijft een combinatie.
- Uit afzonderlijke OFF-voorbeelden wordt niet automatisch een combinatie
  samengesteld. Een passend voorbeeld van de combinatie zelf is nodig.
- Een overeenkomend ECU-type alleen bewijst geen overeenkomende software.
  Bij onvoldoende overeenkomst of onplaatsbare wijzigingen kan de app weigeren.
- Nmax gebruikt voorbeelden; er is geen vrije invoer van een gewenst toerental.
- Controleer de volledige tuning en checksum vóór gebruik op een auto. Een
  synthetische test of een geslaagde bestandsvergelijking bewijst geen werking
  onder rijomstandigheden of dat een tuning voor weggebruik is toegestaan.

## Nog nodig op de Windows-pc

Een nieuwe Windows-build en daarna de bibliotheek opnieuw inlezen en leren. De
GitHub-Windows-run werd eerder vóór de start geweigerd wegens een melding van
GitHub over facturering; in deze Linux-omgeving is geen Windows-EXE gebouwd.
De nieuwe wijzigingen zijn nog niet op de pc geïnstalleerd.
