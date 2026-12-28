# Felsökning

## Integrationen syns inte under Lägg till integration

Kontrollera att katalogen är exakt:

```text
<HA config>/custom_components/smhi_weather_context/
```

och att den innehåller minst `manifest.json` och `__init__.py`. Starta om Home Assistant efter filkopiering. Sök i loggen efter `smhi_weather_context`.

Följ [installationsguiden](../README.md#installation) för din version. Från Home Assistant 2026.11 lägger du till länken i Marketplace. För 2026.9 och 2026.10 använder du HACS. Vid manuell installation ska du packa upp `smhi_weather_context.zip` från den valda utgåvan direkt i katalogen ovan. En extra underkatalog gör att Home Assistant inte hittar manifestet.

## Config flow kan inte ansluta

Kontrollera att Home Assistant kan nå följande över HTTPS/443:

```text
opendata-download-metobs.smhi.se
opendata-download-metanalys.smhi.se
```

Integrationen följer inte HTTP-downgrade eller cross-host redirects. Proxy, DNS-filter eller TLS-inspektion kan därför orsaka anslutningsfel även om en webbsida går att öppna i en annan klient.

För PTHBV krävs gzip. Klienten skickar `Accept-Encoding: gzip`; en mellanproxy som tar bort eller ändrar headern kan ge HTTP 406.

## Platsen ligger utanför täckningen

PTHBV config flow gör ett begränsat täckningsprov. Kontrollera koordinatordning och tecken:

- latitud anges som latitud i UI;
- longitud anges som longitud i UI;
- PTHBV-klienten skickar internt `longitud,latitud`;
- svenska koordinater ska normalt ligga inom PTHBV:s täckning.

Ändra inte URL eller endpoint manuellt. Om bara MetObs önskas kan klimatperspektivet avaktiveras.

## Ingen kompatibel station hittas

En temperaturstation måste vara aktiv, tillhöra core-urvalet, ha metadatahistorik som når valt äldsta år och stödja både `latest-day` och `corrected-archive`. En vindstation måste dessutom vara gemensam för parametrarna 3, 4 och 21.

Prova att:

1. minska det längsta valda jämförelseintervallet;
2. kontrollera att koordinaten verkligen är i Sverige;
3. försöka igen senare vid SMHI-fel;
4. dokumentera felet med redigerad diagnostics om problemet kvarstår.

Integrationen visar kompatibla stationer i avståndsordning. Även en station med lång historik kan ha luckor för de timmar eller år du vill jämföra.

## Historiska entities är unavailable efter installation

Den första corrected archive- och PTHBV-hämtningen är betydligt större än aktuella observationer. Vänta på coordinatorns nästa lyckade uppdatering och kontrollera den diagnostiska entityn **Senaste uppdatering av historiska data**.

Vanliga metodorsaker:

- färre än 75 procent giltiga timslotar;
- färre än sju giltiga årsmedel;
- färre än 24 PTHBV-år för klimatnormal;
- exakt motsvarande lokal timme saknas;
- vald jämförelsedag är 29 februari;
- corrected archive har en lucka eller stationen har flyttats.

Integrationen ersätter inte saknad data med noll eller närliggande tid.

## Klimatnormalen är unavailable den 29 februari

Det är förväntat. Normalperioden 1991–2020 har bara åtta verkliga 29 februari, medan miniminivån är 24. Ingen ersättningsdag används.

## Värdet verkar en timme fel vid sommar-/vintertid

Metoden jämför fysiska UTC-timmar med lokal kalenderrepresentation i `Europe/Stockholm`.

- Vårdygnet har 23 fysiska timmar och saknar en lokal timme.
- Höstdygnet har 25 timmar och två separata 02:00 med olika `fold`.

Kontrollera observationens timestamp och om det gäller första eller andra upprepade timmen. Rapportera inte ett fel utifrån lokal texttid ensam.

## Färskhetsindikatorn är av

**SMHI-data är aktuella** omfattar alla efterfrågade källor. Indikatorn är av under den första inläsningen av historik, om en källa saknas, om någon observation är äldre än två timmar eller om en gammal reservkopia behövs. När timjämförelserna byter datum efter kl. 01 kan du se föregående timmes värde med sin ursprungliga tid tills nästa värde är klart. Vid komplett underlag förblir indikatorn på. Ett tillfälligt nätfel hos SMHI kan påverka en enda vindparameter eller enbart klimatunderlaget.

Läs `data_quality`, `observation_time` och `last_source_update` för den berörda sensorn. För jämförelser med dagens medel visar `current_observation_time` den senaste observation som ingår i beräkningen. Diagnostiken redovisar varje källas status separat.

## Vindriktningen saknar gradtal

När SMHI rapporterar 0° är vinden stilla eller växlande. Textsensorn visar då `calm_or_variable` och sensorn i grader blir tillfälligt otillgänglig. Nordlig vind har värdet 360°.

## Långtidsstatistik efter uppgradering

Home Assistant kan visa `mean_type_changed` under **Utvecklarverktyg → Statistik** när en äldre serie för vindriktning har aritmetiska medelvärden. Sådana medelvärden går inte att räkna om till cirkulära medelvärden utan de ursprungliga observationerna. Home Assistant behåller serien och pausar nya långtidsmedel för den sensorn. Aktuellt gradtal och vanlig tillståndshistorik fortsätter fungera. Säkerhetskopiera historiken innan du överväger några ändringar. Att ta bort gammal statistik innebär att den försvinner.

Äldre temperaturavvikelser i °F kan ha fått ett felaktigt tillägg på 32 grader. Nya värden använder temperaturskillnader. Uppdateringen skriver inte om tidigare mätvärden. Se över automationsgränser där du har kompenserat för tillägget.

## Repair för otillgänglig station

Integrationen byter inte station automatiskt.

1. Öppna **Inställningar → System → Reparationer** och läs vilket stationsslag som berörs.
2. Gå till **Inställningar → Enheter och tjänster → SMHI Väderperspektiv**.
3. Välj **Konfigurera om**.
4. Granska och bekräfta en kompatibel temperatur- eller vindstation.

Varningen försvinner när stationen godkänns igen, när du byter station eller stänger av datatypen och när platsen tas bort. Ett tillfälligt anslutningsfel skapar inget nytt stationsärende.

## Inställningarna kräver ett nytt stationsval

Välj minst en datatyp och ett jämförelseår. Om temperatur eller vind saknar en vald station, eller om en befintlig station saknar tillräcklig historik för en längre jämförelse, öppna platsens meny och välj **Konfigurera om**. Granska år och stationer innan du bekräftar. Du kan också behålla det kortare intervallet.

Nederbörd kräver klimatperspektiv eftersom båda kommer från PTHBV.

## Cacheproblem

Checksummefel, okänd cacheversion eller trasig JSON gör att posten ignoreras och hämtas om. Radera inte `.storage` som första åtgärd.

Säkra steg:

1. Ladda om config entryn.
2. Kontrollera nätverksåtkomst och logg.
3. Starta om Home Assistant om en reload inte räcker.
4. Ta bort och lägg till entryn via UI endast om omkonfiguration inte löser problemet och du accepterar att entryns privata cache tas bort.

Rå radering i `.storage` kan skada andra Home Assistant-data och stöds inte.

## Delvis källfel

MetObs och PTHBV ska kunna fallera oberoende. Ett PTHBV-fel ska inte slå ut fungerande aktuell MetObs. På motsvarande sätt kan en vindparameter saknas medan temperatur fortfarande fungerar.

Detta beteende är verifierat både offline och live. När PTHBV-nederbörd returnerade HTTP 503 förblev config entryn `loaded` och fungerande MetObs-entities fortsatte uppdateras; endast den berörda historikkällan markerades otillgänglig.

## Samla säkert felsökningsunderlag

1. Hämta integrationens diagnostics från Home Assistant.
2. Kontrollera att title och location är `**REDACTED**`.
3. Granska ändå stations-ID och tider innan filen delas.
4. Kopiera endast relevanta loggrader för `smhi_weather_context`.
5. Dela inte full PTHBV-URL, koordinater, cachefiler, backup eller credentials.

Bra felrapport innehåller Home Assistant-version, integrationsversion, aktiverade produkter, ungefärlig region, feltyp, tidpunkt och minsta reproduktion.

## Efter uppdatering

Behåll dina befintliga platser när du [uppdaterar integrationen](../README.md#updating-and-removing). Om något slutar fungera kan du kontrollera följande.

1. Kontrollera att Home Assistant har laddat den avsedda versionen. Starta om efter en manuell filuppdatering.
2. Kontrollera att platser, inställningar och entitets-ID:n finns kvar. Läs loggarna och kontrollera att en aktuell sensor uppdateras.
3. Ge historiken tid att laddas. Kontrollera ett jämförelsevärde och en befintlig automation som använder sensorerna.
4. Vid manuell installation ska komponentkatalogen bara innehålla den nya versionens filer och eventuell cache från Python. Gamla filer kan ligga kvar om du packat upp ZIP-filen ovanpå en äldre version.
5. Om uppdateringen misslyckas, spara redigerade feluppgifter och återställ säkerhetskopian.
