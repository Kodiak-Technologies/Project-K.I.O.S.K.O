# Sistema de Respaldos y Restauración

**Autor:** Fabrizio
**Última revisión:** 28 noviembre 2026 — rama `fix/respaldos`

## Resumen rápido

| Pregunta | Respuesta |
|---|---|
| ¿Cuándo se hace? | Todos los días a las **3:00 a. m. hora Lima**, disparado por Cloud Scheduler. Además, a mano con el botón **"Generar respaldo ahora"** (solo ADMIN). |
| ¿Dónde se guarda? | Google Drive, carpeta `respaldos/AAAA/MM/`. Nombre: `tienda_sistema_AAAAMMDD_HHMMSS.sql` (hora Lima). |
| ¿Qué guarda? | Los **datos** de todas las tablas (no la estructura), menos `oauth_tokens`, `sesiones`, `respaldos` y `alembic_version`. |
| ¿Cuánto duran? | Respaldo de lunes a sábado: **7 días**. Respaldo de domingo: **28 días**. Fallidos: 7 días. En régimen hay ~10-11 archivos en Drive. |
| ¿Cuándo se borran? | En la misma llamada diaria de las 3:00 a. m., después de generar el del día: se borran los que ya vencieron (primero de Drive, luego el registro). |
| ¿Y si falla? | Queda un registro `FALLIDO`, llega un aviso por Telegram + correo + campana del sistema, y Cloud Scheduler reintenta 2 veces (cada 5-15 min). |
| ¿Cuesta? | $0: 1 job de Cloud Scheduler (3 gratis) + 1 petición diaria a Cloud Run (capa gratuita). El archivo vive en Drive. |

## 1. Por qué cambió (antes de `fix/respaldos`)

Antes había un bucle `asyncio` dentro del servidor (`main.py`) que, al arrancar, miraba si eran
las 3 a. m. en Lima y luego dormía 24 h exactas. Solo respaldaba si el servidor arrancaba
justo entre 3:00 y 3:59, y además Cloud Run apaga el servidor sin tráfico y le quita la CPU
fuera de las peticiones. Resultado: en producción la tabla `respaldos` estaba vacía.

Otros problemas que se corrigieron de paso:
- La limpieza borraba el registro **antes** que el archivo de Drive → archivos huérfanos.
- El volcado leía tabla por tabla sin transacción → podía salir inconsistente.
- El `.sql` incluía el refresh token de Drive y las sesiones en texto plano.
- Retención de solo 4 días.
- `scripts/backup.py`: un segundo sistema con `pg_dump` local que nadie ejecutaba (eliminado).

## 2. Flujo diario

```
03:00 Lima  Cloud Scheduler ──POST /tareas/diaria (X-Cron-Token)──▶ Cloud Run
                                                                    │
            1. ¿Ya hay un respaldo COMPLETADO hoy? ── sí ──▶ se omite (no duplica)
               │ no
               ▼
            2. Volcado .sql (REPEATABLE READ, read-only) → sube a Drive
               → fila COMPLETADO con expira_en = +7 d (domingo: +28 d)
               (si falla: fila FALLIDO + aviso Telegram/correo/campana)
            3. Limpieza: por cada respaldo con expira_en < ahora
               → borra en Drive → borra la fila (si Drive falla, se reintenta mañana)
            4. Purga notificaciones de más de 30 días
            5. Responde 200 (todo bien) o 500 (Cloud Scheduler reintenta)
```

Ejemplo de calendario (hoy = miércoles 31):

| Respaldo | Día | Expira | ¿Está en Drive hoy? |
|---|---|---|---|
| 25 al 31 | lun–mié | +7 días | Sí (los 7 diarios) |
| 29 | domingo | +28 días | Sí |
| 22, 15, 8 | domingos | +28 días | Sí (semanales) |
| 1 | domingo | venció el 29 | No |
| 24 y anteriores (no domingo) | — | ya vencieron | No |

## 3. Archivos

| Capa | Archivo | Qué hace |
|---|---|---|
| Dominio | `domain/retencion_respaldos.py` | Regla 7 diarios + 4 semanales (`calcular_expiracion`, `inicio_del_dia`) |
| Dominio | `domain/ports/generador_respaldo_port.py` | Port del volcado |
| Dominio | `domain/ports/respaldo_repository_port.py` | Port del repositorio (alineado con la implementación) |
| Aplicación | `application/ejecutar_respaldo_usecase.py` | Volcar → subir → registrar; idempotente por día; aviso si falla |
| Aplicación | `application/limpiar_respaldos_usecase.py` | Borra vencidos: Drive primero, fila después |
| Aplicación | `application/descargar_respaldo_usecase.py` | Descarga desde Drive (404 si no existe) |
| Infra | `infrastructure/adapters/database/asyncpg_generador_respaldo.py` | Volcado con asyncpg (sin `pg_dump`) |
| Infra | `infrastructure/http/tareas_router.py` | `POST /tareas/diaria` protegido con `X-Cron-Token` |
| Infra | `infrastructure/http/respaldos_router.py` | `GET /respaldos`, `POST /respaldos`, `GET /respaldos/{id}/descargar` |
| Script | `scripts/crear-cron-respaldo.ps1` | Crea/actualiza el job de Cloud Scheduler |
| Script | `scripts/restaurar_respaldo.py` | Restauración manual desde Drive |

