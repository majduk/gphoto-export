# Wdrożenie na klaster k3s (Raspberry Pi) + DS214j z Synology Photos

```mermaid
flowchart LR
    GD["Google Drive (Takeout)"] --> POD["Pod gphoto-export (rpi2)"]
    GH["ghcr.io/majduk/gphoto-export"] --> POD
    TS["Tailnet: https://gphoto.&lt;tailnet&gt;.ts.net"] --> POD
    POD -- "iSCSI: config 1Gi + staging 30Gi" --> NAS["DS214j 192.168.2.207"]
    POD -- "SMB: udział photo → /photo/GooglePhotos" --> NAS
    NAS --> SP["Synology Photos (przestrzeń współdzielona)"]
```

| Element | Rozwiązanie |
|---|---|
| Obraz | GitHub Actions → `ghcr.io/majduk/gphoto-export` (amd64 + arm64) |
| Config / SQLite | PVC `iscsi` 1 Gi (synology-csi) |
| Staging ZIP + obróbka plików | PVC `iscsi` 30 Gi – nie na kartach SD |
| Biblioteka | udział `photo` przez **SMB** (csi-driver-smb), folder `GooglePhotos/RRRR/MM` |
| Albumy Google | tagi XMP/IPTC → tagi w Synology Photos (`ALBUM_LINK_MODE=tag`) |
| Panel | Ingress `tailscale` → `https://gphoto.<tailnet>.ts.net` |
| Węzeł | preferowany `rpi2` (8 GB RAM) |

## Dlaczego SMB, a nie NFS

DSM uruchamia indeksowanie Synology Photos tylko dla plików zapisanych przez SMB, AFP
lub File Station. **Plików zapisanych przez NFS Synology Photos nie zobaczy**, dopóki
ręcznie nie uruchomisz ponownego indeksowania. Dlatego udział `photo` montujemy przez SMB.

Dodatkowo aplikacja rozpakowuje i taguje pliki na stagingu (iSCSI), a do biblioteki
kopiuje je pod nazwą `.<plik>.partial` i dopiero potem zmienia nazwę. Synology Photos
widzi więc tylko kompletne pliki z gotowymi metadanymi i indeksuje każdy z nich raz.

## 1. DS214j (jednorazowo)

1. *Panel sterowania → Użytkownik → Utwórz*: użytkownik **`gphoto-export`** z silnym hasłem.
   Uprawnienia: **Odczyt/zapis tylko do udziału `photo`**, „Brak dostępu” do pozostałych.
   W *Aplikacje* możesz zabronić wszystkiego oprócz SMB.
2. *Panel sterowania → Usługi plików → SMB*: SMB włączone. W *Zaawansowane* ustaw
   maksymalny protokół SMB3 (minimalny SMB2).

Twoje obecne zdjęcia w `/photo` pozostają nietknięte. Aplikacja zapisuje tylko do
`/photo/GooglePhotos` i nie sprawdza duplikatów względem istniejących zdjęć.

## 2. Takeout

Jak w [README](../README.md#2-cykliczny-eksport-takeout), rozmiar części: **10 GB**
(biblioteka ~30 GB → 3 części; staging 30 Gi wystarcza z zapasem).

## 3. Sterownik SMB w klastrze (jednorazowo)

```bash
helm repo add csi-driver-smb https://raw.githubusercontent.com/kubernetes-csi/csi-driver-smb/master/charts
helm repo update
helm install csi-driver-smb csi-driver-smb/csi-driver-smb --namespace kube-system
kubectl -n kube-system rollout status ds/csi-smb-node
```

## 4. Wdrożenie

```bash
# na węzłach nie ma gita – skopiuj manifesty z komputera: scp -r deploy/k8s rpi1:/tmp/gphoto-k8s
cd /tmp/gphoto-k8s
kubectl apply -f namespace.yaml
kubectl -n gphoto-export create secret generic gphoto-smb \
  --from-literal=username=gphoto-export --from-literal=password='HASŁO_UŻYTKOWNIKA_DSM'
kubectl -n gphoto-export create secret generic gphoto-export \
  --from-literal=PANEL_PASSWORD="$(openssl rand -base64 18)"
kubectl apply -k .
kubectl -n gphoto-export rollout status deploy/gphoto-export
kubectl -n gphoto-export get ingress    # adres https://gphoto.<tailnet>.ts.net
kubectl -n gphoto-export get secret gphoto-export -o jsonpath='{.data.PANEL_PASSWORD}' | base64 -d; echo
```

Dalej: panel → wgraj `client_secret.json` → *Zaloguj w Google* → wklej adres `http://localhost:8080/...`.

## 5. Albumy w Synology Photos

Każde zdjęcie z albumu Google dostaje tag z nazwą albumu (np. `Wakacje 2024`), a osoby
oznaczone w Google – tagi z imionami. W Synology Photos:
*Albumy → Utwórz → Album warunkowy → Tagi → wybierz tag*. Album aktualizuje się sam,
gdy przybywa zdjęć. Aby odróżnić tagi albumów od innych, ustaw np. `ALBUM_TAG_PREFIX: "Album: "`.

> Synology Photos czyta tagi ze zdjęć (JPEG/HEIC/PNG). W plikach wideo tag jest zapisywany
> tylko w XMP i może nie być widoczny w Synology Photos.

## 6. Utrzymanie

```bash
kubectl -n gphoto-export logs -f deploy/gphoto-export        # dziennik
kubectl -n gphoto-export rollout restart deploy/gphoto-export # nowa wersja obrazu (:latest)
```
