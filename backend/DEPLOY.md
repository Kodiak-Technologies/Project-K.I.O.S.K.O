# Despliegue del Backend — Google Cloud Run

Backend FastAPI del sistema **KIOSKO**. Se construye con **Cloud Build**, la imagen se
guarda en **Artifact Registry** y corre en **Cloud Run**. La base de datos es **Supabase**
(conexión directa por `asyncpg`; **no** usa Cloud SQL).

> ⚠️ **Nunca** pongas valores de secretos (password de la BD, `SECRET_KEY`, tokens, `SMTP_PASS`)
> en este archivo ni en `cloudbuild.yaml`. Los secretos viven en **Secret Manager** y en tu
> `.env` local (que está en `.gitignore` y no se sube a GitHub).

---

## Producción de la tienda (`minimarket`): empieza aquí

La tienda que está en uso corre en este entorno. Las secciones 0 a 6 describen **otros**
proyectos de Google Cloud: no copies sus comandos para publicar la tienda.

| Recurso | Valor |
|---|---|
| Página (Vercel) | https://minimarket-gules.vercel.app |
| Backend (Cloud Run) | https://minimarket-478141463591.us-west1.run.app |
| Proyecto GCP / región / servicio | `minimarket-oeste-5164` / `us-west1` / `minimarket` |
| Imágenes | `us-west1-docker.pkg.dev/minimarket-oeste-5164/kiosko/minimarket:<AAAAMMDD-HHMMSS>` |
| Secretos | Secret Manager, prefijo `minimarket-` |
| Base de datos | Supabase, `us-west-2` (session mode, puerto 5432) |

**Frontend:** Vercel lo publica solo al subir cambios a `main`.

**Backend:** es manual. Con los cambios ya en `main` y una cuenta de `gcloud` con acceso al
proyecto, desde la raíz del repo (bash):

```bash
git fetch
D=$(mktemp -d)
git archive origin/main backend | tar -x -C "$D"
rm -f "$D/backend/app.db"
IMG=us-west1-docker.pkg.dev/minimarket-oeste-5164/kiosko/minimarket:$(date +%Y%m%d-%H%M%S)
gcloud builds submit "$D/backend" --tag "$IMG" --project=minimarket-oeste-5164
gcloud run deploy minimarket --image="$IMG" --region=us-west1 --project=minimarket-oeste-5164
curl https://minimarket-478141463591.us-west1.run.app/health/db
```

Lo último debe responder `{"status":"ok"}`. Así se publica exactamente lo que hay en `main` y se
conservan las variables, los secretos y el reinicio automático (§8) del servicio.

> ⚠️ **No uses `cloudbuild.yaml` (§1)** para la tienda: despliega `kiosko-backend` en otro proyecto.
>
> ⚠️ **No uses `scripts/desplegar.ps1` (§0) sin revisar antes tu `.env`**: sube esos valores a
> producción y quita los que falten. Si tu `DATABASE_URL` local es de otra base, la tienda
> quedaría conectada a esa.

**Si la página no deja entrar:** abre `/health/db` del backend. Si no responde `ok`, el servidor no
llega a la base: debería reiniciarse solo en unos 2 minutos (§8). Los errores se ven con:

```bash
gcloud run services logs read minimarket --region=us-west1 --project=minimarket-oeste-5164 --limit=50
```

---

## Datos del entorno (otro proyecto, no la tienda)

| Recurso | Valor |
|---|---|
| Proyecto GCP | `project-e4ebe808-25e7-4d10-844` |
| Región | `us-west2` |
| Servicio Cloud Run | `kiosko-backend` |
| Repo Artifact Registry | `kiosko` (formato Docker) |
| Secretos (Secret Manager) | 14 secretos (core + todo el Módulo D + `CRON_TOKEN`). Ver mapeo en §3 |
| Service Account del build | `1049232196871-compute@developer.gserviceaccount.com` |
| URL pública | https://kiosko-backend-1049232196871.us-west2.run.app |

