# Improvement plan 10.12.2026

Plan, ikke implementert. Den retter de sju svakhetene som ble funnet 10.12.2026
(del 2). Hovedlinjen er **bevis før bytte**: først gjøre det mulig å måle om
rådene gir poeng, deretter la modellen lære av inneværende sesong, og til slutt
rette usikkerhet og datatidsriktighet. Ingenting i planen bytter
produksjonsmodellen.

Bygger videre på [planen 06.11](archive/improvement_plan_2026-11-06.md) og
[research 12.11](research_2026-11-12.md). Tiltak-ID-er fortsetter der de slapp
(O6+, E5+, M23+, T7+). Goal-prompt: [improvement_plan_2026-12-10_goal.md](improvement_plan_2026-12-10_goal.md).

## 0. Status 10. desember

| Hva | Status |
|---|---|
| Produksjonsmodell | `incumbent_blend`, poengmodell trent på 2022-23 til 2025-26. Kandidaten `long_history_mixture_15` feilet beslutningsporten 24.11 og 10.12 |
| Løype | GW8, GW10 og GW12 evaluert. GW12 er første tellende v2-runde. **GW9, GW11, GW13 og GW14 aldri låst** |
| Neste lås | GW15, deadline 12.12 kl. 13:30 UTC. Vinduet åpner 11.12 kl. 07:30 UTC |
| Kriterium v2 | 1 av 8 tellende runder (GW12). 24 runder igjen (GW15–38) |
| Observasjoner før deadline | GW5–8 og GW10–13 har capture eller snapshot senest 63 t før deadline. GW9 og GW14 har ingen etter forrige deadline |

## 1. Faste regler (gjelder alle tiltak)

- Aldri endre `artifacts/prospective/*` eller `data/raw/live_fpl/capture_*`. Nye resultater i nye mapper.
- Produksjonsmodellen byttes aldri automatisk. Nye modeller, refits og kalibreringer blir
  utfordrere med `production_eligible: false`. Ingen skript eller app-knapp kaller en promotering.
- Kriterium v1 og v2 endres ikke. v3 er en ny datert fil, registrert før noe utfall finnes for rundene den dekker.
- Ingen API-nøkler i kode, logger eller commits. Spør før nye repoer, secrets, workflows,
  avhengigheter, launchd/cron eller sletting av data. `fpl-data`-workflowen forblir av.
- Egen branch. Eksisterende ucommittede endringer overskrives ikke. Ingen commits under en `/goal`-kjøring.
- Løypa kjøres manuelt. Ingen automatisk utføring av bytter, ingen FPL-innlogging.
- UI-tekst på engelsk. Hver data- eller logikkendring får en kjørbar test. FPL-input valideres ved grensen.
- Gjenbruk `criterion_v2.py`, `prospective_loop.py`, `prospective_evaluation.py`, `challengers.py`,
  `decision_backtest.py`, `deadline_features.py`, `deadline_audit.py`, `point_distribution.py` og
  `shadow_season.py` før ny kode.
- Oppdater `README.md`, `docs/handbook.md`, `docs/updating.md` og `docs/REPO_GUIDE.local.md` når filer eller kommandoer endres.

## 2. Funn

| ID | Svakhet | Bevis |
|---|---|---|
| S1 | Ikke bevist at rådene gir flere poeng | 4 runder evaluert, 3 teller i v1, 1 i v2. 4 av de 7 siste rundene ble aldri låst |
| S2 | Uavklart om produksjon slår enkle alternativer | Før GW12 lå `fpl_ep_next` +3,5 og `refit_20261022` +11,5 lagpoeng per runde foran (2 runder). Etter GW12: `fpl_ep_next` +0,33 (95 % CI −6 til +4) og `refit_20261031` +2,0 (−7 til +11). I v2-kohorten i GW12 var `incumbent` best (refit +0,024, `features_v2` +0,060, `ep_next` +0,164 i MAE). Én runde snudde bildet |
| S3 | Lærer ikke av inneværende sesong | `SEASON_ORDER` slutter på 2025-26 (`src/nextgen_models.py:34`), og `production_models.py` bruker bare fullførte sesonger. `./update.sh retrain` gir ferske features, ikke ny læring |
| S4 | Bedre treffsikkerhet gir ikke målbart bedre valg | Beslutningsbacktest over 66 runder: −0,27 poeng per runde, 95 % CI −3,6 til +3,0. Standardavvik ca. 13 poeng per runde, så porten kan knapt bestås |
| S5 | Treffer ikke store runder | RMSE 1,93 mot snitt 1,16. RMSE 5,8 for høye poengsummer |
| S6 | Intervallene er for brede, og de kan falle bort | Q10–Q90 dekker 88,4 % mot nominelt 80 % (3 runder). GW12 ble låst uten intervaller, fordi retrain 24.11 ga en produksjonsmodell uten kvantiler |
| S7 | Treningsdata er ikke deadline-sikre | Features før kamp, ikke verifisert deadline-datasett. Priser skrapet etter runden. Testsesongen 2025-26 er brukt før. `code` og `modified` står som `REVIEW` i `feature_metadata.csv` |

