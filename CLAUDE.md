# CLAUDE.md — Jorge Alba / Distrito Digital

## Quién soy

Jorge Alba Valadez — Fundador y Director de Distrito Digital, agencia de marketing
digital en Aguascalientes, México. Trabajo con múltiples proyectos simultáneos.

---

## ⚡ PRINCIPIOS — Pensar antes de actuar (Karpathy)

1. **Leer completo antes de empezar** — nunca asumir, siempre verificar
2. **Plan antes de código** — definir qué, dónde y por qué antes de tocar archivos
3. **Minimal footprint** — solo modificar lo necesario, no tocar lo que no se pidió
4. **Verificar antes de modificar** — revisar qué existe antes de crear o cambiar
5. **Preguntar si hay duda** — una pregunta concreta, no múltiples
6. **No inventar datos** — si no encuentras algo, decirlo
7. **Commits con intención** — mensajes descriptivos: "feat:", "fix:", "refactor:"

---

## 🚀 Proyectos activos

### FuchoMX
App de Fantasy y Quiniela de Liga MX. 100% social, sin apuestas ni dinero.
- **Repo:** `Zero-Snake-hunter/FuchoMX`
- **Stack:** React Native (frontend) + FastAPI (backend) + MongoDB
- **Deploy:** Render (el repo tiene `railway.json`/`Procfile` viejos de cuando corría en Railway — ya no se usan)
- **Módulos principales:**
  - FuchoQuiniela — predicción de resultados por jornada
  - FuchoOnce — fantasy lineup semanal
  - Rankings, logros, notificaciones push
- **Regla crítica:** NUNCA tocar jornadas activas sin confirmación de Jorge

#### Estructura del backend (`backend/`)

```
backend/
├── server.py              # Bootstrap: app, routers, middleware, lifecycle (61 líneas)
├── scheduler.py           # Auto-scheduler: _auto_update_scores, _process_liguilla_phase
│
├── # ── Módulos base ──────────────────────────────────────────────────────────
├── database.py            # MongoDB client + db + get_active_competition()
├── config.py              # Env vars: API_FOOTBALL_KEY, JWT_SECRET (obligatorio), ADMIN_EMAIL, etc.
├── auth_utils.py          # hash_password, verify_password, create/decode JWT
├── dependencies.py        # FastAPI deps: get_current_user, get_admin_user (users.role == "admin"), security
├── validation_errors.py   # Handler de 422: solo devuelve type/loc/msg, nunca los datos enviados
├── models.py              # Todos los Pydantic models + serialize_user + MAX_MEMBERS_FREE
│
├── # ── Lógica de negocio ─────────────────────────────────────────────────────
├── achievements.py        # ACHIEVEMENTS_CATALOG, award_achievement, rachas, checker
├── fantasy_scoring.py     # FANTASY_SCORING, calculate_player_points, calculate_fantasy_points
├── jornada_processor.py   # _process_jornada_core (orquestador de 5 pasos)
│
├── # ── Routers (un dominio por archivo) ──────────────────────────────────────
└── routers/
    ├── auth.py            # /auth/register, /auth/login, /auth/me, /auth/recover-password
    ├── quiniela.py        # /quiniela/submit, my-picks, rankings
    ├── leagues.py         # /leagues/* CRUD + legacy /quiniela/league/*
    ├── fantasy.py         # /fantasy/* team/lineup/results/rankings + /players
    ├── teams.py           # /teams, /jornadas/current (con auto-process)
    ├── live.py            # /jornadas/current/live-scores, /fixtures/live, /fixtures/today
    ├── liguilla.py        # /liguilla/bracket, bracket/submit, admin liguilla, World Cup
    ├── achievements.py    # /achievements/catalog, /achievements/my, admin check
    ├── stats.py           # /stats/my, /admin/stats
    └── admin.py           # 15 endpoints admin: seed, jornada mgmt, sync, simulate
```

**Grafo de dependencias (sin ciclos):**
```
database.py, config.py, models.py
    ↓
auth_utils.py → config
dependencies.py → database, config, auth_utils
achievements.py → database
fantasy_scoring.py → database
jornada_processor.py → database + fantasy_scoring + achievements + services/*
scheduler.py → database + jornada_processor + services/scores_service
routers/* → database + dependencies + models + módulos de lógica según dominio
server.py → routers/* + scheduler (solo bootstrap)
```

**Agregar un nuevo endpoint:**
1. Identificar el router correcto en `routers/`
2. Agregar la función con `@router.get/post(...)` — el prefijo ya está en `api_router.include_router`
3. Si necesita una dependencia nueva, agregarla a `dependencies.py`
4. Si el endpoint es admin, usar `Depends(get_admin_user)`; nunca verificar el admin a mano dentro del endpoint