> La **cuenta** que despliega debe tener permisos de owner/editor en el proyecto
> (se usó `kodiak.technologies.team@gmail.com`).

---

## 0. Deploy completo con un script (recomendado)

`scripts/desplegar.ps1` toma **todas** las variables del `.env` y hace todo: secretos →
build → deploy. Usa el proyecto activo de `gcloud` (o `-Project ID`). Desde `backend/`:

```powershell
.\scripts\desplegar.ps1 -DryRun    # muestra el plan sin subir nada
.\scripts\desplegar.ps1 -Setup     # 1ra vez en un proyecto nuevo (APIs, repo, permisos)
.\scripts\desplegar.ps1            # redeploy normal
```

- Servicio por defecto: `minimarket-backend` (cambia con `-Service`). Secretos e imagen llevan
  ese prefijo (`minimarket-database-url`, …), así conviven con otros servicios del mismo
  proyecto GCP sin pisarse. Se niega a sobrescribir un servicio que no creó él.
- Las claves sensibles van a Secret Manager (solo agrega versión si el valor cambió).
- `ENVIRONMENT`, `CORS_*` y `GOOGLE_DRIVE_REDIRECT_URI` van como env vars. La redirect URI
  se calcula con la URL real del servicio; los `CORS_*` salen del `.env` si están, si no se
  usan localhost + el regex de Vercel.
- `SECRET_KEY` de ejemplo (`change-me`) → genera una aleatoria la 1ra vez y luego la conserva.
- Reemplaza todas las variables del servicio: lo que no esté en el `.env` se quita.

Despliegue junto a la BD (Supabase `aws-1-us-west-2` = Oregón → Cloud Run `us-west1`):

```powershell
.\scripts\desplegar.ps1 -Project minimarket-oregon-9669 -Service minimarket -Region us-west1 `
  -ModoSesion -MinInstancias 1 -MaxInstancias 1
```

- `-ModoSesion`: el `DATABASE_URL` pasa del pooler 6543 (transaction) al 5432 (session) solo
  en el servicio; `session.py` detecta el puerto y activa el caché de consultas (1 viaje en
  vez de 2). El `.env` local no cambia.
- `-MaxInstancias 1`: en session mode cada instancia ocupa hasta 5 de los 15 clientes del pooler.
- `-PrefijoSecretos` / `-RegionRepo`: para no compartir secretos con otro servicio del mismo
  proyecto y para usar un repo de imágenes de otra región.

---

## 1. Redeploy (el caso más común)

Cada vez que cambias código del backend y quieres publicarlo. La infraestructura
(repo, secretos, permisos, servicio) **ya existe**, así que es un solo comando.

```bash
gcloud config set project project-e4ebe808-25e7-4d10-844
```

```bash
cd backend
gcloud builds submit --config=cloudbuild.yaml .
```

Eso construye la imagen, la sube y actualiza el servicio Cloud Run con la nueva versión.
Sube el código de tu **working directory** (no necesita commit previo).

Al terminar, verifica:

```bash
curl https://kiosko-backend-1049232196871.us-west2.run.app/health
```

Debe responder `{"status":"ok"}`.

---

## 2. Orígenes de CORS

El backend acepta orígenes de dos fuentes, ambas en el `--set-env-vars` de `cloudbuild.yaml`:

- `CORS_ORIGINS` (substitución `_CORS_ORIGINS`): lista de orígenes fijos separados por coma,
  **sin espacios**. Aquí van `localhost` y cualquier dominio propio.
- `CORS_ORIGIN_REGEX`: patrón que acepta todos los subdominios de Vercel del proyecto. Se usa
  porque la URL de *deployment* de Vercel cambia en cada deploy (`minimarket-<hash>-...`).
  Valor actual: `https://minimarket-[a-z0-9-]+\.vercel\.app`

Para cambiarlos, edita esas líneas en `cloudbuild.yaml` y haz el redeploy del paso 1.

