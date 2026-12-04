# Wdrożenie na klaster k3s (Raspberry Pi) + DS214j

```mermaid
flowchart LR
    GD["Google Drive (Takeout)"] --> POD["Pod gphoto-export (rpi2)"]
    GH["ghcr.io (obraz arm64)"] --> POD
    TS["Tailnet: https://gphoto.&lt;tailnet&gt;.ts.net"] --> POD
    POD -- "iSCSI: config 1Gi + staging 30Gi" --> NAS["DS214j 192.168.2.207"]
    POD -- "NFS: /volume1/GooglePhotos" --> NAS
```

| Element | Rozwiązanie |
|---|---|
| Obraz | GitHub Actions → `ghcr.io/<owner>/gphoto-export` (amd64 + arm64) |
| Config / SQLite | PVC `iscsi` 1 Gi (synology-csi) |
| Staging ZIP | PVC `iscsi` 30 Gi – nie na kartach SD |
| Biblioteka | statyczny PV NFS `192.168.2.207:/volume1/GooglePhotos` |
| Panel | Ingress `tailscale` → `https://gphoto.<tailnet>.ts.net` |
| Węzeł | preferowany `rpi2` (8 GB RAM) |

## 1. DS214j – udział i NFS (jednorazowo)

1. *Panel sterowania → Folder udostępniony → Utwórz*: `GooglePhotos` na `volume1`.
2. *Panel sterowania → Usługi plików → NFS*: włącz NFS (v3 wystarczy).
3. *Folder udostępniony → GooglePhotos → Edytuj → Uprawnienia NFS → Utwórz*:
   - Nazwa hosta/IP: `192.168.2.0/24` (lub osobno .11, .12, .13)
   - Uprawnienia: **Odczyt/zapis**
   - Squash: **Mapuj wszystkich użytkowników na admin**
   - Zabezpieczenia: `sys`, zaznacz *Zezwalaj na połączenia z portów nieuprzywilejowanych*

   Dzięki mapowaniu na admina UID w kontenerze nie musi zgadzać się z użytkownikiem DSM.

## 2. Takeout

Jak w [README](../README.md#2-cykliczny-eksport-takeout), rozmiar części: **10 GB**
(biblioteka ~30 GB → 3 części; staging 30 Gi wystarcza z zapasem).

## 3. Obraz

Każdy push na `main` buduje i publikuje obraz (`.github/workflows/build.yml`).
Po pierwszym buildzie: GitHub → *Packages → gphoto-export → Package settings →
Change visibility → Public* (albo dodaj `imagePullSecret`).

## 4. Wdrożenie

```bash
# na rpi1 (kubectl skonfigurowany)
git clone https://github.com/majduk/gphoto-export.git && cd gphoto-export/deploy/k8s
kubectl apply -f namespace.yaml
kubectl -n gphoto-export create secret generic gphoto-export \
  --from-literal=PANEL_PASSWORD="$(openssl rand -base64 18)"
kubectl apply -k .
kubectl -n gphoto-export rollout status deploy/gphoto-export
kubectl -n gphoto-export get ingress    # adres https://gphoto.<tailnet>.ts.net
kubectl -n gphoto-export get secret gphoto-export -o jsonpath='{.data.PANEL_PASSWORD}' | base64 -d; echo
```

Dalej: panel → wgraj `client_secret.json` → *Zaloguj w Google* → wklej adres `http://localhost:8080/...`.

## 5. Utrzymanie

```bash
kubectl -n gphoto-export logs -f deploy/gphoto-export        # dziennik
kubectl -n gphoto-export rollout restart deploy/gphoto-export # nowa wersja obrazu (:latest)
```

Aktualizacja = push do repo → build → `rollout restart`.
