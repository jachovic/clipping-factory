# Skalowanie fabryki na masową skalę

Na jednym PC fabryka działa w trybie „wszystko w jednym” (`factory run`). Żeby produkować klipy masowo, uruchamiasz ją
na serwerze (VPS) z bazą PostgreSQL i dowolną liczbą procesów roboczych (workerów). Mogą też działać na kilku maszynach
naraz. Wszystkie korzystają z jednej bazy danych.

## Jak to działa
- **Kolejka zadań w PostgreSQL.** Każdy worker bierze inne zadanie (`FOR UPDATE SKIP LOCKED`), więc nie ma kolizji ani podwójnej pracy.
- **Heartbeat.** Każdy worker co 30 s melduje się w tabeli `worker_beats`. Jeśli worker padnie, jego zadania wracają do
  kolejki po ok. 3 minutach (a nie po 6 godzinach jak wcześniej).
- **Jeden lider harmonogramu.** Spośród lekkich workerów harmonogram (wyszukiwanie kampanii, raporty, przypomnienia)
  prowadzi tylko jeden, wybierany automatycznie. Gdy padnie, przejmuje go następny.
- **Podgląd floty:** panel → Automation (tabela Workers) i `/status` w Telegramie.

## Zmierzone (środowisko testowe, 16 rdzeni, PostgreSQL 16)
- **100 procesów workerów jednocześnie:**
  - 3000 zadań testowych w 8,6 s, czyli ok. 350 zadań na sekundę;
  - każde zadanie wykonane **dokładnie raz**;
  - pracowało wszystkie 100 workerów.
- **Pełny zestaw testów fabryki** przechodzi na PostgreSQL tak samo jak na SQLite.

Sama kolejka nie jest wąskim gardłem. Ograniczają: **czas procesora na transkrypcję i renderowanie**, **liczba kont**
(dzienne limity postów) i **limity API platform** (np. YouTube ok. 6 uploadów dziennie na projekt, dopóki Google nie
zwiększy limitu).

## Uruchomienie na serwerze (Docker)
1. Serwer z Dockerem. Na start: 8 rdzeni / 16 GB RAM; więcej rdzeni = więcej równoległych renderów.
2. W `.env` ustaw `POSTGRES_PASSWORD` i resztę kluczy (Konfiguracja przenosi się jak na PC).
3. Start:
   ```bash
   docker compose up -d --build
   ```
4. Więcej mocy produkcyjnej:
   - więcej procesów w kontenerze: `HEAVY_PROCS=6` w `.env`;
   - więcej kontenerów:
     ```bash
     docker compose up -d --scale worker-heavy=4
     ```
   - kolejne maszyny: ten sam obraz z `DATABASE_URL` wskazującym na tę bazę i wspólnym katalogiem `data` (np. NFS).
     Na dodatkowych maszynach ustaw `FACTORY_SCHEDULER=0`.
5. Sprawdzenie wdrożenia:
   ```bash
   docker compose exec worker factory selftest --jobs 1000
   ```
   Wynik ma pokazać `"exactly_once": true`.

### Zasada kciuka dla liczby workerów
- **Ciężkie (heavy):** ok. 1 proces na 2–4 rdzenie. Każdy trzyma w pamięci model mowy (ok. 1–2 GB RAM).
- **Lekkie (light):** 1–2 wystarczą nawet przy dużej skali. Publikacje, metryki i przypomnienia są krótkie.
- **Połączenia z bazą:** każdy proces ma małą pulę (`DB_POOL_SIZE=3`, `DB_MAX_OVERFLOW=4`). Postgres w compose ma
  `max_connections=500`, zmienisz to przez `PG_MAX_CONNECTIONS`.

## Czego skala nie zmienia (zasady platform)
Więcej workerów to więcej klipów, ale nie więcej postów, niż pozwalają konta i platformy:
- **Posty:** dzienne limity na konto i rozgrzewka nowych kont zostają.
- **Publikacja:** tylko przez oficjalne API.
- **Rzeczy wymagające Ciebie:** dołączanie do kampanii i zgłaszanie linków tam, gdzie marketplace nie ma API. Są w
  `START_TUTAJ.md`.

Fabryka pilnuje też, żeby nie produkować na zapas: gdy na publikację czeka więcej klipów niż `PUBLISH_BACKLOG_LIMIT`,
produkcja się wstrzymuje. Przy wielu kontach i auto-publikacji podnieś ten limit, np. `PUBLISH_BACKLOG_LIMIT=200`.