El valor de `_CORS_ORIGINS` lleva comas, por eso `cloudbuild.yaml` usa el delimitador `^@@^`
en `--set-env-vars` (si no, gcloud parte el valor por la coma). Para pasarlo por línea de
comando sin editar el archivo:

```bash
gcloud builds submit --config=cloudbuild.yaml "--substitutions=^@@^_CORS_ORIGINS=http://localhost:5173,http://localhost:5174" .
```

---

## 3. Actualizar secretos

**Todo el Módulo D** (core + Drive + Telegram + SMTP) vive como secreto en Secret Manager y se
carga desde tu `.env`. Solo quedan como env vars en `cloudbuild.yaml` los valores **específicos
del entorno** (que en tu `.env` local apuntan a otra cosa): `ENVIRONMENT`, `CORS_ORIGINS`,
`CORS_ORIGIN_REGEX` y `GOOGLE_DRIVE_REDIRECT_URI` (usa la URL de prod, no `localhost:8000`).

Mapeo `.env` → Secret Manager (14 secretos):

| Clave en `.env` | Secreto | |
|---|---|---|
| `DATABASE_URL` | `kiosko-database-url` | core |
| `SECRET_KEY` | `kiosko-secret-key` | core |
| `GOOGLE_DRIVE_CLIENT_ID` | `kiosko-drive-client-id` | Drive |
| `GOOGLE_DRIVE_CLIENT_SECRET` | `kiosko-drive-client-secret` | Drive |
| `GOOGLE_DRIVE_FOLDER_ID` | `kiosko-drive-folder-id` | Drive |
| `TELEGRAM_BOT_TOKEN` | `kiosko-telegram-bot-token` | Telegram |
| `TELEGRAM_CHAT_ID` | `kiosko-telegram-chat-id` | Telegram |
| `SMTP_HOST` | `kiosko-smtp-host` | Correo |
| `SMTP_PORT` | `kiosko-smtp-port` | Correo |
| `SMTP_USER` | `kiosko-smtp-user` | Correo |
| `SMTP_PASS` | `kiosko-smtp-pass` | Correo |
| `CORREO_REMITENTE` | `kiosko-correo-remitente` | Correo |
| `CORREO_DESTINO` | `kiosko-correo-destino` | Correo |
| `CRON_TOKEN` | `kiosko-cron-token` | Respaldo diario (§7) |

> `GOOGLE_DRIVE_REDIRECT_URI` **no** está en la tabla a propósito: es específico del entorno
> (prod ≠ localhost). Vive en `--set-env-vars` de `cloudbuild.yaml`.

### 3.a — En bloque desde el `.env` (recomendado)

`scripts/subir-secretos.ps1` lee esas 14 claves de tu `.env` y sube cada una como **nueva
versión** (`:latest`) — sobrescribe el valor viejo, crea el secreto si no existe, no imprime
valores y escribe sin salto de línea final (el `\n` que rompe `DATABASE_URL`). Desde `backend/`:

```powershell
.\scripts\subir-secretos.ps1
```

Salta con aviso (`SALTO`) las claves que no estén en tu `.env`. **Ojo:** si una clave se salta,
su secreto no se crea y el deploy fallará al referenciarlo — asegúrate de tener las 14 en el `.env`.

Para subir **y** rodar una revisión nueva en un solo paso (los secretos solo aplican en una
revisión nueva del servicio):

```powershell
.\scripts\subir-secretos.ps1 -Redeploy
```

> **Primera vez tras mover el Módulo D a secretos:** no uses `-Redeploy` (hace `--update-secrets`,
> que choca con las env vars viejas del servicio). Sube los secretos con el script **sin**
> `-Redeploy` y luego haz un **deploy completo** (`gcloud builds submit`, §1): ese usa
> `--set-secrets`/`--set-env-vars` que **reemplazan** todo y dejan el estado limpio. De ahí en
> adelante `-Redeploy` ya sirve para rotaciones.

Si agregas un secreto nuevo, añádelo al mapeo `$MAP` del script **y** al `--set-secrets` de
`cloudbuild.yaml`.

