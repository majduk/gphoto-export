# Deploying on k3s (Raspberry Pi) + Synology NAS (Synology Photos)

```mermaid
flowchart LR
    GD["Google Drive (Takeout)"] --> POD["Pod gphoto-export (rpi2)"]
    GH["ghcr.io/majduk/gphoto-export"] --> POD
    TS["Tailnet: https://gphoto.&lt;tailnet&gt;.ts.net"] --> POD
    POD -- "iSCSI: config 1Gi + staging 30Gi" --> NAS["Synology NAS (DS214j)"]
    POD -- "SMB: photo share → /photo/GooglePhotos" --> NAS
    NAS --> SP["Synology Photos / Immich External Library"]
```

| Component | Solution |
|---|---|
| Image | GitHub Actions → `ghcr.io/majduk/gphoto-export` (`amd64` + `arm64`) |
| Config / SQLite | PVC `iscsi` 1 Gi (`synology-csi`) – SQLite must not live on NFS/SMB |
| Staging / work dir | PVC `iscsi` 30 Gi – kept off Raspberry Pi SD cards |
| Photo library | `photo` share over **SMB** (`csi-driver-smb`), folder `GooglePhotos/YYYY/MM` |
| Local inbox | `/photos/_takeout_inbox` (for manually downloaded email Takeout ZIPs) |
| Google albums | XMP/IPTC keywords → Synology Photos tags (`ALBUM_LINK_MODE=tag`) |
| Web panel | Tailscale Ingress → `https://gphoto.<tailnet>.ts.net` |
| Scheduling | Preferred on `rpi2` (8 GB RAM) |

## Why SMB instead of NFS

DSM only triggers automatic Synology Photos indexing for files written over SMB, AFP, or
File Station. Files written over NFS do not appear in Synology Photos until a manual re-index.

Files are extracted and tagged on the iSCSI staging volume, then copied to the SMB share
under `.<name>.partial` and atomically renamed, so Synology Photos indexes each file once
with complete metadata.

## 1. Synology DSM setup (one-time)

1. *Control Panel → User → Create*: create a dedicated user (e.g. `gphotouser`) with
   **Read/Write access only to the `photo` share** and *No access* to everything else.
2. *Control Panel → File Services → SMB*: ensure SMB is enabled. Note that older DSM/DS214j
   units default to SMB 2.1 (`vers=2.1` in `deploy/k8s/storage.yaml`).

## 2. Install SMB CSI driver in k3s (one-time)

```bash
helm repo add csi-driver-smb https://raw.githubusercontent.com/kubernetes-csi/csi-driver-smb/master/charts
helm repo update
helm install csi-driver-smb csi-driver-smb/csi-driver-smb --namespace kube-system
kubectl -n kube-system rollout status ds/csi-smb-node
```

## 3. Deploy

```bash
# Copy manifests to a cluster node: scp -r deploy/k8s <node>:/tmp/gphoto-k8s
cd /tmp/gphoto-k8s
kubectl apply -f namespace.yaml
kubectl -n gphoto-export create secret generic gphoto-smb \
  --from-literal=username=gphotouser --from-literal=password='DSM_PASSWORD'
kubectl -n gphoto-export create secret generic gphoto-export \
  --from-literal=PANEL_PASSWORD="$(openssl rand -base64 18)"
kubectl apply -k .
kubectl -n gphoto-export rollout status deploy/gphoto-export
kubectl -n gphoto-export get ingress
```

## 4. Using the local inbox (e.g. initial full export via email)

If your Google Drive quota is too small for the initial full Takeout export:
1. Run Takeout with **Send download link via email** (`.zip`, 10 GB parts).
2. Copy the downloaded `takeout-*.zip` files to `\\<nas-ip>\photo\_takeout_inbox`.
3. Click **Sync now** in the panel (or wait for the next cycle). Once all parts finish
   processing, `gphoto-export` automatically finalizes deferred files and cleans up the inbox.

## 5. Home Assistant integration

- **MQTT Discovery** is pre-configured in `configmap.yaml` (`MQTT_HOST: mosquitto.default.svc.cluster.local`). The `gphoto-export` device and all its 13 sensors/buttons appear automatically under *Settings → Devices & Services → MQTT*.
- **Sidebar panel (Webpage Dashboard):**
  1. In Home Assistant go to *Settings → Dashboards → Add Dashboard → Webpage*.
  2. Set **URL** to `http://192.168.2.10:8085` (when accessing HA over LAN via `gphoto-export-lan` LoadBalancer) or `https://gphoto.<tailnet>.ts.net` (when accessing HA over Tailscale HTTPS).
  3. Set icon to `mdi:google-photos` and enable **Show in sidebar**.
  4. Both origins are allowed in `PANEL_FRAME_ANCESTORS` in `configmap.yaml`, with `PANEL_TRUST_NETWORK: "true"` (no Basic Auth prompt inside the iframe).

## 6. Operations

```bash
kubectl -n gphoto-export logs -f deploy/gphoto-export        # live logs
kubectl -n gphoto-export rollout restart deploy/gphoto-export # pull latest image
```