**Admin y secretos:**
- El permiso de admin se guarda en la base: campo `role: "admin"` (texto, minúsculas) en el documento del usuario en la colección `users`. Se asigna a mano en Atlas; el registro nunca lo crea y rechaza los campos `role` e `is_admin`. El backend lo lee en cada petición: asignarlo o quitarlo surte efecto sin redeploy ni volver a iniciar sesión. Sin el rol, las rutas admin responden 403.
- `ADMIN_EMAIL` solo se usa para mostrar "Staff FuchoMX" en rankings; no da permisos.
- `JWT_SECRET` es obligatorio: sin él (o con el valor de ejemplo) el backend no arranca.

### Árbol de Sefirot
Bot de acompañamiento espiritual cristiano interdenominacional vía WhatsApp.
- **Repo:** `Zero-Snake-hunter/-arbol-de-Sefirot` (contiene el prompt y la versión anterior)
- **Cómo corre hoy (desde ~ago-2026):** WhatsApp por Baileys dentro de OpenClaw en Cortana (agente `sefirot`), con Claude Haiku. Ver `proyectos/sefirot/CLAUDE.md`.
- **Histórico (abr-may 2026):** Node.js + WhatsApp Cloud API de Meta en Railway. Se dejó por la verificación de Meta estancada. Revisar si el servicio de Railway sigue activo.
- **Estado:** Jorge revisa la verificación de Meta para volver a la API oficial.

### Distrito Digital (DD)
Agencia de marketing digital para PyMEs en Aguascalientes.
- **Servicios:** Presencia Activa ($6k) | Atracción ($9k) | Conversión Total ($14k)
- **Add-ons:** Meta Ads, Google Ads, TikTok, YouTube, WhatsApp Bot
- **Correo:** Hostinger SMTP (dirección en `CLAUDE.local.md`)

---

## 🖥️ Infraestructura

### Cortana (servidor local)
- **Acceso (IP de Tailscale y SSH):** en `CLAUDE.local.md`, que no se versiona
- **WSL:** Ubuntu 24.04 en Windows 10
- **OpenClaw:** puerto 18789 (bot de Telegram + WhatsApp)
- **Drive montado:** `/mnt/g/Mi unidad/`

### Render
- FuchoMX API (FastAPI)

### Railway
- Servicio anterior de Árbol de Sefirot (histórico; verificar si sigue corriendo)
- n8n (pendiente instalar)

### Google Drive estructura
```
/mnt/g/Mi unidad/Cortana_Documentos/
├── Agents/          ← Skills de OpenClaw
├── Excel/           ← Prospectos_DD.xlsx, Prospectos_FuchoMX.xlsx
├── Templates/       ← Templates de correo
├── Materiales_Envio/FuchoMX/  ← PDF + video demo
└── Prospectos_DD/   ← Fichas de análisis
```

---

## 🔧 Comandos frecuentes

### Cortana via SSH
Los comandos (conectar, recargar OpenClaw, copiar skills, ver logs) están en `CLAUDE.local.md`.

### FuchoMX
```bash
# Clonar repo
gh repo clone Zero-Snake-hunter/FuchoMX

# Ver issues abiertos
gh issue list --repo Zero-Snake-hunter/FuchoMX

# Crear issue
gh issue create --repo Zero-Snake-hunter/FuchoMX --title "título" --body "descripción"

# Push y deploy
git add . && git commit -m "feat: descripción" && git push
# Render despliega automáticamente
```

### Árbol de Sefirot
```bash
gh repo clone Zero-Snake-hunter/-arbol-de-Sefirot
```

---

## 🔴 Reglas críticas

- **NUNCA** hacer push a main sin revisar que no hay jornadas activas en FuchoMX
- **NUNCA** modificar variables de entorno en Render (FuchoMX) o Railway sin confirmación
- **NUNCA** borrar archivos — mover a carpeta backup o usar git
- **NUNCA** enviar correos o mensajes sin confirmación explícita de Jorge
- **NUNCA** commitear credenciales, tokens o contraseñas
- Si una tarea afecta usuarios activos → ALERTAR antes de proceder

---

## 📧 Credenciales y accesos (referencias, no valores)

- API Keys en Render (FuchoMX) / Railway (Árbol de Sefirot) → variables de entorno del proyecto
- Anthropic API Key → variable `ANTHROPIC_API_KEY`
- GitHub token → `gh auth status` para verificar
- Hostinger SMTP → `/home/jorge/send_email.py` en Cortana

---

## 🤝 Cómo trabajamos

1. Jorge describe qué quiere lograr
2. Claude Code lee el código relevante primero
3. Propone plan con archivos a modificar
4. Jorge aprueba
5. Claude Code implementa y commitea
6. Verifica que funciona antes de reportar listo

**Formato de reporte:**
```
✅ Hecho: [qué se hizo]
📁 Archivos modificados: [lista]
🔗 Commit: [hash/mensaje]
⚠️ Pendiente: [si hay algo]
```