### 3.b — Un secreto suelto (manual)

Para cambiar uno solo **sin dejar el valor en el historial** y **sin salto de
línea final** (un `\n` extra rompe la connection string), en PowerShell:

```powershell
"PEGA_AQUI_EL_VALOR" | Out-File -NoNewline -Encoding ascii "$env:TEMP\secret.txt"
gcloud secrets versions add kiosko-database-url --data-file="$env:TEMP\secret.txt"
Remove-Item "$env:TEMP\secret.txt"
```

Cambia `kiosko-database-url` por `kiosko-secret-key` según corresponda.

Agregar una versión del secreto **no** actualiza el servicio en ejecución: hay que rodar una
revisión nueva. Para aplicar solo el cambio de secreto sin reconstruir la imagen:

```bash
gcloud run services update kiosko-backend --region=us-west2 --update-secrets=DATABASE_URL=kiosko-database-url:latest
```

Para `kiosko-secret-key` es igual, cambiando el par: `--update-secrets=SECRET_KEY=kiosko-secret-key:latest`.
(El redeploy completo del paso 1 también toma la versión `:latest`.)

> **Módulo D** (Drive/Telegram/SMTP): **todos** sus valores van como secretos (`--set-secrets`)
> y se cargan desde el `.env` con el script de §3.a — ver la tabla de mapeo. La única excepción
> es `GOOGLE_DRIVE_REDIRECT_URI`, que es específica del entorno: vive en `--set-env-vars` con la
> URL de prod (`.../drive/callback`) y debe estar registrada como *Authorized redirect URI* en el
> cliente OAuth de Google Cloud. **Módulo B** (Supabase Storage) aún no se despliega.

---

## 4. Setup inicial desde cero (solo para un proyecto GCP nuevo)

Si algún día se monta en otro proyecto GCP. En el proyecto actual **esto ya está hecho**.

```bash
gcloud auth login
```

```bash
gcloud config set project TU_PROJECT_ID
```

Habilitar APIs:

```bash
gcloud services enable cloudbuild.googleapis.com run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com
```

Crear el repo de imágenes:

```bash
gcloud artifacts repositories create kiosko --repository-format=docker --location=us-west2 --description="Docker KIOSKO Backend"
```

Crear los secretos (vacíos) y luego cargar sus valores con el método del paso 3:

```bash
gcloud secrets create kiosko-database-url --replication-policy="automatic"
```

```bash
gcloud secrets create kiosko-secret-key --replication-policy="automatic"
```

**Permisos IMPORTANTES** — el build corre como la *compute service account*
(`PROJECT_NUMBER-compute@developer.gserviceaccount.com`), **no** la `@cloudbuild...`.
A ESA cuenta hay que darle los roles (reemplaza `PROJECT_NUMBER` y `PROJECT_ID`):

```bash
gcloud projects add-iam-policy-binding PROJECT_ID --member="serviceAccount:PROJECT_NUMBER-compute@developer.gserviceaccount.com" --role="roles/logging.logWriter"
```

```bash
gcloud projects add-iam-policy-binding PROJECT_ID --member="serviceAccount:PROJECT_NUMBER-compute@developer.gserviceaccount.com" --role="roles/artifactregistry.writer"
```

```bash
gcloud projects add-iam-policy-binding PROJECT_ID --member="serviceAccount:PROJECT_NUMBER-compute@developer.gserviceaccount.com" --role="roles/run.admin"
```

```bash
gcloud projects add-iam-policy-binding PROJECT_ID --member="serviceAccount:PROJECT_NUMBER-compute@developer.gserviceaccount.com" --role="roles/secretmanager.secretAccessor"
```

```bash
gcloud iam service-accounts add-iam-policy-binding PROJECT_NUMBER-compute@developer.gserviceaccount.com --member="serviceAccount:PROJECT_NUMBER-compute@developer.gserviceaccount.com" --role="roles/iam.serviceAccountUser"
```

