# Badanie: własny program do klipowania czy do tworzenia własnych rolek/shortsów?

Stan: grudzień 2026. Źródła są na końcu. Większość liczb pochodzi od samych platform albo z blogów branżowych, więc to
szacunki, nie audytowane dane.

## Ile płaci 1000 wyświetleń

| Model zarobku | Stawka za 1000 wyświetleń | 100 tys. wyświetleń daje | Warunki |
|---|---|---|---|
| **Kampanie klipowe** (Content Rewards, Vyro, Clipster) | mediana ok. **$1,00–1,50** (dane Content Rewards, 700+ kampanii); Vyro do $3 | **ok. $100–150** (minus 10% prowizji) | od pierwszego dnia, bez progów obserwujących; płaci marka |
| Kampanie UGC / faceless / pokazy slajdów | mediana ok. $1,30–1,50 (UGC z twarzą ok. $2) | ok. $130–150 | nowa treść o produkcie marki, zwykle bez twarzy, slajdy |
| Własne shortsy, YouTube (podział z reklam) | **$0,03–0,10**, w USA do ok. $0,33 | **$3–10** | YPP; masowe, powtarzalne treści AI tracą monetyzację („inauthentic content”) |
| Własne filmy, TikTok Creator Rewards | ok. $0,40–1,00 | $40–100 | tylko filmy > 1 min, oryginalne, konto musi spełnić progi programu |
| Własne rolki, Instagram | brak stałej wypłaty za wyświetlenia (bonusy zakończone, tylko na zaproszenie) | ok. $0 | — |

**Wniosek 1.** Za wyświetlenie kampanie klipowe płacą **10–30 razy więcej niż YouTube Shorts**, 1,5–3 razy więcej
niż TikTok Creator Rewards, i to od pierwszego posta. Własne rolki zarabiają realnie dopiero na dużym koncie, przez
reklamy, afiliację i umowy z markami. To kilka miesięcy budowania zasięgu, zanim cokolwiek wpłynie.

**Wniosek 2.** Masowo generowane rolki AI to dziś największe ryzyko. YouTube wprost odbiera monetyzację za
„powtarzalne, szablonowe, masowo produkowane” treści, a na TikToku i tak liczą się tylko oryginalne filmy powyżej
minuty. Klipy do kampanii nie mają tego problemu, bo marka sama płaci za zasięg swojego materiału.

**Wniosek 3.** Średnio zatwierdzony klip w kampanii to ok. **6,7 tys. wyświetleń i ok. $7,90** (dane Content Rewards,
kampanie z 20+ zatwierdzonymi klipami). Zarobek rośnie z **liczbą i jakością klipów**, czyli dokładnie z tym, co daje
własny silnik: zero kosztu za klip (zamiast kredytów Crayo) i lepszy montaż (więcej wyświetleń na klip).

**Wniosek 4.** Sprzedaż programu jako SaaS (jak OpusClip, szac. ok. $20 mln przychodu) to osobny biznes. Wymaga
marketingu i wsparcia, a ceny spadają, bo CapCut, Adobe i Canva dają klipowanie w pakiecie. Silnik zostaje
napisany tak, żeby dało się go kiedyś wydzielić, ale to nie jest priorytet.

## Decyzja
1. **Teraz: własny silnik klipów „ClipForge”** do kampanii klipowych. To nasz główny przychód: najwyższa stawka za
   wyświetlenie, brak kosztu za klip i lepszy montaż dla retencji. Dotychczasowy silnik i Crayo zostają jako
   rezerwa i grupa kontrolna w teście A/B.
2. **Następnie: moduł „rolek do kampanii”** (pokazy slajdów i faceless dla marek). Stawki takie same jak za
   klipowanie, a materiał nie wymaga długiego źródła wideo. Daje drugi strumień kampanii (ok. 77 kampanii
   slajdowych i 222 UGC według indeksu Content Rewards).
