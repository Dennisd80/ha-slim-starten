# Slim starten

Home Assistant-integratie die grote verbruikers (vaatwasser, wasmachine, droger) laat draaien op het moment met de laagste **effectieve** kosten: eerst eigen zon, dan een afweging met de thuisaccu, dan goedkope netstroom.

> **Versie 0.1 is een simulatie.** De integratie leest alleen. Ze roept geen enkele service aan, schakelt niets, verandert niets aan apparaten, OmniBattery of bestaande automatiseringen en stuurt geen meldingen. Een test (`tests/test_safety.py`) bewaakt dat. Je kunt haar dus naast je huidige opzet laten meedraaien en zien wat ze zou hebben gedaan.

## Wat versie 0.1 doet

- **Runs vastleggen** per apparaat: start, einde, programma en kWh per kwartier. Uit de energieteller van het apparaat zelf (bijvoorbeeld Miele), een vermogenssensor, of afgeleid uit de fase van de P1-meter (het verbruik op die fase min de basis van vlak voor de start).
- **Historie inlezen**: bij de eerste start de runs uit de recorder (tot 30 dagen, zolang de recorder die 5-minutenstatistieken bewaart), zodat er meteen een profiel is.
- **Profiel per programma**: mediaan per kwartier over de laatste runs.
- **Effectieve prijs per kwartier**, uit de Tibber-kwartierprijzen (`outlook_quarters`) en het plan van OmniBattery (`sensor.omnibattery_daily_operation_timeline`):
  - zon-overschot met volle accu: wat terugleveren oplevert (tot het einde van de saldering de netprijs, daarna de kale energieprijs);
  - zon die anders de accu in gaat: rendement × waarde van een kWh in de accu;
  - accu: waarde van een kWh in de accu, alleen als die lager is dan de netprijs;
  - net: de Tibber-prijs.
- **Simulatie**: zodra een apparaat klaargezet wordt (bijvoorbeeld de vaatwasser naar `delayedstart`), rekent de planner uit wanneer hij had willen starten en wat dat kost. Als de run echt begint, legt hij vast wat de werkelijke start kostte en wat het verschil is.

## Sensoren

| Sensor | Inhoud |
| --- | --- |
| `sensor.slim_starten_effectieve_prijs` | Effectieve prijs nu; per kwartier in het attribuut `kwartieren` |
| `sensor.<apparaat>_slim_starten_status` | inactief, klaargezet of bezig |
| `sensor.<apparaat>_slim_starten_geplande_start_simulatie` | Wanneer de planner had willen starten |
| `sensor.<apparaat>_slim_starten_verwachte_kosten` | Kosten bij die start; `nu_starten` en de opties in attributen |
| `sensor.<apparaat>_slim_starten_profiel` | kWh van het profiel, met looptijd, piek en de laatste runs |
| `sensor.<apparaat>_slim_starten_gesimuleerde_besparing` | Opgeteld verschil tussen de werkelijke start en het plan; de laatste beslissingen in `beslissingen` |
| `sensor.<apparaat>_slim_starten_beste_moment` | Goedkoopste start binnen het maximale uitstel, ook zonder klaarzetten; `besparing_als_je_wacht` t.o.v. nu starten |
| `sensor.<apparaat>_slim_starten_beoordeelde_runs` | Aantal beoordeelde runs, hoe vaak de planner een ander moment koos, gemiddeld en grootste verschil |

De entity-id's volgen de taal van Home Assistant bij het aanmaken.

**Diagnostiek:** Instellingen → Apparaten en diensten → Slim starten → ⋮ → **Diagnostiek downloaden** geeft alle beslissingen, runs, profielen en de effectieve prijs per kwartier in één bestand.

### Dashboardkaart

```yaml
type: vertical-stack
cards:
  - type: entities
    title: Slim starten (simulatie)
    entities:
      - sensor.slim_starten_effectieve_prijs
      - sensor.vaatwasser_slim_starten_status
      - sensor.vaatwasser_slim_starten_geplande_start_simulatie
      - sensor.vaatwasser_slim_starten_beoordeelde_runs
      - sensor.vaatwasser_slim_starten_gesimuleerde_besparing
  - type: markdown
    title: Vaatwasser – planner tegenover werkelijk
    content: |
      {% set d = state_attr('sensor.vaatwasser_slim_starten_gesimuleerde_besparing', 'beslissingen') or [] %}
      | Klaargezet | Planner | Werkelijk | Verschil |
      |---|---|---|---|
      {% for x in d | reverse -%}
      | {{ as_timestamp(x.klaargezet) | timestamp_custom('%d-%m %H:%M') }} | {{ (as_timestamp(x.beste_start) | timestamp_custom('%H:%M')) if x.beste_start else '–' }} | {{ (as_timestamp(x.werkelijke_start) | timestamp_custom('%H:%M')) if x.werkelijke_start else '–' }} | {{ ('€ %.2f' | format(x.verschil)) if x.verschil is not none else '–' }} |
      {% endfor %}
```