Después, el primer deploy es igual que el redeploy (paso 1).

---

## 5. Verificación y troubleshooting

Ver la URL del servicio:

```bash
gcloud run services describe kiosko-backend --region=us-west2 --format="value(status.url)"
```

Ver logs del último build (usa el BUILD_ID que imprime `submit`):

```bash
gcloud builds log BUILD_ID
```

Ver logs del servicio en ejecución (errores y tracebacks):

```bash
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="kiosko-backend" AND severity>=WARNING' --limit=40 --freshness=1h --format="value(timestamp,textPayload)"
```

**Errores ya vistos y su causa:**

| Síntoma | Causa | Solución |
|---|---|---|
| `docker ... exited with non-zero status: 125` | Tag inválido por `$SHORT_SHA` vacío en submit manual | Usar `$BUILD_ID` (ya aplicado) |
| `... does not have storage.objects.get` / `permission to write logs` | Roles puestos en la SA equivocada | Dárselos a la **compute SA** (paso 4) |
| Deploy falla en healthcheck / "container failed to listen on PORT" | Dockerfile con puerto fijo `8000` | `CMD` usa `${PORT:-8080}` (ya aplicado) |
| `Bad syntax for dict arg` con la coma de CORS | gcloud parte el valor por la coma | Usar el delimitador `^@@^` (ver paso 2) |
| El front en Vercel da error de CORS | El origen no está en `CORS_ORIGINS` ni matchea `CORS_ORIGIN_REGEX` | Agregarlo y redeployar (paso 2) |
| `500` en endpoints que usan BD; log `asyncpg.exceptions.InvalidCatalogNameError: database "postgres\n"` | Salto de línea `\n` al final del secreto `DATABASE_URL` (creado con `echo`/`Out-File` sin `-NoNewline`) | Recrear el secreto sin newline (paso 3) y rodar revisión nueva. Nota: `/health` **no** detecta esto porque no toca BD |

---

## 6. Archivos de despliegue

| Archivo | Para qué |
|---|---|
| `cloudbuild.yaml` | Define los 3 pasos: build → push → deploy |
| `scripts/crear-cron-respaldo.ps1` | Crea/actualiza el job de Cloud Scheduler del respaldo diario (§7) |
| `Dockerfile` | Imagen Python 3.11 + FastAPI; escucha en `$PORT` |
| `.gcloudignore` | Qué **no** sube `gcloud builds submit` (evita `.venv`, `.env`, credenciales) |
| `.dockerignore` | Qué **no** entra en la imagen (`COPY . .`) |

`.env`, `.env.*` y `*-credentials.json` están en `.gitignore` y en los dos `.ignore`:
**nunca** salen del equipo ni entran a la imagen. En producción esos valores llegan por
`--set-secrets` y `--set-env-vars` (ver `cloudbuild.yaml`).

---

## 7. Respaldo diario de la BD (Cloud Scheduler)

El respaldo **no** corre dentro del servidor: Cloud Run lo apaga cuando no hay tráfico y le
quita la CPU fuera de las peticiones, así que un temporizador interno nunca llegaba a las 3 AM.
En su lugar, **Cloud Scheduler** llama una vez al día a `POST /tareas/diaria` con el header
`X-Cron-Token`. Ese endpoint:

1. Vuelca la BD a un `.sql` y lo sube a Drive (`respaldos/AAAA/MM/`). Si hoy ya hay uno
   `COMPLETADO`, no genera otro (los reintentos no duplican).
2. Borra los respaldos vencidos (primero en Drive, luego el registro).
3. Purga las notificaciones de más de 30 días.

Si algo falla responde `500`: Cloud Scheduler reintenta (2 veces, cada 5–15 min) y llega un
aviso por Telegram/correo. Detalle del sistema: `docs/CAMBIOS-FABRIZIO/SISTEMA_RESPALDOS.md`.

**Costo:** 1 job de Cloud Scheduler (3 gratis por cuenta de facturación) + 1 petición diaria a
Cloud Run (capa gratuita). El archivo vive en Google Drive, no en Google Cloud → **$0**.

