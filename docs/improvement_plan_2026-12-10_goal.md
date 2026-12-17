# Goal-prompt for improvement plan 10.12

Til en ny Fable-chat som innfører [improvement_plan_2026-12-10.md](improvement_plan_2026-12-10.md).

## Målet

Etter kjøringen skal det være mulig å svare med tall på om modellens råd gir
flere poeng, uten at produksjonsmodellen er byttet:

- løypa mister ikke runder når appen brukes sjelden (tidlig lås), og kriterium v3 er registrert;
- inneværende sesong er gjenspilt med data fra før hver deadline, med et beslutningsmål som har styrke nok til å skille modeller;
- retrain lager en refit som lærer av sesongen, som utfordrer, med en manuell og bevoktet promotering;
- intervallene er kalibrert og store runder målt, som utfordrere eller dokumentert negativt resultat;
- ingen modellinngang har uavklart tidsstatus.

Negative resultater teller som ferdig. Planens del 6 sier hva som ikke kan fikses.

## Slik starter du

1. Lås GW15 først hvis den ikke er låst: `./update.sh` mellom 11.12 kl. 08:30 og 12.12 kl. 14:30 norsk tid.
2. Åpne en ny chat i `FPLmodell` med Fable 5.2 og auto mode. Uten auto mode spør den før hver kommando.
3. Endre eventuelt standardvalgene under BESLUTNINGER.
4. Skriv `/goal`, et mellomrom, og lim inn hele blokken under. Den er under grensen på 4 000 tegn; hold den der hvis du redigerer.
5. Fase N1 bør være ferdig før 18.12 kl. 05:00 UTC, ellers gjelder v3 først fra runden etter GW16.

`/goal` uten argument viser status. `/goal clear` stopper. Dommeren ser bare
samtalen, ikke filene, så blokken ber om at bevisene skrives ut.

## Blokken

```text
Innfør docs/improvement_plan_2026-12-10.md i FPLmodell, fase N1 til N5 i planens rekkefølge. Planen er fasit for tiltak (del 3) og akseptkriterier (del 4).

FØR DU ENDRER NOE
- Les planen, docs/prospective_criterion_v2_2026-11-06.md, docs/REPO_GUIDE.local.md, «Challengers and the prospective loop» i docs/handbook.md og artifacts/prospective_eval/leaderboard.md.
- Planen er fra 10.12.2026. Skriv en statuslinje: dato, gjeldende GW og neste deadline (fersk bootstrap), låste og evaluerte runder, branch, git status og `ls artifacts/models | shasum`.
- Lag et sha256-manifest over alle filer i artifacts/prospective og data/raw/live_fpl/capture_* (i scratch, ikke i repoet).
- Kjør de tre testkommandoene under én gang som grunnlinje. Feil som finnes fra før, noteres og teller ikke mot målet.
- Er låsevinduet åpent (deadline innen 30 t) og runden ulåst: kjør `.venv/bin/python src/prospective_loop.py auto` først, og igjen når et nytt vindu åpner.
- Ny branch fra nåværende: model-evidence-2026-12. Ucommittede endringer som finnes fra før, skal ikke overskrives eller tilbakestilles.

FASTE REGLER (brudd = stopp og si fra)
- Aldri endre artifacts/prospective/* eller data/raw/live_fpl/capture_*. Nye resultater i nye mapper.
- artifacts/models/ skal være uendret. Ikke kjør `./update.sh retrain`, `production_models.py` mot repoet eller noen promotering; test slikt i en midlertidig mappe. Alt nytt er utfordrere med production_eligible: false.
- Kriterium v1 og v2 endres ikke. v3 er en ny datert fil, registrert før første runde den dekker er låst.
- Spør før: nye avhengigheter, repoer, secrets, workflows, launchd/cron, push eller sletting av data. fpl-data-workflowen forblir av. Ingen API-nøkler i kode, logger eller commits.
- Ingen commits under kjøringen. Til slutt: foreslå commits per fase, adskilt fra endringer som fantes fra før, og vent på mitt ja.
- Ingen automatisk utføring av bytter, ingen FPL-innlogging. UI-tekst på engelsk.
- Gjenbruk modulene i planens del 1. Minste endring som løser problemet. Hver data- eller logikkendring får en kjørbar test.

BESLUTNINGER (standard)
- Tidlige låser teller i v3: ja.
- M23: bygg refit-utfordrer, rapport og en promoteringskommando som nekter uten bestått regel. Ingen promotering.
- E7: nytt beslutningsmål rapporteres ved siden av dagens port og erstatter den ikke.
- E6 gjenspilling: kun diagnostikk.

ETTER HVER FASE
- Kjør og vis utfallet av `npm run test:all`, `npm run build --prefix frontend` og `npm run test:e2e:workspace --prefix frontend`.
- Skriv docs/phaseN<nr>_<dato>.md: resultat mot akseptkriteriene med tall og filstier, hva som er laget, hva som gjenstår.
- Oppdater README.md, docs/handbook.md, docs/updating.md og docs/REPO_GUIDE.local.md når filer, kommandoer eller UI endres.
- Negativt resultat er gyldig: rapporter tallene, registrer ikke utfordreren, gå videre. Blokkeres noe av data eller tid, dokumenter det som blokkert og gå videre.

MÅLET ER NÅDD NÅR alt dette står i samtalen:
1. En tabell over fase N1–N5 der hvert akseptkriterium er merket oppfylt (med tall eller filsti som bevis) eller blokkert (med årsak).
2. Utfallet av de tre testkommandoene, kjørt etter siste kodeendring, uten nye feil mot grunnlinjen.
3. `ls artifacts/models | shasum` lik verdien i statuslinjen, og en sammenligning mot sha256-manifestet som viser at ingen fil som fantes ved start, er endret eller slettet.
4. Hovedtall fra gjenspillingen: Δ MAE med 95 % intervall mot incumbent for nyeste refit og for fpl_ep_next, antall runder, og minste påviselige effekt for beslutningsmålet.
5. Commit-forslag per fase.
Stopp også og rapporter status når du har brukt 80 turer.
```

## Etter kjøringen

- Les fase-rapportene `docs/phaseN*_*.md` og gjenspillingsrapporten før du godkjenner commits.
- Promotering av en refit er din kommando, ikke chattens. Planens beslutning 2 avgjør om den skal brukes.
- Fortsett å kjøre `./update.sh` før og etter hver deadline. Uten låste runder blir ingenting bevist.