3. **Nie robimy** farmy własnych shortsów AI pod podział z reklam: najniższa stawka i największe ryzyko blokady
   monetyzacji.

## Co ma robić ClipForge (pod retencję, czyli pod wyświetlenia)
Na podstawie praktyk twórców. Twardych badań w tym obszarze jest mało, więc każda funkcja przechodzi test A/B
na naszych własnych wynikach (fabryka ma już do tego moduł eksperymentów):
- **Wycinanie ciszy i „yyy/eee”** (jump cuty): szybsze tempo, krótszy klip, wyższy odsetek obejrzeń do końca.
- **Kadr podążający za mówiącym**, wyliczany osobno dla każdego ujęcia, zamiast jednego stałego kadru.
- **Przybliżenia (punch-in)** na co drugim ujęciu: klasyczny montaż utrzymujący uwagę.
- **Animowane napisy słowo po słowie** z wyróżnieniem słów kluczowych. Dużo osób ogląda bez dźwięku.
- **Hak na pierwsze 3 sekundy** (tytuł na górze) i **pasek postępu**.

## Stan wdrożenia (sesja 10)
ClipForge v2 jest w kodzie (`factory/engine/`) i od teraz jest **domyślnym silnikiem klipów**:
- `cuts.py` wycina pauzy dłuższe niż 0,35 s i samotne „um/uh/yyy/eee”, zostawiając 60 ms zapasu wokół słów. Nie
  skraca klipu poniżej minimum kampanii: wtedy tnie tylko coraz dłuższe pauzy.
- `framing.py` szuka twarzy osobno w każdym ujęciu. Jest jedna osoba: kadr 9:16 idzie za nią, a co drugie ujęcie
  dostaje przybliżenie 1,12×. Są dwie osoby albo nie ma twarzy: rozmyte tło jak w v1.
- `captions.py`: grupy po 1–3 słowa wskakują z animacją, aktywne słowo jest żółte i powiększone, liczby/kwoty/słowa
  emocji są zielone. Na górze 3-sekundowy hak, na dole pasek postępu.
- `render.py`: całość w jednym przebiegu FFmpeg (trim/concat), głośność -14 LUFS.

Zabezpieczenia:
- Każdy błąd v2 automatycznie renderuje klip starym silnikiem (v1), więc żaden klip nie przepada.
- `CLIP_ENGINE=v1` w `.env` wymusza stary silnik, `CLIP_ENGINE=v2` nowy.

Eksperyment A/B „engine” (ClipForge vs v1) startuje sam:
- Klipy dzielone są 50/50 aż do zebrania 12 publikacji na stronę.
- Wygrywa wyższa mediana wyświetleń i ten silnik zostaje na stałe (flaga `pref_engine`).

Test na syntetycznym materiale: z 24 s klipu z pauzami wycięto 8,7 s (36%), 10 ujęć, render ~16 s.

Poprawki (sesja 10b):
- Kadr płynnie podąża za osobą, która przesuwa się w trakcie ujęcia. Sprawdzone na prawdziwym zdjęciu twarzy
  przesuwanym po kadrze 1080p.
- Cięcia trafiają w najcichsze 10 ms, więc nie ucinają sylab.
- Hak mieści się w 1–3 liniach.
- Tempo montażu (słowa/s, % wyciętego czasu) jest analizowane w raportach wzrostu.
- ClipForge renderuje szybciej niż v1: 8 s wobec 10,6 s na tym samym fragmencie.

## Klipy bez mowy: muzyka, występy, gry (sesja 13)
W aktywnej bazie (109 kampanii) jest 21 kampanii muzycznych, 9 z gier i 2 „Sound Campaign”. Cięcie na zdaniach się
do nich nie nadaje (Whisper na muzyce zgaduje słowa), więc ClipForge ma osobny tryb:
- wykrywa drop/refren z głośności, „gęstości” dźwięku i skoku energii;
- śledzi rytm (tempo całego utworu + programowanie dynamiczne). Na 4 prawdziwych utworach (CC) tempo zgadza
  się z biblioteką librosa w 100% okien, a uderzenia w 98–100% w trzech z nich (folk z gitarą: 61%);