### 7.a — Configuración (una sola vez, desde `backend/`)

1. Genera una clave y ponla en tu `.env` como `CRON_TOKEN=...`:

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. Súbela y despliega (elige el camino que uses para desplegar):

   ```powershell
   .\scripts\subir-secretos.ps1 -Redeploy      # camino cloudbuild.yaml (kiosko-backend)
   .\scripts\desplegar.ps1                     # camino script completo (toma todo el .env)
   ```

   > Sin el secreto `kiosko-cron-token`, `gcloud builds submit --config=cloudbuild.yaml` **falla**
   > (lo referencia en `--set-secrets`). Haz el paso 1–2 antes del próximo deploy por ese camino.

3. Crea el job (lee `CRON_TOKEN` del `.env` y la URL real del servicio):

   ```powershell
   .\scripts\crear-cron-respaldo.ps1 -DryRun   # ver qué hará
   .\scripts\crear-cron-respaldo.ps1           # kiosko-backend en us-west2 (por defecto)
   # otro servicio/proyecto:
   .\scripts\crear-cron-respaldo.ps1 -Project ID -Service minimarket -Region us-west1
   ```

   Si cambias `CRON_TOKEN`, vuelve a correr los pasos 2 y 3 (el script actualiza el job existente).

### 7.b — Alternativa sin terminal (consola web)

Consola de Google Cloud → **Cloud Scheduler** → **Crear trabajo**:

| Campo | Valor |
|---|---|
| Nombre | `kiosko-respaldo-diario` |
| Región | la del servicio (p. ej. `us-west2`) |
| Frecuencia | `0 3 * * *` |
| Zona horaria | `America/Lima` |
| Tipo de destino | HTTP |
| URL | `https://<url-del-servicio>/tareas/diaria` |
| Método HTTP | `POST` |
| Encabezado | `X-Cron-Token` = el valor de `CRON_TOKEN` |
| Plazo del intento | `5m` |
| Reintentos máximos | `2` (espera mínima `5m`, máxima `15m`) |

### 7.c — Probar y vigilar

```powershell
gcloud scheduler jobs run kiosko-respaldo-diario --location=us-west2
```

Luego mira la pantalla **Respaldos** (o Drive → `respaldos/AAAA/MM/`). En la consola de Cloud
Scheduler aparece el resultado de cada ejecución. Respuestas del endpoint:

| Código | Significado |
|---|---|
| `200` | Todo bien (incluye "OMITIDO": ya había un respaldo de hoy) |
| `401` | El header `X-Cron-Token` no coincide con `CRON_TOKEN` del servicio |
| `500` | Falló algún paso (el JSON de respuesta dice cuál); revisa Drive autorizado |
| `503` | El servicio no tiene `CRON_TOKEN` configurado |

---

## 8. Reinicio automático si se pierde la base de datos

`GET /health` solo dice que el servidor está encendido. `GET /health/db` responde `503` si la
instancia no logra llegar a la base en 10 s. Cloud Run lo consulta con una *liveness probe*: tras 4
fallos seguidos (unos 2 minutos) reinicia la instancia, que arranca con conexiones nuevas.

Se configura una vez por servicio y se conserva en los deploys siguientes (primero hay que
desplegar una imagen que ya tenga `/health/db`; si no, la probe recibe 404 y reinicia en bucle):

```bash
gcloud run services update minimarket --region=us-west1 --project=ID \
  --liveness-probe=httpGet.path=/health/db,httpGet.port=8080,initialDelaySeconds=30,periodSeconds=30,timeoutSeconds=15,failureThreshold=4
```

Para quitarla: `--liveness-probe=""`. Antes de volver a una imagen anterior a este cambio, quítala.

Si la que está caída es Supabase, reiniciar no lo arregla: la instancia se seguirá reiniciando
hasta que la base vuelva. Revisa <https://status.supabase.com> y los logs (`no es alcanzable`).
