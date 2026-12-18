# Clipping Factory — poradnik krok po kroku

Fabryka sama:
- szuka kampanii (Content Rewards, Vyro), ocenia je i wybiera najbardziej opłacalne;
- tnie klipy z materiału źródłowego, robi napisy, kadruje na twarz i sprawdza jakość;
- rozkłada publikacje między Twoje konta;
- pilnuje terminów, wylicza zarobki i koszty;
- podpowiada, jakie nowe konta założyć.

**Ty robisz tylko to, czego platformy nie pozwalają zautomatyzować:** logowanie i weryfikacje, dołączanie do kampanii,
wrzucanie postów z Twoich kont i zgłaszanie linków.

> Najprościej: otwórz panel (skrót **Clipping Factory** na pulpicie). Strona **🚀 Start** pokazuje listę kroków,
> sama je odhacza i zawsze wskazuje **następny krok** z przyciskiem „Przejdź”.

---

## Etap 1 — Instalacja (jednorazowo, ~15 min)
1. GitHub → **github.com/jachovic/clipping-factory** → **Code → Download ZIP** → rozpakuj do `C:\clipping-factory`.
2. Dwuklik **`windows\INSTALUJ.bat`**.
   - Jeśli Windows ostrzeże: **Więcej informacji → Uruchom mimo to**.
   - Jeśli zobaczysz błąd „winget”, zainstaluj *Instalator aplikacji* z Microsoft Store i powtórz.
3. Instalator sam:
   - instaluje Pythona i FFmpeg;
   - pobiera model mowy;
   - robi diagnostykę;
   - ustawia autostart w tle i wyłącza usypianie na zasilaczu;
   - dodaje skrót na pulpicie i otwiera panel.

## Etap 2 — Konfiguracja (jednorazowo, ~15 min) → panel **⚙ Konfiguracja**
1. **Crayo:** crayo.ai → Developers → *Create key* → wklej → **Zapisz i przetestuj**.
2. **Telegram:**
   - @BotFather → `/newbot`;
   - skopiuj token → wklej → zapisz;
   - panel pokaże 6-cyfrowy **kod parowania**. Wyślij go swojemu botowi w Telegramie i gotowe. ID zapisze się samo.
3. **Twój Gmail:** wpisz raz, a asystent kont poda gotowe aliasy (`adres+tiktok3@gmail.com`).
4. (Opcjonalnie) **Anthropic API key**, czyli lepszy wybór momentów przez AI. Limity wydatków i godziny publikacji (domyślnie 9–23) też ustawiasz tutaj.
5. **Pełna diagnostyka** → ma pokazać **WSZYSTKO GOTOWE**.

## Etap 3 — Konta (jednorazowo, ~30 min)
**Marketplace'y:**
- **Content Rewards:** contentrewards.com/login → załóż konto → podłącz swoje sociale → ustaw wypłaty.
- **Clipster:** app.clipster.gg → załóż konto → *Settings → Connected Accounts → Link Account* → podłącz Discord.
- **Vyro** (opcjonalnie): app.vyro.com.

**Twoje 11 kont** → panel **📝 Wpisz dane → sekcja 2:**
- wpisz @nazwę każdego konta;
- zostaw podpowiedzianą niszę albo wpisz swoją;
- odhacz checklistę (avatar, bio, 2FA, Instagram jako konto Twórcy, podłączenie w Content Rewards / Clipster);
- **Zapisz**.

**Nowe konta** → panel **🏭 Fabryka kont → „Załóż konto jednym kliknięciem”:**
1. Klikasz platformę. Fabryka wybiera najlepszą niszę i przygotowuje pakiet.
2. **Otwórz rejestrację** i wklejaj dane przyciskami **Kopiuj** (e-mail, nazwa, bio). Pobierz avatar.
3. Przepisz kod weryfikacyjny i ustaw **własne** hasło (fabryka nigdy go nie zna), włącz 2FA.
4. Wpisz @nazwę → **Gotowe**. Konto od razu dostaje klipy, z rozgrzewką 1 post dziennie przez 3 dni.