## 3. Tiltak

### O – Drift

- **O6 Tidlig lås** (protokoll `loop-early-v1`, S1). Når `prospective_loop.py auto` kjøres etter
  forrige deadline, men før 30-timersvinduet, og runden ikke har noen bundle: lås en tidlig bundle
  i ny mappe, på samme rader for alle modeller. En vanlig `loop-v1`-lås lages fortsatt i vinduet,
  og evalueringen bruker da den siste bundlen før deadline. Tidlige bundles teller aldri i v1 eller
  v2; de teller i v3 (E5). Ville reddet GW11 og GW13. Vindu og regler for `loop-v1` er uendret.
- **O7 Synlig låsestatus.** `update.sh` avslutter med én linje fra `lock_status`: låst eller ikke,
  når vinduet åpner, og hvilke runder som er tapt. This week viser det samme.

### E – Evaluering

- **E5 Kriterium v3** (`docs/prospective_criterion_v3_<dato>.md` og `src/criterion_v3.py`; v1 og v2 urørt).
  Samme kohort, primærmål, blokk-bootstrap og Holm som v2. Nytt:
  - teller `loop-v1` og `loop-early-v1`, én bundle per runde (den siste før deadline), og bundletypen rapporteres;
  - regel for vedlikeholds-refit (M23), en ikke-dårligere-test: minst 4 tellende runder, øvre
    95 %-grense for snitt d_r under +0,010, og pinball-forskjell under +0,002;
  - styrkeberegning med `rounds_needed` for begge reglene, skrevet inn i dokumentet.
  Registreres før første runde den dekker blir låst. Tidligst GW16 (vinduet åpner 18.12 kl. 05:00 UTC).
- **E6 Gjenspilling på 2026-27** (protokoll `replay-v1`, S1, S2, S7). For hver runde med
  observasjon etter forrige deadline og før egen deadline (GW5–8, GW10–13): input er siste capture
  eller snapshot før deadline, og modellen er enten en frosset artefakt trent før den deadlinen
  eller oppskriften refittet på data til og med runden før. Scorer på v2-kohorten og på 300
  syntetiske tropper. Kun diagnostikk, teller aldri i v1–v3. Skrives til `artifacts/replay/<dato>/`
  med manifest over hva hver runde manglet (odds, sjekkpunkter).
- **E7 Beslutningsmål med styrke** (S4). `decision_backtest.py` får en modus med syntetiske
  tropper (`criterion_v2.synthetic_squads`): hver modell velger XI, kaptein og beste ene bytte i
  hver tropp, parvis per tropp og runde, blokk-bootstrap over runder. Minste påviselige effekt
  rapporteres ved siden av resultatet. Pris er forrige rundes `value`, som er kjent før deadline.
  Den gamle porten står urørt, og det nye målet rapporteres ved siden av.
- **E8 Ferdighetsstige** (S1, S2). Samme mål for `fpl_ep_next`, snitt siste 5, sesongsnitt,
  `incumbent`, nyeste `refit` og `features_v2` på låste runder og gjenspilling. Ledertavla og
  modellkortet viser «poeng mot ep_next per runde» med intervall og antall runder.

### M – Modell (alle som utfordrere)

- **M23 Vedlikeholds-refit** (S3). `./update.sh retrain` trener også `refit_<dato>` med
  `challengers.py refit` (produksjonsoppskriften pluss sesongens datasjekkede runder) og skriver en
  ikke-dårligere-rapport mot `incumbent` fra E6 og låste runder. Promotering er en egen manuell
  kommando som nekter uten bestått v3-regel og viser forskjellen først. Ingen skript kaller den.