Een positief verschil betekent dat de planner goedkoper was geweest dan de werkelijke start. "Ander moment" telt alleen runs waar de planner minstens een kwartier anders én minstens een cent goedkoper had gekozen.

De planner stelt pas voor te wachten als dat meer dan 5 cent of 10 % scheelt; anders kiest hij nu starten (als dat binnen de stille uren en de deadline kan).

## Installatie

Nodig: Home Assistant 2026.8 of nieuwer.

1. HACS → ⋮ → **Aangepaste repositories** → `https://github.com/Dennisd80/ha-slim-starten`, type **Integratie**.
2. Installeer **Slim starten** en herstart Home Assistant.
3. **Instellingen → Apparaten en diensten → Integratie toevoegen → Slim starten**.

### Instellingen (voorbeeld)

| Veld | Waarde |
| --- | --- |
| Prijssensor | `sensor.<adres>_huidige_elektriciteitsprijs` (Tibber) |
| Attribuut | `outlook_quarters` |
| OmniBattery-tijdlijn | `sensor.omnibattery_daily_operation_timeline` |
| Fase L1 / L2 / L3 | `sensor.power_consumed_phase_1` / `_2` / `_3` |
| Hoofdzekering | 25 A, marge 10 % |
| Rendement accu | 0,82 (of de eigen meting) |
| Saldering tot | 2027-01-01 |

Daarna per apparaat **Apparaat toevoegen**. Kies eerst het apparaat uit Home Assistant (een Home Connect- of Miele-machine, of een slimme stekker); de velden die Slim starten herkent zijn dan al ingevuld. Controleer ze en vul fase en tijden aan.

| Veld | Vaatwasser (Home Connect) | Wasmachine (Miele) | Droger (slimme stekker) |
| --- | --- | --- | --- |
| Statussensor | `sensor.vaatwasser_status` | `sensor.wasmachine` | leeg |
| Status tijdens draaien | `run, pause, actionrequired` | `in_use, pause, rinse_hold` | leeg |
| Status klaargezet | `delayedstart` | leeg | leeg |
| Programma | `select.vaatwasser_actieve_programma` | `sensor.wasmachine_programma` | leeg |
| Energieteller | leeg | `sensor.wasmachine_energieverbruik` | leeg |
| Vermogenssensor | leeg | vermogen van de stekker, als die er is | `sensor.droger_power` |
| Draait boven | leeg | leeg | 20 W |
| Klaar na | leeg | leeg | 5 min |
| Storende apparaten | ongemeten apparaten op L1 | leeg | leeg |
| Fase | L1 | L1 | zo nodig |
| Stille uren | — | 23:00–07:00 | — |

- **Zonder klaarzetten** (Status klaargezet leeg) beoordeelt de planner de start op de machine zelf: wat had hij gekozen als het apparaat op dat moment klaargezet was?
- **Alleen echte runs**: een run korter dan 10 minuten (of, bij een slimme stekker, met vrijwel geen verbruik) wordt niet beoordeeld en telt niet mee in de besparing.
- **Herstart**: een openstaande klaarzetting blijft staan, ook als de statussensor pas later beschikbaar is. Wat al draaide toen de sensor verscheen, telt niet mee.
- **Miele**: de status `programmed` komt ook voor zonder dat er een was in zit (de machine meldt zich meerdere keren per dag even aan), dus die is niet geschikt als klaargezet-moment. `not_connected` midden in een run wordt genegeerd.
- **Zonverwachting**: vandaag komt de zon uit het plan van OmniBattery; voor morgen (dat het plan niet heeft) uit alle Forecast.Solar-vlakken, opgeteld.
- **Slimme stekker**: een run begint als het vermogen anderhalve minuut boven de drempel blijft en eindigt als het de ingestelde tijd eronder blijft. Korte draaibewegingen na afloop (antikreuk) starten geen nieuwe run en houden de lopende run niet open: na een stille periode telt vermogen pas weer mee als het een minuut aanhoudt of minstens een derde van de afsluittijd voorkomt.
- **Fase zonder eigen meter**: het vermogen van andere apparaten met een vermogenssensor op dezelfde fase gaat eraf. Draait er een storend apparaat mee, dan telt die run niet mee in het profiel.
- **Klaar vóór**: past een run niet meer voor dat tijdstip, dan rekent de planner met hetzelfde tijdstip een dag later.
- **Energieteller**: de kWh-teller van het apparaat zelf (Miele) gaat voor op een vermogenssensor of de fase.

## Verwijderen

**Instellingen → Apparaten en diensten → Slim starten → Verwijderen**, en daarna in HACS. Er blijft alleen het opslagbestand `.storage/slim_starten.data` achter; dat mag weg.

## Plannen

- 0.2: adviesmeldingen; grens per fase en uurlimiet voor netafname meenemen bij het kiezen van een start; droger na de wasmachine; opnieuw plannen als de prijzen voor morgen binnen zijn; besparing narekenen met wat er werkelijk gebeurde.
- 0.3: echt starten via Home Connect en uitsluiting in OmniBattery per kwartier.
- Later: geleerde deadlines, weekritme, vooruitblik op morgen.