Kolejność, która się opłaca:
- kanały **YouTube**: 3 minuty, pod tym samym kontem Google, do 100 kanałów, bez nowych kont Google;
- potem TikTok i Instagram;
- X na końcu.

## Etap 4 — Pierwsza kampania (~20 min)
Panel **⚙ Konfiguracja → sekcja 3** pokazuje kampanie, które fabryka wybrała. Dla każdej:
1. Kliknij nazwę → **dołącz** do kampanii w marketplace.
2. Przeczytaj **pełne zasady** (część widać tylko po zalogowaniu). Popraw wstępnie wypełnione pola: hashtagi, @oznaczenia, dopisek (#ad), długość. Zaznacz **Przeczytałem zasady** → **Zapisz zasady**.
3. **Materiał źródłowy:** jeśli brief ma link do Drive/Dropbox, fabryka pobierze go sama. W przeciwnym razie pobierz go z *Reference Materials* i kliknij **Wgraj**.

Po 10–20 minutach klipy są gotowe.

---

## Codziennie (10–20 min) → panel **✅ Do zrobienia** + Telegram
1. **Publikuj.**
   - Bot przysyła na telefon klip z gotowym opisem i wskazanym kontem (między 9 a 23). Na kontach z **🤖 Auto-publikacją** fabryka wrzuca sama i ten krok znika.
   - Wrzuć go z **dokładnie tym opisem**.
   - Wklej sam link do posta w czacie z botem. Fabryka sama rozpozna, który to klip. Na podłączonych kontach nie trzeba nawet tego: fabryka znajdzie post po opisie w ciągu ~30 min.
2. **Zgłaszaj od razu.**
   - Wklej link posta w kampanii, potem w Telegramie kliknij przycisk **✅ Zgłoszone w kampanii**.
   - Clipster: termin 24 h, a liczą się tylko wyświetlenia po zgłoszeniu.
   - Fabryka przypomni, zanim termin minie.
3. **Nowe kampanie:** gdy bot napisze o nowej wybranej kampanii, zrób z nią Etap 4.

## Auto-publikacja (opcjonalnie, jednorazowo ~30–60 min) → panel **🤖 Auto-publikacja**
Fabryka może sama wrzucać klipy przez **oficjalne API** platform (bez botów w przeglądarce, bez ryzyka bana za automatyzację).
Gdy konto jest połączone, nie dostajesz już klipu do ręcznego wrzucenia. Fabryka publikuje sama i zapisuje link.
Ty tylko zgłaszasz link w kampanii.

| Platforma | Co da się zautomatyzować | Ograniczenie |
|---|---|---|
| Instagram (Reels) | Wszystko, od razu | Konto Business/Creator, dodane jako tester w Twojej aplikacji Meta |
| YouTube (Shorts) | Wszystko | Dopóki Google nie zatwierdzi aplikacji (audyt), filmy mogą wychodzić jako prywatne. Wtedy fabryka wraca do trybu ręcznego. |
| TikTok | Wszystko po audycie | Przed audytem TikTok pozwala tylko na posty prywatne. Do tego czasu zostaje tryb ręczny. |
| X | — | API do postowania jest płatne, więc zostaje tryb ręczny |

Kroki (szczegółowe instrukcje są na stronie w panelu):
1. **Instagram:**
   - Na developers.facebook.com utwórz aplikację typu „Business” i dodaj produkt *Instagram API with Instagram Login*.
   - Dodaj swoje konta IG jako testerów.
   - Wygeneruj token i wklej go przy koncie → **Zapisz token**.
   - Jeśli wpiszesz też `INSTAGRAM_APP_SECRET`, token zostanie zamieniony na długoterminowy i będzie odświeżany automatycznie.
2. **YouTube:**
   - W console.cloud.google.com włącz *YouTube Data API v3* i utwórz klienta OAuth typu **Desktop app** (aplikacja komputerowa).
   - Wpisz `GOOGLE_CLIENT_ID` i `GOOGLE_CLIENT_SECRET`, potem przy kanale kliknij **Połącz** i zaloguj się normalnie w Google.
3. **TikTok:**
   - Na developers.tiktok.com utwórz aplikację z *Content Posting API* (Direct Post).
   - Wpisz klucze, kliknij **Połącz**, a potem złóż wniosek o audyt.

Jeśli publikacja przez API się nie uda (wygasły token, limit), fabryka **nie gubi klipu**. Napisze na Telegramie i wyśle go do ręcznego wrzucenia.
Limit YouTube: domyślnie Google pozwala na ok. **6 automatycznych uploadów dziennie dla wszystkich kanałów razem**. Limit odnawia się o 9:00 czasu polskiego. Sloty API dostają najcenniejsze klipy, a resztę fabryka od razu przysyła Ci do ręcznego wrzucenia. Większy limit: w panelu **🤖 Auto-publikacja → Limity** jest gotowy wniosek do Google. Wklej go w formularzu, a po zgodzie zmień `YOUTUBE_API_UPLOADS_PER_DAY`. Nie zakładaj kilku projektów Google, żeby obejść limit: zasady YouTube tego zabraniają.

**Godziny:** konta z auto-publikacją wrzucają w godzinach szczytu swojej widowni. Konto angielskie publikuje wieczorem czasu USA, czyli w nocy w Polsce. Fabryka sama uczy się, które godziny dają najwięcej wyświetleń. Powiadomienia w nocy przychodzą po cichu.

Bonus: dla podłączonych kont wyświetlenia postów i liczba obserwujących są odczytywane **za darmo** z API platformy (bez kredytów Crayo) i nie trzeba ich przepisywać co tydzień.
Tokeny są zapisywane tylko w `.env` na Twoim komputerze. Nigdy w kodzie ani w logach.

## Raz w tygodniu (~10 min) → panel **📝 Wpisz dane**
- **Statystyki tygodnia:** z aplikacji przepisz obserwujących i wyświetlenia z 7 dni.
- **Wyniki:** z panelu marketplace przepisz status, kwalifikowane wyświetlenia i kwoty.
  - Przy odrzuceniu wpisz powód. Fabryka zamieni go w regułę i nie powtórzy błędu.
- **Wypłaty:** wpisz każdą otrzymaną wypłatę. Tylko to liczy się jako prawdziwe pieniądze.
- Zajrzyj w **🕸 Sieć kont.** Konta z niskim „zdrowiem” mają opisane, co poprawić. Raport przychodzi też w poniedziałek na Telegram.
- Załóż 1–2 nowe konta z **🏭 Fabryki kont**, jeśli masz czas.

## Ustawienia skalowania (Konfiguracja, opcjonalne)
| Ustawienie | Co robi | Domyślnie |
|---|---|---|
| Równoległe linie produkcji | ile klipów renderuje się naraz | wg procesora (1–3) |
| Limit klipów czekających na publikację | powyżej fabryka wstrzymuje produkcję | 30 |
| Folder kopii zapasowej | np. folder Google Drive — codzienna kopia bazy | brak |
| Godziny wysyłania klipów | kiedy bot przysyła zadania | 9–23 |
| Koszt kredytu Crayo | Crayo używane tylko gdy klip zarobi ≥3× swój koszt | nieznany = zawsze Crayo |

Fabryka sama: zwiększa liczbę kampanii wraz z liczbą kont, odkłada kampanie, które nie płacą (odrzucenia, brak
wyświetleń, brak materiału przez 3 dni, koniec budżetu), uczy się na Twoich wynikach i przydziela najlepsze konta do
najlepiej płacących kampanii. Strażnik pisze na Telegram, gdy coś przestaje działać (np. zmiana strony marketplace).

## Silnik klipów ClipForge (nic nie musisz robić)
Klipy robi teraz nasz własny silnik **ClipForge**:
- wycina ciszę i „yyy”;
- kadr podąża za mówiącym, z przybliżeniami;
- napisy są animowane słowo po słowie, z kolorowymi słowami kluczowymi;
- na górze jest hak, na dole pasek postępu.

Fabryka sama porównuje go ze starym silnikiem (test A/B, ok. 12 publikacji na stronę) i zostawia ten, który ma
więcej wyświetleń. Jeśli coś pójdzie nie tak, klip i tak powstanie starym silnikiem. Wymuszenie:
- `CLIP_ENGINE=v1` w `.env` — stary silnik;
- `CLIP_ENGINE=v2` — nowy silnik.

### Klipy z muzyki, występów i gier (nic nie musisz robić)
Przy kampaniach muzycznych (np. nowa piosenka, koncert) i kampaniach z gier ClipForge nie szuka zdań, tylko:
- znajduje refren/„drop” (najgłośniejszy, najbardziej intensywny fragment);
- liczy tempo (BPM) i zaczyna klip jedno uderzenie przed dropem, a kończy równo na końcu taktu;
- zmienia ujęcie co 2 takty (w grach co ~3 s), ale **dźwięk leci w całości** — piosenka nigdy nie „przeskakuje”;
- nie wstawia zgadywanego tekstu piosenki; słowa pokazuje tylko, gdy rozpoznanie jest pewne;
- na górze wyświetla nazwę utworu/artysty z kampanii.

### Klipy ze streamów i gier (nic nie musisz robić)
W kampaniach z gier i streamerów (GTA 6, Fortnite, IShowSpeed, Lacy…) fabryka sama szuka **kamerki streamera**
w rogu obrazu. Jeśli ją znajdzie, klip ma format znany z TikToka:
- **na górze kamerka** (twarz streamera, bez rozciągania);
- **na dole gra**, wykadrowana tak, żeby kamerka nie pojawiała się drugi raz;
- hak na łączeniu obu części, napisy nad grą.

Podcasty i zwykłe nagrania z jedną kamerą nigdy nie są tak dzielone (fabryka sprawdza, czy wokół kamerki naprawdę
toczy się gra). Gdy brief wymaga, żeby streamer był widoczny („Clips must show Dylan”), kontrola jakości to
sprawdza. Wyłączenie: `CLIP_LAYOUT=off` w `.env`; `CLIP_LAYOUT=always` próbuje dla wszystkich kampanii.

Tryb wybiera się sam (po kategorii kampanii i ilości mowy). Jeśli się pomyli, w panelu przy zasadach kampanii
wybierz z listy: **auto / mowa / muzyka / akcja-gra** i kliknij „Zapisz zasady”.

## Pełne briefy kampanii (prawie nic nie musisz robić)
Co 6 godzin, a od razu po wyborze nowej kampanii, fabryka czyta **cały publiczny brief**:
- opis kampanii;
- wytyczne marki;
- wymagania, np. logo, link w bio, akceptacja opisu, oficjalny dźwięk, połączenie kont, „wymaga twarzy”;
- oficjalny opis aplikacji ze sklepu (App Store / Google Play), jeśli brief do niego linkuje.

Na tej podstawie fabryka sama:
- ustawia wymagane hashtagi i długość klipu, biorąc tylko te oznaczone jako obowiązkowe, nie przykładowe;
- pomija kampanie, w których marka chce prawdziwej twarzy;
- pobiera logo marki, gdy jest wymagane (możesz je podmienić, wgrywając `logo.png`), a QC nie przepuści klipu
  bez logo;
- posty z obowiązkowym oficjalnym dźwiękiem przekazuje Tobie do ręcznej publikacji, bo dźwięk dodaje się tylko
  w aplikacji;
- przy wyborze kampanii wysyła Ci na Telegram listę rzeczy do zrobienia, np. „ustaw link w bio: …”.

**Twoja jedyna rola:** część briefu (materiały, dodatkowe zasady) marketplace pokazuje tylko po zalogowaniu.
Fabryka się nie loguje. Jeśli kampania ma takie materiały, w panelu **⚙ Konfiguracja** zobaczysz ⚠ przy
kampanii. Skopiuj wtedy treść z panelu marketplace do pola **„Brief po zalogowaniu”** i kliknij **Zapisz brief**.
Fabryka sama wyciągnie z niego zasady i fakty. Zasad, które sam wpisałeś, nie nadpisze.

## Rolki dla marek (kampanie „slideshows” / „faceless”)
Fabryka robi teraz także kampanie, w których nie tnie się cudzego wideo, tylko tworzy krótkie rolki o produkcie
marki: slajdy z napisem, lektorem i wezwaniem do działania. Takie kampanie płacą podobnie jak klipy, ok. $1,3–1,5
za 1000 wyświetleń. Twoja rola:
1. Kiedy fabryka wybierze taką kampanię, dostaniesz wiadomość na Telegramie.
2. Wrzuć do `data/inbox/<numer kampanii>/` albo przez panel **⚙ Konfiguracja → Wgraj**:
   - **zdjęcia lub b-roll z pakietu marki** (link zwykle jest w briefie) — wymagane;
   - opcjonalnie `logo.png` — będzie w prawym dolnym rogu;
   - opcjonalnie dźwięk kampanii `.mp3`, jeśli marka go podaje.
3. Jeśli brief jest krótki, wklej w panelu w polu **Fakty o produkcie** 3–5 zdań z pakietu marki, jedno na
   linię. Rolki mówią tylko to, co jest w briefie i w faktach. Nie ma zmyślonych opinii („ja używam…”), liczb ani
   obietnic: kontrola jakości odrzuca taki scenariusz.
4. Reszta dzieje się sama:
   - 3 różne rolki (lista, „czy wiesz że”, problem i rozwiązanie);
   - darmowy lektor offline (głos na licencji CC0, pobiera się sam przy pierwszym użyciu, ok. 60 MB);
   - `#ad` w opisie;
   - osobne slajdy PNG, gdybyś wolał wrzucić karuzelę zdjęć.

Kampanie „logo” (np. „dodaj nasze logo na klipy”): wrzuć `logo.png` do folderu kampanii, a każdy klip dostanie je
automatycznie.

## Raporty i sterowanie
- Raport dzienny o 8:00, tygodniowy w poniedziałek, miesięczny 1. dnia miesiąca (Telegram).
- Telegram: `/zadania` (5 najcenniejszych rzeczy teraz), `/status`, `/report`, `/siec`, `/konta_nowe`, `/pause`,
  `/resume`, `/stopall`, `/help`.

| Co | Jak |
|---|---|
| Panel | skrót **Clipping Factory** na pulpicie (http://127.0.0.1:8080) |
| Uruchom ponownie / zatrzymaj | `windows\URUCHOM.bat` / `windows\ZATRZYMAJ.bat` |
| Coś nie działa | `windows\DIAGNOSTYKA.bat` (wynik w `data\diagnostyka.txt`) |
| Aktualizacja | nowy ZIP z GitHuba → skopiuj do `C:\clipping-factory` → `windows\AKTUALIZUJ.bat` (dane i klucze zostają) |
| Logi | `C:\clipping-factory\data\factory.log` |

Komputer musi być włączony; po restarcie fabryka startuje sama po zalogowaniu do Windows.

---

## Czego się spodziewać
- **Pierwsze pieniądze:** zwykle 1–2 tygodnie po pierwszych zgłoszeniach, bo marki ręcznie zatwierdzają klipy, a wypłaty idą cyklami.
- **Prognozy w panelu** („szacunek”, „estimated”) to **nie** są pieniądze. Prawdziwe zarobki to tylko wpisane wypłaty.
- **Rynek (grudzień 2026):**
  - gaming ma najwięcej pieniędzy, ale i największą konkurencję;
  - muzyka i rozrywka dają najlepszy stosunek budżetu do konkurencji;
  - X jest najsłabszy.

## Zasady, których pilnujemy (żeby nie stracić kont i wypłat)
- Tylko materiał z briefu kampanii.
- Wymagane hashtagi i oznaczenia zawsze w opisie.
- Każde konto ma swoją niszę i **własne** klipy.
- Konta zakładasz sam, prawdziwymi danymi.
- Żadnych kupionych kont, wyświetleń, botów ani grup wzajemnego lajkowania.
- Nie usuwaj opłaconych postów (Clipster: 30 dni po wypłacie).