- klip zaczyna się uderzenie przed dropem i kończy na końcu taktu, ujęcia zmieniają się co 2 takty;
- dźwięk jest jednym ciągłym fragmentem, a QC sprawdza, czy cięcia leżą na takcie (`cut_on_beat`).

## Klipy ze streamów i gier (sesja 14)
W aktywnej bazie ~30 kampanii to gry i streamy (12 Streamer, 9 Gaming, 2 GTA, Twitch, Roblox). Niemal wszystkie to
streamy z kamerką: maratony GTA 6, Fortnite, IShowSpeed, Lacy, Dylan Page. Standardem na TikToku jest układ
„kamerka na górze, gra na dole”, więc ClipForge go teraz robi:
- znajduje ramkę kamerki: stała, mała twarz i trwałe krawędzie overlayu na tle zmieniającej się gry;
- składa klip 9:16, a gdy brief tego wymaga („must show Dylan”), QC sprawdza, czy streamer jest widoczny.

## Moduł rolek marek (sesja 11)
Zbudowany (`factory/reels/`). Fabryka bierze teraz kampanie „slideshows”, „ugc-faceless” i „logo”.
W bieżącej bazie to 17 kampanii, które wcześniej były pomijane.
- Rolki powstają wyłącznie z faktów z briefu i pakietu marki. Brak fałszywych opinii i zmyślonych liczb pilnuje
  obowiązkowa kontrola QC.
- Lektor jest darmowy i offline, a opis zawsze zawiera `#ad`.

## Źródła
- [Content Rewards: How Much Do Clippers Make](https://contentrewards.com/articles/how-much-do-clippers-make)
- [Content Rewards: Clipping Data, Nov 2026 (707 kampanii)](https://contentrewards.com/articles/clipping-data)
- [Content Rewards: Clipping Pay Rate Index (Dec 2026)](https://contentrewards.com/articles/clipping-pay-rate-index)
- [Content Rewards: UGC CPM Rates (Nov 2026)](https://contentrewards.com/articles/ugc-cpm-rates)
- [Content Rewards: Types of Clipping Campaigns](https://contentrewards.com/articles/types-of-clipping-campaigns)
- [OpusClip: Vyro vs Whop Content Rewards](https://www.opus.pro/blog/vyro-vs-whop)
- [vidIQ: YouTube Shorts Monetization 2026](https://vidiq.com/blog/post/youtube-shorts-monetization/)
- [AIR Media-Tech: YouTube Shorts RPM 2026](https://air.io/en/monetization/what-rpm-can-you-expect-from-shorts-in-2026)
- [Influencer Marketing Hub: TikTok Creator Rewards RPM](https://influencermarketinghub.com/tiktok-creator-rewards/)
- [Influencer Marketing Hub: How Much Does TikTok Pay](https://influencermarketinghub.com/how-much-does-tiktok-pay/)
- [Instagram: Bonuses (invite-only)](https://creators.instagram.com/bonuses)
- [TechCrunch: YouTube clarifies policies around AI slop](https://techcrunch.com/2026/07/20/youtube-clarifies-policies-around-ai-slop-and-upsetting-videos/)
- [Tubefilter: YouTube inauthentic content policy update](https://www.tubefilter.com/2026/07/13/youtube-inauthentic-content-monetization-policy-update/)
- [Sacra: OpusClip revenue estimate](https://sacra.com/c/opusclip/)
- [Castmagic: OpusClip pricing 2026](https://www.castmagic.io/blog/opus-clip-pricing)
- [dev.to: Hook engineering, first 3 seconds](https://dev.to/bulkdl/hook-engineering-the-science-of-the-first-3-seconds-in-short-form-video-2026-2jp9) (anegdotyczne)
