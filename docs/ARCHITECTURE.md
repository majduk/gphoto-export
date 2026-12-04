# gphoto-export – architektura rozwiązania

## 1. Cel

Automatyczna, cykliczna kopia biblioteki Zdjęć Google (pliki oryginalne + metadane)
na lokalny dysk Synology NAS, bez udziału użytkownika po jednorazowej konfiguracji.

## 2. Kluczowe ograniczenie: brak API do całej biblioteki

Od **31 marca 2025** Google usunęło zakresy `photoslibrary.readonly` / `photoslibrary`
z Google Photos Library API. Aplikacje firm trzecich widzą wyłącznie zdjęcia, które
same wgrały, a Picker API wymaga ręcznego wybierania zdjęć w przeglądarce. Dodatkowo
pliki pobierane przez API miały usuwane dane GPS.

**Jedyna oficjalna, w pełni automatyczna ścieżka pobrania całej biblioteki to
Google Takeout z cyklicznym eksportem do Google Drive.** Na tym opiera się rozwiązanie:

| Kryterium | Library API | Picker API | **Takeout → Drive (wybrane)** |
|---|---|---|---|
| Cała biblioteka | ❌ (od 03.2025) | ❌ ręczny wybór | ✅ |
| Automatyzacja | ❌ | ❌ | ✅ (eksport co 2 mies. przez rok) |
| Oryginały + GPS | ❌ GPS usuwany | ❌ GPS usuwany | ✅ |
| Metadane (opis, osoby, ulubione) | częściowo | częściowo | ✅ pliki JSON |
| Albumy | ✅ | ❌ | ✅ foldery |

> Takeout nie jest przyrostowy – każdy eksport zawiera **całą** bibliotekę. Aplikacja
> deduplikuje treść, więc kolejne eksporty dogrywają tylko nowe pliki.

## 3. Widok ogólny

```mermaid
flowchart LR
    GP["Zdjęcia Google"] -- "Takeout: eksport co 2 mies." --> GD["Google Drive /Takeout/*.zip"]
    subgraph NAS["Synology NAS – Container Manager"]
        subgraph APP["kontener gphoto-export"]
            WEB["Panel WWW (FastAPI)"]
            SCH["Harmonogram"]
            DRV["Drive client (pobieranie z wznawianiem, MD5)"]
            TKO["Procesor Takeout (ZIP, dopasowanie JSON)"]
            META["ExifTool (zapis metadanych)"]
            IMP["Importer (deduplikacja, Library, Albums)"]
            DB[("SQLite /config/state.db")]
        end
        LIB["/photos/Library/RRRR/MM"]
        ALB["/photos/Albums/nazwa (hardlinki)"]
        SP["Synology Photos (opcjonalnie)"]
    end
    GD -- "Drive API (OAuth)" --> DRV
    SCH --> DRV --> TKO --> META --> IMP
    IMP --> LIB
    IMP --> ALB
    LIB -.indeksowanie.-> SP
    WEB --- DB
    IMP --- DB
```

## 4. Przepływ synchronizacji

```mermaid
sequenceDiagram
    participant S as Harmonogram
    participant D as Drive API
    participant P as Procesor
    participant L as Biblioteka NAS
    S->>D: lista plików takeout-*.zip
    D-->>S: części eksportów (id, rozmiar, md5)
    loop każda nowa część (najstarsze eksporty najpierw)
        S->>D: pobierz (Range – wznawianie)
        S->>S: weryfikacja MD5
        S->>P: przetwórz ZIP
        P->>P: indeksuj wszystkie *.json części
        P->>P: dla każdego pliku: czy (rozmiar, CRC32, nazwa) już znane?
        alt znany
            P->>L: tylko dopisz album (hardlink)
        else nowy, JSON znaleziony
            P->>L: rozpakuj, zapisz metadane, umieść w Library/RRRR/MM
        else nowy, brak JSON (może być w kolejnej części)
            P->>P: odłóż do kolejki "deferred"
        end
        P->>S: usuń ZIP ze stagingu
    end
    S->>P: eksport kompletny (brak nowych części przez N godzin)
    P->>L: przetwórz "deferred" z pełnym indeksem JSON
    S->>D: (opcjonalnie) usuń ZIP-y z Drive
```

### Dlaczego strumieniowo, część po części

Eksport wielkości biblioteki (np. 500 GB) dzielony jest na części 2/10/50 GB. Gdyby
najpierw pobrać i rozpakować wszystko, NAS potrzebowałby 2× rozmiaru biblioteki
wolnego miejsca. Format ZIP ma centralny katalog (CRC32 + rozmiar każdego pliku),
dzięki czemu:

1. duplikaty z poprzednich eksportów są pomijane **bez rozpakowywania**,
2. nowe pliki są wypakowywane pojedynczo, prosto do biblioteki,
3. szczytowe zużycie miejsca ≈ 1 część ZIP + pliki odroczone.

## 5. Dopasowanie plików JSON (najtrudniejsza część Takeout)

Takeout zapisuje metadane w osobnych plikach JSON, których nazwy są niespójne:

| Plik multimedialny | Plik JSON |
|---|---|
| `IMG_1234.jpg` | `IMG_1234.jpg.json` / `IMG_1234.jpg.supplemental-metadata.json` |
| `IMG_1234(1).jpg` | `IMG_1234.jpg(1).json` / `IMG_1234.jpg.supplemental-metadata(1).json` |
| `IMG_1234-edited.jpg` | JSON oryginału |
| `IMG_1234.MP4` (Live Photo) | `IMG_1234.HEIC.json` |
| bardzo długa nazwa | nazwa JSON obcięta do 51 znaków (`...supplemental-me.json`) |

