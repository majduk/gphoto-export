# gphoto-export

[![build](https://github.com/majduk/gphoto-export/actions/workflows/build.yml/badge.svg)](https://github.com/majduk/gphoto-export/actions/workflows/build.yml)

Obraz: `ghcr.io/majduk/gphoto-export:latest` (linux/amd64, linux/arm64) · Licencja: [MIT](LICENSE)

Automatyczna kopia **Zdjęć Google** (oryginały + metadane + albumy) na **Synology NAS**.
Działa jako kontener w Container Manager, z prostym panelem WWW.

> **Dlaczego Takeout, a nie API?** Od 31.03.2025 Google Photos API nie daje dostępu do całej
> biblioteki (tylko zdjęcia wgrane przez aplikację lub wybrane ręcznie), a pliki z API nie mają
> danych GPS. Jedyna oficjalna, automatyczna droga to cykliczny Google Takeout na Google Drive.
> Szczegóły: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Jak to działa

1. Google Takeout co 2 miesiące wrzuca archiwa `takeout-*.zip` na Twój Google Drive.
2. Aplikacja (co `POLL_INTERVAL_MINUTES`) wykrywa nowe archiwa, pobiera je z wznawianiem i weryfikacją MD5.
3. Z każdego ZIP-a wypakowuje tylko **nowe** pliki (duplikaty z poprzednich eksportów są pomijane bez rozpakowywania),
   dopasowuje pliki JSON z metadanymi i zapisuje je w EXIF/XMP (data, GPS, opis, osoby, ulubione).
4. Pliki trafiają do `Library/RRRR/MM/`, albumy odwzorowywane są jako hardlinki w `Albums/<nazwa>/`
   (bez zajmowania dodatkowego miejsca).

## Instalacja

> **Wdrożenie na Kubernetes/k3s** (np. gdy NAS nie obsługuje Dockera, jak DS214j):
> [docs/DEPLOY-K3S.md](docs/DEPLOY-K3S.md). Poniżej wariant z Container Manager na Synology.

### 1. Projekt w Google Cloud (jednorazowo, ~5 min)

1. https://console.cloud.google.com/ → utwórz projekt (np. `gphoto-export`).
2. **APIs & Services → Library** → włącz **Google Drive API**.
3. **OAuth consent screen**: typ *External*, uzupełnij nazwę i e-mail, dodaj zakres
   `.../auth/drive.readonly`, dodaj siebie jako *Test user*.
4. **Ważne:** kliknij **Publish app** (status *In production*). W trybie *Testing* refresh token
   wygasa po 7 dniach i synchronizacja przestanie działać. Weryfikacja przez Google nie jest
   potrzebna do użytku prywatnego – przy logowaniu zobaczysz ostrzeżenie „Google nie zweryfikował
   tej aplikacji” → *Zaawansowane* → *Przejdź do…*.
5. **Credentials → Create credentials → OAuth client ID** → typ **Desktop app** → pobierz JSON.

### 2. Cykliczny eksport Takeout

https://takeout.google.com/ → *Odznacz wszystko* → zaznacz tylko **Zdjęcia Google** →
*Następny krok*:

- Metoda: **Dodaj do Dysku**
- Częstotliwość: **Eksportuj co 2 miesiące przez rok**
- Typ pliku: **.zip** (format .tgz nie jest obsługiwany), rozmiar: **10 GB** lub **50 GB**

> Eksport zajmuje miejsce na Google Drive. Jeśli miejsca brakuje, ustaw `DELETE_FROM_DRIVE=true`.
> Po roku harmonogram Takeout wygasa – panel przypomni o tym, gdy przez 75 dni nie pojawi się nowy eksport.

### 3. Synology

1. Zainstaluj **Container Manager** (Centrum pakietów).
2. Utwórz udział `GooglePhotos` oraz katalogi `docker/gphoto-export/config` i `docker/gphoto-export/staging`.
   Staging potrzebuje wolnego miejsca ≈ rozmiar jednej części ZIP + kilka GB.
3. Skopiuj ten katalog na NAS, np. do `/volume1/docker/gphoto-export/app`.
4. Skopiuj `.env.example` jako `.env` i ustaw co najmniej `PANEL_PASSWORD`.
5. Sprawdź UID/GID użytkownika (SSH: `id twoj_uzytkownik`) i wpisz w `docker-compose.yml` (`user:`).
6. Container Manager → **Projekt** → **Utwórz** → ścieżka do katalogu z `docker-compose.yml` → *Zbuduj i uruchom*.

   lub przez SSH:
   ```bash
   cd /volume1/docker/gphoto-export/app
   sudo docker compose up -d --build
   ```

### 4. Połączenie konta

1. Otwórz `http://<adres-NAS>:8080`, zaloguj się (`PANEL_USER`/`PANEL_PASSWORD`).
2. Wgraj pobrany `client_secret.json`.
3. Kliknij **Zaloguj w Google**, wyraź zgodę. Przeglądarka przejdzie na
   `http://localhost:8080/oauth/callback?...` – strona może się nie otworzyć, to normalne.
   **Skopiuj cały adres z paska** i wklej go w panelu → *Zakończ logowanie*.
4. Synchronizacja startuje automatycznie.

## Konfiguracja

Wszystkie opcje są w [.env.example](.env.example). Najważniejsze:

| Zmienna | Domyślnie | Opis |
|---|---|---|
| `PANEL_PASSWORD` | – | hasło do panelu (wymagane w praktyce) |
| `POLL_INTERVAL_MINUTES` | `360` | jak często sprawdzać Drive |
| `DRIVE_FOLDER_NAME` | `Takeout` | folder z archiwami na Drive (puste = cały Drive) |
| `DELETE_FROM_DRIVE` | `false` | usuwaj archiwa po imporcie (wymaga ponownego połączenia konta) |
| `ALBUM_LINK_MODE` | `hardlink` | `hardlink` / `symlink` / `copy` / `tag` / `none` |
| `ALBUM_TAG_PREFIX` | – | prefiks tagów albumów w trybie `tag` |
| `LIBRARY_LAYOUT` | `{year}/{month}` | struktura katalogów biblioteki |
| `EXPORT_STABLE_HOURS` | `6` | po ilu godzinach bez nowych części eksport jest kompletny |
| `WRITE_JSON_SIDECARS` | `false` | zapisuj oryginalny JSON obok pliku |

### Synology Photos

- Ustaw `LIBRARY_DIR` wewnątrz udziału `photo` (np. `/photos/GooglePhotos` przy montowaniu `photo` jako `/photos`).
- Ustaw `ALBUM_LINK_MODE=tag`: albumy Google stają się tagami, z których w Synology Photos
  tworzysz *albumy warunkowe*. Hardlinki dawałyby każde zdjęcie podwójnie na osi czasu.
- Zapisuj przez **SMB lub lokalnie**, nie przez NFS – plików zapisanych przez NFS
  Synology Photos nie zaindeksuje automatycznie.

## Wynik na dysku

```
/volume1/GooglePhotos
├── Library
│   ├── 2023/08/IMG_20230812_101500.jpg
│   ├── 2024/07/PXL_20240714_183002.mp4
│   └── Unknown/…            ← pliki bez żadnej daty
└── Albums
    └── Wakacje 2024/PXL_20240714_183002.mp4   ← hardlink
```

## Rozwiązywanie problemów

| Objaw | Przyczyna / rozwiązanie |
|---|---|
| „Nie udało się odświeżyć tokenu” po tygodniu | aplikacja OAuth w trybie *Testing* → *Publish app*, połącz ponownie |
| „Hardlink niemożliwy” w logu | `Library` i `Albums` w różnych montowaniach – zamontuj wspólny katalog |
| „Za mało miejsca w /data/staging” | zwolnij miejsce lub wybierz w Takeout mniejsze części (10 GB) |
| Brak nowych eksportów | harmonogram Takeout wygasł (po roku) lub brak miejsca na Drive |
| Pliki „bez JSON” | normalne dla części plików (np. zrzuty ekranu) – data brana z EXIF / folderu roku |

Dziennik: panel → *Dziennik* lub `/volume1/docker/gphoto-export/config/gphoto-export.log`.

## Testy

```bash
sudo docker compose run --rm --no-deps gphoto-export python -m pytest -q tests
```