## 4. Endpoints

| Método | Ruta | Quién | Descripción |
|---|---|---|---|
| GET | `/respaldos` | ADMIN | Listado paginado |
| POST | `/respaldos` | ADMIN | Genera un respaldo ahora (aunque ya haya uno hoy). `201` con el respaldo; `502` si falló (queda la fila FALLIDO) |
| GET | `/respaldos/{id}/descargar` | ADMIN | Descarga el `.sql` desde Drive |
| POST | `/tareas/diaria` | Cloud Scheduler (`X-Cron-Token`) | Respaldo + limpieza + purga de notificaciones. `401` token inválido, `503` sin `CRON_TOKEN` |
| GET | `/drive/status`, `/drive/auth-url`, `/drive/callback` | — | Autorización de Google Drive |

## 5. El archivo `.sql`

Generado por `asyncpg_generador_respaldo.py`, solo datos:
1. `DELETE` de cada tabla en orden inverso de FK.
2. `INSERT` fila por fila. Las columnas con FK a su propia tabla (p. ej. `usuarios.deleted_by`)
   se insertan en NULL y se completan con `UPDATE`.
3. `setval` de cada secuencia (se omiten las de tablas vacías).

**Una sentencia por línea.** Los textos con saltos de línea o barras invertidas se escriben como
`E'...'` (`\n`, `\r`, `\\`). Antes se escribían tal cual y el restore, que leía línea por línea,
partía esos `INSERT` y abortaba (la BD de pruebas tiene ~6.500 textos así).

El orden de las tablas se calcula de las FK reales de la BD (`pg_constraint`), así que incluye
tablas nuevas sin tocar ninguna lista. La contraseña de `DATABASE_URL` se decodifica (`%40` → `@`)
igual que hace SQLAlchemy.

Tablas **excluidas**:
- `oauth_tokens`: el refresh token de Drive no debe vivir en el propio Drive, y restaurar uno
  viejo desconectaría Drive.
- `sesiones`: tras restaurar, todos vuelven a iniciar sesión.
- `respaldos`: el historial es de la BD viva.
- `alembic_version`: la versión del esquema la maneja Alembic.

## 6. Restaurar

Operación destructiva: **reemplaza todos los datos** de la BD a la que apunta el `.env`.

```powershell
cd backend
python -m scripts.restaurar_respaldo                                 # interactivo (pide confirmación)
python -m scripts.restaurar_respaldo tienda_sistema_20261128_030004.sql  # directo, SIN confirmación
```

Qué hace, dentro de una transacción (si algo falla, `ROLLBACK` y la BD queda como estaba):
1. `SET LOCAL session_replication_role = 'replica'`: no se disparan FKs ni triggers de usuario
   (inmutabilidad de bitácora, historial de precios, comprobantes…), así que el orden no importa
   y funciona con tablas que el script no conoce. Se revierte solo al terminar la transacción.
2. Vacía todas las tablas **excepto** `respaldos`, `oauth_tokens` y `alembic_version`.
3. Ejecuta los `INSERT`/`UPDATE`/`setval` del archivo en lotes de 500 (salta los de las tablas
   preservadas, por si el archivo es anterior a este cambio). Las sentencias se separan respetando
   comillas, así que también restaura respaldos viejos con saltos de línea dentro de los textos.
4. En `respaldos` y `oauth_tokens` conserva el `usuario_id` si ese usuario existe en el respaldo;
   si no, lo pone en NULL.

Probado contra la BD de pruebas (≈57.500 sentencias, ~90 s desde local): las 30 tablas quedan
idénticas (conteo + md5 por tabla) y sin FKs rotas.

Requisitos: el esquema ya creado (`alembic upgrade head`), `.env` con `DATABASE_URL`,
`GOOGLE_DRIVE_CLIENT_ID`, `GOOGLE_DRIVE_CLIENT_SECRET`, y Drive autorizado (token en `oauth_tokens`).

## 7. Configuración en producción

Ver `backend/DEPLOY.md` §7: `CRON_TOKEN` en `.env` → subir secreto y desplegar →
`scripts/crear-cron-respaldo.ps1` (o crear el job desde la consola web).

## 8. Decisiones

| Decisión | Justificación |
|---|---|
| Disparador externo (Cloud Scheduler) en vez de bucle interno | Cloud Run apaga/estrangula el proceso; Cloud Scheduler es exacto, reintenta y es gratis con 1 job |
| Token compartido en header en vez de OIDC | El servicio es `--allow-unauthenticated`; un header secreto es simple de validar y de rotar |
| Idempotente por día (fecha Lima) | Los reintentos de Cloud Scheduler no duplican respaldos |
| Volcar y subir **antes** de escribir la fila | No quedan filas `PENDIENTE` colgadas si el proceso muere a la mitad |
| Expiración calculada al crear | La limpieza es un simple `expira_en < ahora` y la UI muestra la fecha real |
| Volcado propio en vez de `pg_dump` | El `pg_dump` de la imagen puede ser más viejo que el Postgres de Supabase |
| Restauración como script, no endpoint | Es destructiva: mejor fuera de la API |