Strategia (moduł `app/matcher.py`): zamiast zgadywać nazwę JSON, aplikacja **czyta
pole `title`** z każdego JSON w folderze (oryginalna nazwa pliku) i numer duplikatu
`(n)` z nazwy JSON, a następnie dopasowuje kaskadowo:
dokładny tytuł → bez sufiksu „-edited/-edytowane” → prefiks obciętej nazwy →
ten sam rdzeń z innym rozszerzeniem (Live Photo) → prefiks nazwy JSON.

## 6. Metadane

Źródło: `photoTakenTime`, `geoData`/`geoDataExif`, `description`, `people[]`,
`favorited`. Zasada: **nie nadpisujemy danych już obecnych w pliku** (Takeout zwykle
zachowuje oryginalny EXIF), uzupełniamy tylko braki.

| Dane | Zdjęcia (JPEG/HEIC/PNG/…) | Wideo (MP4/MOV) |
|---|---|---|
| Data wykonania | `DateTimeOriginal`, `CreateDate`, `OffsetTimeOriginal` | `QuickTime:CreateDate` (UTC), `Keys:CreationDate` |
| GPS | `GPSLatitude/Longitude/Altitude` | `Keys:GPSCoordinates` |
| Opis | `XMP-dc:Description`, `IPTC:Caption-Abstract` | `Keys:Description` |
| Osoby | `XMP-iptcExt:PersonInImage`, `XMP-dc:Subject` | – |
| Ulubione | `XMP:Rating=5` | – |
| Zawsze | mtime pliku = data wykonania | mtime pliku = data wykonania |

Pełny surowy JSON jest dodatkowo przechowywany w bazie (`media.json`) oraz – opcjonalnie –
jako plik obok zdjęcia (`WRITE_JSON_SIDECARS=true`).

## 7. Układ danych na NAS

```
/volume1/GooglePhotos            ← jeden udział, montowany w kontenerze jako /photos
├── Library/2024/07/IMG_1234.jpg ← jedyna fizyczna kopia
└── Albums/Wakacje 2024/IMG_1234.jpg ← hardlink (0 B dodatkowego miejsca)
```

> **Hardlinki działają tylko w obrębie jednego montowania.** Dlatego `Library` i `Albums`
> muszą być podkatalogami **tego samego** wolumenu Dockera. Przy błędzie `EXDEV`
> aplikacja automatycznie przechodzi na kopiowanie (z ostrzeżeniem).
>
> Synology Photos traktuje hardlinki jak osobne pliki – jeśli indeksuje zarówno
> `Library`, jak i `Albums`, zdjęcia pojawią się podwójnie na osi czasu. Dla Synology Photos
> służy tryb **`ALBUM_LINK_MODE=tag`**: nazwa albumu trafia do `XMP-dc:Subject` i
> `IPTC:Keywords`, a w Synology Photos tworzy się z tych tagów albumy warunkowe.
>
> Indeksowanie Synology Photos uruchamia się tylko dla zapisów przez SMB/AFP/File Station
> (nie NFS). Pliki są przygotowywane na stagingu i trafiają do biblioteki jako
> `.<nazwa>.partial` → `rename`, więc indeksator widzi wyłącznie kompletne pliki.
> Wdrożenie na k3s: [DEPLOY-K3S.md](DEPLOY-K3S.md).

## 8. Stan i odporność

SQLite (`/config/state.db`) przechowuje:

- `parts` – części ZIP z Drive i ich status (`new → downloaded → processed`),
- `exports` – zestawy eksportu i ich kompletność,
- `set_json` – indeks JSON danego eksportu (przetrwa restart kontenera),
- `media` + `media_alias` – zaimportowane pliki (BLAKE2b treści, ścieżka, metadane),
- `albums` – przynależność do albumów,
- `deferred` – pliki czekające na JSON z kolejnych części.

Każdy krok jest idempotentny: przerwane pobieranie wznawia się od ostatniego bajtu
(nagłówek `Range`), przerwane przetwarzanie ZIP zaczyna się od nowa, a deduplikacja
gwarantuje brak podwójnych plików. Pliki trafiają do biblioteki atomowo
(`.tmp` → `os.replace`).

## 9. Bezpieczeństwo

- OAuth 2.0, zakres `drive.readonly` (lub `drive`, tylko gdy włączone usuwanie z Drive).
- Refresh token w `/config/token.json` (uprawnienia 600), nigdy w logach.
- Panel chroniony hasłem (HTTP Basic, `PANEL_PASSWORD`); przeznaczony do LAN – nie
  wystawiać do internetu bez reverse proxy z HTTPS (DSM → Login Portal → Reverse Proxy).
- Kontener uruchamiany jako nieuprzywilejowany użytkownik DSM (`user: UID:GID`).

## 10. Świadome ograniczenia

- Częstotliwość wyznacza Google: cykliczny Takeout to 6 eksportów co 2 miesiące –
  po roku harmonogram trzeba odnowić (panel przypomina o tym).
- Eksport na Drive zużywa limit miejsca konta Google; przy braku miejsca Takeout się nie
  powiedzie. Opcja `DELETE_FROM_DRIVE=true` zwalnia miejsce po imporcie.
- Usunięcia w Zdjęciach Google **nie** są odwzorowywane (to kopia zapasowa, nie lustro).
- Obsługiwany jest tylko format `.zip` (wymagany dostęp swobodny do archiwum).
