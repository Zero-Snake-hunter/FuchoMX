#!/bin/bash
# Seed inicial de producción — FuchoMX
# Uso:
#   BASE_URL=https://<backend>/api ADMIN_EMAIL=<correo-admin> ADMIN_PASSWORD=<password> \n#     bash seed_production.sh
#
# Requisito: los pasos 3-5 necesitan que el usuario admin tenga role="admin"
# en la base. El registro (paso 1) NO asigna ese rol: se escribe a mano en
# Atlas (users.role = "admin"). Si el usuario es nuevo, deja que el script
# lo registre, asigna el rol en Atlas y vuelve a correr el script.

set -e

USO="Uso: BASE_URL=https://<backend>/api ADMIN_EMAIL=<correo-admin> ADMIN_PASSWORD=<password> bash seed_production.sh"
for VAR in BASE_URL ADMIN_EMAIL ADMIN_PASSWORD; do
  if [ -z "${!VAR:-}" ]; then
    echo "ERROR: falta la variable de entorno $VAR." >&2
    echo "$USO" >&2
    exit 1
  fi
done
BASE_URL="${BASE_URL%/}"

echo "==> [1/5] Registrando usuario admin..."
REGISTER_RESPONSE=$(curl -s -w "\n%{http_code}" -X POST "$BASE_URL/auth/register" \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"$ADMIN_EMAIL\",\"password\":\"$ADMIN_PASSWORD\",\"display_name\":\"Admin FuchoMX\"}")

REGISTER_STATUS=$(echo "$REGISTER_RESPONSE" | tail -1)
if [ "$REGISTER_STATUS" = "400" ]; then
  echo "     Admin ya existe, continuando con login..."
elif [ "$REGISTER_STATUS" != "200" ]; then
  echo "ERROR al registrar (HTTP $REGISTER_STATUS):"
  echo "$REGISTER_RESPONSE" | head -1
  exit 1
else
  echo "     Admin registrado OK"
  echo "     AVISO: asigna role=\"admin\" a este usuario en Atlas y vuelve a correr el script; si no, el paso 3 fallará con HTTP 403."
fi

echo "==> [2/5] Login..."
LOGIN_RESPONSE=$(curl -s -X POST "$BASE_URL/auth/login" \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"$ADMIN_EMAIL\",\"password\":\"$ADMIN_PASSWORD\"}")

TOKEN=$(echo "$LOGIN_RESPONSE" | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])" 2>/dev/null)
if [ -z "$TOKEN" ]; then
  echo "ERROR: no se pudo obtener el token. Respuesta:"
  echo "$LOGIN_RESPONSE"
  exit 1
fi
echo "     Token obtenido OK"

echo "==> [3/5] Seed equipos..."
RESPONSE=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$BASE_URL/admin/seed-teams" \
  -H "Authorization: Bearer $TOKEN")
[ "$RESPONSE" = "200" ] && echo "     Equipos creados OK" || { echo "ERROR HTTP $RESPONSE"; exit 1; }

echo "==> [4/5] Seed temporada completa (17 jornadas)..."
RESPONSE=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$BASE_URL/admin/seed-season" \
  -H "Authorization: Bearer $TOKEN")
[ "$RESPONSE" = "200" ] && echo "     Temporada creada OK" || { echo "ERROR HTTP $RESPONSE"; exit 1; }

echo "==> [5/5] Seed jugadores..."
RESPONSE=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$BASE_URL/admin/seed-players" \
  -H "Authorization: Bearer $TOKEN")
[ "$RESPONSE" = "200" ] && echo "     Jugadores creados OK" || { echo "ERROR HTTP $RESPONSE"; exit 1; }

echo ""
echo "Seed completado. Verifica en:"
echo "  $BASE_URL/jornadas/current"
