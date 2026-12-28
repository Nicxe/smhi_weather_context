# Testning och verifieringsgrindar

Kör de lokala kontrollerna för varje kandidat. Prova därefter installation och uppgradering i en separat utvecklingsmiljö och verifiera beteendet i HAdev. Bedöm [GitHub Actions](https://github.com/Nicxe/smhi_weather_context/actions) för exakt den ändring som ska granskas. Anteckna Core-version, paketversion och vilken kod som kördes för varje prov.

## Testlager

### Rena enhetstester

- URL-, redirect-, timeout-, retry- och storleksbeteende.
- MetObs stationsmetadata, kvalitetsfilter och CSV-parser.
- PTHBV URL-kontrakt, schema och kalenderdatum.
- DST, skottdag, täckning, flerårsmedel, midrank och cirkulär riktning.
- Cacheversion, checksumma, symlinkskydd, atomisk skrivning och entry-isolering.
- Diagnostics positive allowlist och redigering.

### Home Assistant-komponenttester

- Setup/migration, config flow, coordinator, entities och Repairs täcks av komponenttester.
- Success, errors, dubblett, confirm, options, reconfigure, first refresh, unload, reload, removal, partial failure, stale och cache fallback täcks.
- Entity unique IDs, units, device classes, disabled-by-default, provenance-attribut och availability har explicita assertions.
- Kontrollera att reparationsärenden skapas och rensas, att översättningsplatshållarna matchar och att Home Assistant kan läsa både svenska och engelska texter.

### Livekontrakt

Ordinarie pytest ska vara helt offline. Begränsade SMHI-prober körs separat för att upptäcka upstream-schemaförändringar. De får inte skriva om fixtures automatiskt.

### Home Assistant runtime

Prova både installation av det byggda paketet och vanlig drift. Kontrollera vilken kod Home Assistant faktiskt laddade efter omstart. Redovisa resultatet separat från filjämförelsen.

## Reproducerbar lokal miljö

Använd Python 3.14.2 eller senare i 3.14-serien och en ny virtuell miljö för varje rad. Blanda aldrig de två testpaketen. Varje kravfil anger även `pytest-cov` och den version av `habluetooth` som respektive Core använder för sina testfixturer.

| Core | Syfte | Kravfil |
|---|---|---|
| 2026.9.0 | Lägsta version, med `pytest-homeassistant-custom-component` | `requirements-test-min.txt` |
| 2026.12.2 | Samma version som HAdev vid kontrollen 2026-12-25 | `requirements-test-hadev.txt` |
| 2026.12.3 | Stabil version vid kontrollen 2026-12-25 samt typkontroll | `requirements-test.txt` |

Kör följande för varje rad med motsvarande kravfil i en tom miljö. Kör sedan testerna och båda täckningskontrollerna nedan. Exemplet visar miljön för typkontroll.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install \
  -r requirements-test.txt \
  ruff==0.15.4 \
  mypy==1.19.1
python -m pip check
python -c "from importlib.metadata import version; print(version('homeassistant'))"
```

På Core 2026.12 kontrollerar testerna att Home Assistants omdirigering från `orjson` till `meteorjson` är aktiv. Uppdatera kravfil och versionsnummer i `.github/workflows/tests.yml` tillsammans vid versionsbyten. Den gemensamma kontrollen `Home Assistant tests and coverage` kräver godkänt resultat från alla tre miljöerna.

`tests/test_swedish_days.py` följer temperatur och vind genom Home Assistants entiteter från kvällen före den 1 januari respektive den 1 juli till nästa kväll. Testerna använder simulerad tid och lokala SMHI-svar. Arkivtesterna täcker också 23 och 25 timmar samt skottdag. Testerna för återhämtning provar försenade årsserier.

Vid midnatt kontrolleras att exakt 17 av 35 värden saknas innan en hel timme har gått. Vid datumbytet för timjämförelserna efter kl. 01 registrerar testet varje tillståndsändring för temperatur och vind för 1, 3 och 10 år samt färskhetsindikatorn. Fördröjda arkivsvar ska ge en direkt övergång med rätt tidsattribut. Ett separat fall låter vindarkivet svara med HTTP 503 först när temperaturen har uppdaterats och kontrollerar sedan återhämtningen.

`tests/test_sensor_contract.py` provar °C, °F, tidsattribut och en automation som använder ett befintligt entitets-ID efter omladdning. `tests/test_statistics_upgrade.py` skapar äldre mätserier i en isolerad SQLite-databas och kör Home Assistants statistikjobb före och efter bytet av sensorklass. Provet täcker både bevarade serier och Home Assistants skydd mot blandade medelvärden för vindriktning. `tests/test_wind_states.py` kontrollerar vindstilla, växlande vind, norr och bortfall av en enskild vindparameter på entitetsnivå. `tests/test_config_flow.py` och `tests/test_repairs.py` provar validering, omval, avstängning, återaktivering och borttagning.

## Lokala kommandon

Kör från repositoryroten.

### JSON

```bash
python -m json.tool hacs.json >/dev/null
python -m json.tool package.json >/dev/null
python -m json.tool custom_components/smhi_weather_context/manifest.json >/dev/null
python -m json.tool custom_components/smhi_weather_context/translations/en.json >/dev/null
python -m json.tool custom_components/smhi_weather_context/translations/sv.json >/dev/null
```

### Ruff

```bash
python -m ruff check custom_components scripts tests
python -m ruff format --check custom_components scripts tests
```

Workflowen kontrollerar `custom_components`, `scripts` och `tests`, samma scope som kommandot ovan.

### Strict typing

```bash
python -m mypy custom_components/smhi_weather_context
```

### Pytest och coverage

```bash
PYTHONDONTWRITEBYTECODE=1 python -m pytest tests \
  -p no:cacheprovider \
  --cov=custom_components.smhi_weather_context \
  --cov-branch \
  --cov-report=term-missing \
  --cov-report=json:coverage.json \
  --cov-fail-under=95
```

`--cov-fail-under=95` säkerställer global nivå. Planen kräver dessutom över 95 procent för **varje** produktionsmodul. Kör därför också:

```bash
python scripts/check_coverage.py coverage.json
```

Skriptet kräver strikt mer än 95,00 procent per Python-modul under integrationen.

### Versionshantering och reproducerbart paket

Använd samma Node.js-version som i [säkerhetskontrollen](../.github/workflows/security.yml) och npm-versionen i [package.json](../package.json).

```bash
npm ci --ignore-scripts --no-audit --no-fund
npm run verify:release:config
npm run verify:release:self-test
npm run verify:release
```

Kommandona granskar konfigurationen, testar paketeringen isolerat och bygger komponenten två gånger i tillfälliga kataloger. Kontrollera att båda byggena är byteidentiska, att källmanifestet är oförändrat och att inga paket lämnas i arbetskatalogen. Granska ZIP-filen, kontrollsumman och komponentförteckningen från samma bygge.

- `smhi_weather_context.zip` får bara innehålla komponentens körfiler i roten, översättningarna i `translations/` och ikonerna `brand/icon.png` och `brand/icon@2x.png`. Kontrollera att `__init__.py` och `manifest.json` ligger direkt i roten och att manifestet anger kandidatens version. Det ska inte finnas en extra `icon.png` i roten.
- `smhi_weather_context.zip.sha256` ska stämma med ZIP-filens SHA-256.
- `smhi_weather_context.zip.spdx.json` ska beskriva samma version och filer.

När du lägger till eller tar bort en modul, översättning eller ikon behöver du uppdatera `RUNTIME_FILES` i `scripts/build_release.py`. Testerna i `tests/test_release.py` kontrollerar bland annat saknade filer, oväntade lokala filer och ändrade kontrollsummor. För ett färdigt paket kan du köra `python3 scripts/verify_release.py --artifact-version VERSION` i katalogen med ZIP-filen och de båda tillhörande filerna. Ersätt `VERSION` med versionsnumret i det paketerade manifestet. Samma kontroll körs när releaseverktyget har byggt paketet.

En full provkörning av semantic-release kräver godkända grenar och åtkomst för att verifiera skrivrättigheter till fjärrarkivet. Använd ovanstående lokala kommandon för granskning utan publicering.

### Beroenden

```bash
npm audit --audit-level=high
```

Bedöm resultatet för samma låsfil och verktygsversioner som används i bygget.

## Hassfest, HACS och Marketplace

[Valideringsflödet](../.github/workflows/validate.yml) kör hassfest och HACS-validering med kategorin `integration`. Kontrollera vilka delkontroller som faktiskt kördes. En överhoppad kontroll ska redovisas separat. [Katalogvalidering](https://contributors.home-assistant.io/marketplace/reference/validation/) och [installation från länk](https://www.home-assistant.io/integrations/marketplace/) har olika syften.

Verifiera att `filename` och `zip_release` i [hacs.json](../hacs.json) motsvarar det publicerade paketet. En lokal ZIP-installation verifierar innehållet. För att kontrollera hämtningen behöver respektive installerare dessutom kunna läsa utgåvan från GitHub.

## Fixtureprinciper

- Fixtures ska vara små och kunna köras offline.
- Källa, hämtningstid och licens ska dokumenteras.
- Platsinformation minimeras när den inte behövs för kontraktet.
- Råa fullarkiv får inte checkas in.
- Upstream-svar får inte automatiskt ersätta golden fixtures utan granskning.
- Schemafel och providerfel ska kunna skiljas från lokal parserregression.

## Provinstallation och uppgradering

Använd två separata testprofiler utan produktionsdata. Följ [installationsguiden](../README.md#installation) för respektive metod. Anteckna vilken ZIP-fil och kontrollsumma som användes. Använd simulerade SMHI-svar i automatiska tester.

1. Prova **nyinstallation** i en tom profil. Installera kandidatens ZIP, starta Home Assistant och lägg till en plats. Kontrollera paketversion, ikon, språk, enheter och sensorer. Prova omladdning och omstart.
2. Förbered en **uppgradering från [1.0.0](https://github.com/Nicxe/smhi_weather_context/releases/tag/v1.0.0)** i den andra profilen. Installera den versionens publicerade ZIP-fil och lägg till en plats. Spara inställningar, stationsval, enhets- och entitets-ID:n, unika ID:n och ett historiskt mätvärde. Skapa en testautomation som använder en befintlig sensor.
3. Byt hela komponentkatalogen mot kandidatens innehåll med konfigurationsposten kvar. Starta om, verifiera den inlästa versionen och jämför med de sparade uppgifterna. Kontrollera historik, nya värden, eventuella statistikvarningar och att automationen fungerar. Läs loggarna efter omladdning och omstart.
4. När den aktuella utgåvan är tillgänglig för hämtning, prova samma flöden via Marketplace från Core 2026.11 och via HACS på Core 2026.9 eller 2026.10. Redovisa provade kombinationer och eventuella begränsningar.

## Liveverifiering i utvecklingsinstansen

Följande checklista ska genomföras utan rå `.storage`-redigering:

1. Bekräfta aktuell Home Assistant-version, tidszon och exakt runtimeväg.
2. Säkerhetskopiera den befintliga målkomponenten före ändringar.
3. Jämför hela komponentträdet i den lokala källkoden och HAdev före och efter synkronisering. Hantera befintliga skillnader först. Undanta bara genererade filer i `__pycache__`, `*.pyc` och `.DS_Store`.
4. Kontrollera konfiguration och starta om med Home Assistants stödda API/UI.
5. Behåll befintliga platser. Lägg vid behov till en separat testplats genom konfigurationsflödet.
6. Läs tillbaka entry, device, entities, states, units, attributes, translations och disabled-by-default.
7. Jämför temperatur, vind och minst en historisk beräkning mot samma SMHI-källsvar.
8. Prova reload, cacheåteranvändning och full restart.
9. Lägg till en andra svensk plats och avvisa en punkt utanför PTHBV-täckning.
10. Genomför kontrollerat source-failure-test i testmiljö.
11. Granska loggar före och efter återhämtning.
12. Ta bara bort de tillfälliga testplatserna. Bekräfta att andra platser och deras cache finns kvar.

Ett rimligt state-värde är inte tillräckligt bevis; källtimestamp, station, metod och beräkningsfacit måste matcha.

## Inför publicering

Granska lokala resultat, provinstallation, uppgradering, drift i HAdev och GitHub Actions var för sig. Kontrollera att tagg, grenspets och det granskade paketet hör ihop. Redovisa vilka installationsvägar som har provats och vilka som kräver tillgång till den publicerade filen. Publicering kräver ett separat uttryckligt godkännande.