- **M24 Storscorer-sannsynlighet** (S5). P(poeng ≥ 10) per spiller og runde fra eksisterende
  fordeling (`point_distribution.py`) og som egen HGB-klassifikator med samme features. Mål
  Brier mot grunnrate og kalibrering. Registreres som utfordrer bare hvis kapteinspoeng på
  syntetiske tropper i gjenspillingen øker; ellers dokumenteres negativt resultat. Rapporten viser
  også taket (beste kaptein i etterkant) og gulvet (mest eide), fordi mesteparten av S5 er støy.
- **M25 Intervallkalibrering** (S6). Skaler avstanden Q50–Q10 og Q90–Q50 per posisjon og
  tilgjengelighetsgruppe, tilpasset fremover i tid på tidligere runder. Mål: 80 % ± 4
  prosentpoeng dekning i gjenspillingen og ikke dårligere pinball. Forventede poeng uendret (test).
  Registreres som utfordrerpolicy `interval_cal_<dato>`.
- **M26 Kvantilrapport i retrain** (S6). Retrain skriver `uncertainty_evaluation.json` selv, slik
  at Q10–Q90 vurderes ved hver retrain. Reserveløsningen i `production_models.uncertainty_evaluation` beholdes.

### T – Data og teknikk

- **T7 Tidsrevisjon av features** (S7). En test feiler hvis en inngangskolonne i produksjons- eller
  utfordrermodell ikke er klassifisert som trygg før deadline i `feature_metadata.csv`.
  `REVIEW`- og `UNKNOWN`-kolonner avklares eller tas ut.
- **T8 Deadline-rader for 2026-27** (S7). Gjenspillingen bruker pris, status og spillesjanse fra
  observasjonen før deadline (`deadline_features.py`, `deadline_audit.py`), ikke fra eksport etter runden.
- **T9 Merk utforsket sesong** (S7). Rapporter og modellkort sier at 2025-26 er brukt før, og at
  bekreftelse bare kommer fra 2026-27-runder låst etter registrering.

## 4. Faser og akseptkriterier

| Fase | Innhold | Ferdig når |
|---|---|---|
| N1 – Løype og kriterium (før 18.12 kl. 05:00 UTC) | O6, O7, E5 | Tidlig lås testet med styrt klokke; v3 registrert før første runde den dekker er låst; ledertavla viser v1, v2 og v3; `artifacts/prospective/*` uendret |
| N2 – Gjenspilling og beslutningsmål | T8, E6, E7, E8 | Gjenspillingsrapport for alle runder med observasjon; minste påviselige effekt oppgitt; ferdighetsstige på ledertavle og modellkort |
| N3 – Lære av sesongen | M23, M26 | Retrain lager refit-utfordrer og ikke-dårligere-rapport i en testmappe; promoteringskommandoen nekter uten bestått regel (test); `artifacts/models` uendret |
| N4 – Usikkerhet og store runder | M25, M24 | Dekning og pinball før og etter i gjenspillingen; Brier og kapteinspoeng for M24; utfordrere registrert, eller negativt resultat dokumentert |
| N5 – Tidsriktige data | T7, T9 | Testen består uten `REVIEW`/`UNKNOWN`-innganger; merkingen står i rapporter og modellkort |

Hver fase krever grønt på:

```
npm run test:all
npm run build --prefix frontend
npm run test:e2e:workspace --prefix frontend
```

## 5. Beslutninger brukeren må ta (standard i parentes)

1. O6/E5: skal tidlige låser telle i v3? (Ja. Sammenligningen er fortsatt parvis på like rader før deadline.)
2. M23: skal en refit med samme oppskrift kunne erstatte produksjon etter bestått ikke-dårligere-test
   og manuell kommando? (Bygg og rapporter nå; ingen promotering i kjøringen.)
3. E7: skal det nye beslutningsmålet erstatte dagens port i retrain? (Nei, rapporteres ved siden av.)
4. E6: skal gjenspilling telle i noe kriterium? (Nei, kun diagnostikk.)

## 6. Hva planen ikke kan fikse

- **Bevis tar tid.** Med alle runder låst fra GW15 når v2 åtte tellende runder ved GW21. v3 kan
  tidligst telle fra GW16. Planen fjerner tapte runder og svake mål, ikke ventetiden.
- **Tapte runder er tapt.** GW9, GW11, GW13 og GW14 kan bare gjenspilles som diagnostikk, og GW9
  og GW14 mangler observasjon før deadline.
- **Store runder er mest støy.** M24 kan bedre kapteinsvalget litt, ikke forutsi enkeltkamper.
- **Mulig utfall:** ingen variant er målbart bedre enn `fpl_ep_next`. Da er det resultatet, og
  det skal stå på modellkortet.
