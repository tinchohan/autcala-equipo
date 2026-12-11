#!/usr/bin/env bash
# El instalador del equipo del local. Se corre en la Raspberry Pi (o en una PC
# con Intel y Ubuntu o Debian: ver «En una PC» en el README), parado en esta
# carpeta:
#
#     ./instalar.sh                 instala Docker si falta, prepara todo y lo levanta
#     ./instalar.sh --configurar    pregunta el link de la caja, el PIN, el horario y el grabador
#     ./instalar.sh --oido          deja la Pi escuchando con un micrófono USB (no hace falta el AI HAT+)
#     ./instalar.sh --camara        usa una cámara sola por su dirección RTSP (una Tapo, etc.)
#     ./instalar.sh --camara=2      le suma otra cámara (de 2 a 6), con su canal de audio si escucha
#     ./instalar.sh --controlador   instala el controlador del Hailo que pide Frigate
#     ./instalar.sh --remoto        pone este equipo en Tailscale, para entrarle desde otro lado
#     ./instalar.sh --estado        sólo dice cómo está cada cosa
#
# Se puede correr todas las veces que haga falta: lo que ya está, no lo toca.
# No borra nada. El .env y frigate/config.yml son de cada equipo: sólo los
# cambia --configurar, y antes guarda una copia.
#
# OJO con --controlador: reemplaza el controlador del Hailo que instaló
# `hailo-all`. Los ejemplos de ~/hailo-apps pueden dejar de andar. Por eso no
# se hace solo: hay que pedirlo.
#
# --remoto tampoco se hace solo: instala Tailscale, una red privada entre tus
# equipos. Sirve para entrar a esta Pi sin estar en el local y, mientras se
# prueba, para que la Pi vea las cámaras de un local desde otro lugar.
set -euo pipefail

cd "$(dirname "$0")"
DOCS_HAILO="https://docs.frigate.video/frigate/installation"
SCRIPT_HAILO="https://raw.githubusercontent.com/blakeblackshear/frigate/dev/docker/hailo8l/user_installation.sh"

dice()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
bien()  { printf '  ok     %s\n' "$*"; }
falta() { printf '  FALTA  %s\n' "$*"; }
corta() { printf '\n%s\n' "$*" >&2; exit 1; }

CONTROLADOR=no
CONFIGURAR=no
CAMARA=no
OIDO_USB=no
REMOTO=no
SOLO_ESTADO=no
for arg in "$@"; do
  case "$arg" in
    --controlador) CONTROLADOR=si ;;
    --configurar) CONFIGURAR=si ;;
    --camara) CAMARA=si ;;
    --oido) OIDO_USB=si ;;
    --remoto) REMOTO=si ;;
    --estado) SOLO_ESTADO=si ;;
    --camara=*)
      CAMARA="${arg#--camara=}"
      [[ "$CAMARA" =~ ^[1-6]$ ]] || corta "La cámara va del 1 al 6: ./instalar.sh --camara=2"
      [ "$CAMARA" != 1 ] || CAMARA=si ;;
    -h|--help) sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) corta "No conozco la opción $arg. Probá ./instalar.sh --help" ;;
  esac
done

SISTEMA="$(. /etc/os-release 2>/dev/null && echo "${VERSION_CODENAME:-desconocido}")"

# La Raspberry Pi (aarch64) mira con el Hailo. Una PC (x86_64) no lo tiene:
# Frigate mira con OpenVINO, en la gráfica integrada de Intel si está y, si
# no, en el procesador. El oído y el puente son los mismos en las dos.
ARQ="$(uname -m)"
PC=no
if [ "$ARQ" = "x86_64" ]; then PC=si; fi
GRAFICA=/dev/dri/renderD128

# ── El .env, de a una línea ─────────────────────────────────────────────────
actual() {  # actual CLAVE: lo que dice hoy el .env
  { grep -m1 "^$1=" .env 2>/dev/null || true; } | cut -d= -f2-
}

poner() {  # poner CLAVE VALOR: cambia (o agrega) esa línea del .env y deja las demás como están
  local clave="$1" valor="$2" linea hecho=no tmp
  tmp="$(mktemp)"
  while IFS= read -r linea || [ -n "$linea" ]; do
    if [[ "$linea" == "$clave="* ]]; then
      printf '%s=%s\n' "$clave" "$valor"
      hecho=si
    else
      printf '%s\n' "$linea"
    fi
  done < .env > "$tmp"
  [ "$hecho" = si ] || printf '%s=%s\n' "$clave" "$valor" >> "$tmp"
  cat "$tmp" > .env
  rm -f "$tmp"
}

codificar() {  # para que una clave con @ : / # no rompa la dirección de la cámara
  local LC_ALL=C s="$1" i c o=""
  for ((i = 0; i < ${#s}; i++)); do
    c="${s:i:1}"
    case "$c" in
      [a-zA-Z0-9.~_-]) o+="$c" ;;
      *) printf -v c '%%%02X' "'$c"; o+="$c" ;;
    esac
  done
  printf '%s' "$o"
}

hora_bien() { [[ "$1" =~ ^([01]?[0-9]|2[0-3]):[0-5][0-9]$ ]]; }

mic_usb() {  # el primer micrófono USB enchufado, como lo pide el oído: plughw:CARD=<nombre>,DEV=0
  local n
  n="$(sed -nE 's/^ *[0-9]+ \[([^ ]+) *\]: *USB-Audio.*/\1/p' /proc/asound/cards 2>/dev/null | head -n 1)"
  if [ -n "$n" ]; then printf 'plughw:CARD=%s,DEV=0' "$n"; fi
}

mic_usb_nombre() {  # cómo se llama ese micrófono, para mostrarlo
  sed -nE 's/^ *[0-9]+ \[[^ ]+ *\]: *USB-Audio - (.*)/\1/p' /proc/asound/cards 2>/dev/null | head -n 1
}

local_y_pin() {  # pregunta el link de la caja y el PIN (Enter deja lo que estaba)
  local enlace id pin
  read -r -p "Link de la caja [$(actual LOCAL_ID)]: " enlace
  if [ -n "$enlace" ]; then
    id="$(printf '%s' "$enlace" | grep -oiE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | tail -n 1 || true)"
    [ -n "$id" ] || corta "No encontré el local en ese link. Tiene que ser como https://dashboard.autcala.com/comercios/caja/xxxxxxxx-xxxx-…"
    poner LOCAL_ID "$id"
  fi
  [ -n "$(actual LOCAL_ID)" ] || corta "Sin el link de la caja no puedo seguir."

  read -r -s -p "PIN de la caja (no se ve al escribirlo)$([ -n "$(actual PIN)" ] && echo ' [el que estaba]'): " pin
  echo
  if [ -n "$pin" ]; then
    [[ "$pin" =~ ^[0-9]{4,8}$ ]] || corta "El PIN son de 4 a 8 números."
    poner PIN "$pin"
  fi
  [ -n "$(actual PIN)" ] || corta "Sin el PIN no puedo seguir."
}

estado() {
  dice "Cómo está el equipo"
  if [ "$PC" = si ]; then bien "una PC de 64 bits ($SISTEMA)"
  elif [ "$ARQ" = "aarch64" ]; then bien "sistema de 64 bits ($SISTEMA)"
  else falta "esto no es una Raspberry Pi ni una PC de 64 bits ($ARQ)"; fi
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    bien "Docker $(docker --version | awk '{print $3}' | tr -d ,)"
  else
    falta "Docker (lo instala este programa)"
  fi
  if [ "$PC" = si ]; then
    if [ -e "$GRAFICA" ]; then bien "la gráfica integrada está ($GRAFICA): Frigate mira con ella"
    else bien "no veo una gráfica integrada: Frigate mira con el procesador"; fi
  elif [ -e /dev/hailo0 ]; then
    bien "el Hailo está (/dev/hailo0), controlador $(cat /sys/module/hailo_pci/version 2>/dev/null || echo '?')"
  else
    falta "el Hailo no aparece (/dev/hailo0): revisar la cinta del AI HAT+ o correr ./instalar.sh --controlador"
  fi
  if [ -f .env ]; then
    if [ -n "$(actual LOCAL_ID)" ] && [ -n "$(actual PIN)" ]; then
      bien "configurado para el local $(actual LOCAL_ID) (MANDAR=$(actual MANDAR))"
    else
      bien "en modo de prueba, sin local (./instalar.sh --configurar para ponerle uno)"
    fi
  else
    falta "el archivo .env (lo crea este programa)"
  fi
  if [ -f frigate/config.yml ] && grep -q '/media/pruebas/' frigate/config.yml; then
    local hay=0 n
    for n in 1 2 3 4; do [ -f "clips/camara$n.mp4" ] && hay=$((hay + 1)); done
    if [ "$hay" -gt 0 ]; then bien "Frigate lee clips de prueba ($hay de 4 en clips/)"; else falta "los clips de prueba (clips/camara1.mp4 … camara4.mp4)"; fi
  elif [ -f frigate/config.yml ] && grep -q '{FRIGATE_CAMARA_IP}' frigate/config.yml; then
    bien "Frigate lee la cámara $(actual FRIGATE_CAMARA_IP)"
    local m
    for m in 2 3 4 5 6; do
      if grep -qE "^  camara${m}:" frigate/config.yml; then
        bien "y la cámara $m: $(actual "FRIGATE_CAMARA${m}_IP")"
      fi
    done
  elif [ -f frigate/config.yml ]; then
    bien "Frigate lee las cámaras del grabador $(actual FRIGATE_NVR_IP)"
  fi
  if command -v tailscale >/dev/null 2>&1; then
    local ts
    ts="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
    if [ -n "$ts" ]; then bien "en Tailscale, como $ts"; else falta "Tailscale está instalado pero sin entrar (./instalar.sh --remoto)"; fi
  fi
  if [ "$(actual OIDO)" = "si" ]; then
    if [ "$(actual OIDO_FUENTE)" = "usb" ]; then
      if [ -n "$(mic_usb)" ]; then bien "el oído escucha por el micrófono USB: $(mic_usb_nombre)"; else falta "el micrófono USB (enchufalo: el oído lo busca solo cada 30 s)"; fi
    elif [ -n "$(actual OIDO_CAMARAS)" ]; then
      bien "el oído escucha por las cámaras, cada una en su canal: $(actual OIDO_CAMARAS)"
    else
      bien "el oído escucha por: $(actual OIDO_FUENTE)"
    fi
  fi
  if command -v docker >/dev/null 2>&1 && [ -n "$(docker compose ps -q 2>/dev/null)" ]; then
    docker compose ps --format '  {{.Service}}: {{.Status}}'
  else
    falta "todavía no está levantado"
  fi
}

configurar() {
  dice "Configurar este equipo para un local"
  echo "Hacen falta el link de la caja del local (está en el panel de Autcala,"
  echo "«Link de la caja») y su PIN. Enter deja lo que ya estaba [entre corchetes]."
  local abre cierra ip puerto usuario clave r

  local_y_pin

  echo
  echo "El horario del local, para avisar si se ve a alguien con el local cerrado."
  read -r -p "Abre a las (HH:MM) [$(actual ABRE)]: " abre
  read -r -p "Cierra a las (HH:MM, puede ser pasada la medianoche) [$(actual CIERRA)]: " cierra
  if [ -n "$abre" ]; then hora_bien "$abre" || corta "«$abre» no es una hora. Va como 07:00."; poner ABRE "$abre"; fi
  if [ -n "$cierra" ]; then hora_bien "$cierra" || corta "«$cierra» no es una hora. Va como 23:30."; poner CIERRA "$cierra"; fi

  echo
  echo "El grabador de las cámaras. Enter en la IP lo deja para después (Frigate"
  echo "sigue leyendo los clips de prueba)."
  read -r -p "IP del grabador en la red del local (o su dirección, si se llega desde afuera) [$(actual FRIGATE_NVR_IP)]: " ip
  if [ -n "$ip" ]; then
    [[ "$ip" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || corta "«$ip» no es una IP ni un nombre. Va como 192.168.1.64."
    poner FRIGATE_NVR_IP "$ip"
    read -r -p "Puerto del grabador para el video (RTSP) [$(actual FRIGATE_NVR_PUERTO)]: " puerto
    if [ -n "$puerto" ]; then
      [[ "$puerto" =~ ^[0-9]{1,5}$ ]] && [ "$puerto" -ge 1 ] && [ "$puerto" -le 65535 ] || corta "«$puerto» no es un puerto. El de siempre es 554."
      poner FRIGATE_NVR_PUERTO "$puerto"
    fi
    read -r -p "Usuario del grabador [$(actual FRIGATE_RTSP_USER)]: " usuario
    [ -z "$usuario" ] || poner FRIGATE_RTSP_USER "$(codificar "$usuario")"
    read -r -s -p "Clave del grabador (no se ve al escribirla)$([ -n "$(actual FRIGATE_RTSP_PASSWORD)" ] && echo ' [la que estaba]'): " clave
    echo
    [ -z "$clave" ] || poner FRIGATE_RTSP_PASSWORD "$(codificar "$clave")"
  fi
  [ -n "$(actual FRIGATE_NVR_PUERTO)" ] || poner FRIGATE_NVR_PUERTO 554
  if [ -n "$(actual FRIGATE_NVR_IP)" ] && grep -q '/media/pruebas/' frigate/config.yml; then
    echo
    echo "Frigate está leyendo los clips de prueba. Las zonas que hayas corregido"
    echo "en su pantalla quedan como están; sólo cambia de dónde lee cada cámara."
    read -r -p "¿Lo paso a leer las cámaras del grabador? (s/n) " r
    if [ "$r" = "s" ]; then
      cp frigate/config.yml "frigate/config.yml.bak-$(date +%Y%m%d-%H%M%S)"
      sed -E -i \
        -e 's#path: /media/pruebas/camara([0-9])\.mp4#path: rtsp://{FRIGATE_RTSP_USER}:{FRIGATE_RTSP_PASSWORD}@{FRIGATE_NVR_IP}:{FRIGATE_NVR_PUERTO}/Streaming/Channels/\102#' \
        -e '/input_args: -re -stream_loop/d' \
        -e '/hwaccel_args: ""/d' frigate/config.yml
      REINICIAR_FRIGATE=si
      bien "Frigate lee del grabador: camara1 el canal 1, camara2 el 2, y así"
    fi
  fi

  echo
  echo "Mandando, lo que cuenta este equipo aparece en el tablero del dueño."
  read -r -p "¿Empieza a mandar al servidor? (s/n) [$([ "$(actual MANDAR)" = "si" ] && echo s || echo n)]: " r
  case "$r" in
    s) poner MANDAR si ;;
    n) poner MANDAR no ;;
    "") ;;
    *) corta "Era s o n." ;;
  esac
  chmod 600 .env
  bien "guardado"
}

oido_usb() {
  dice "El oído, con un micrófono USB"
  echo "La Pi escucha el mostrador con un micrófono USB y manda el audio al oído"
  echo "del servidor, igual que la tablet: de corrido, en tramos de 45 segundos."
  echo "El audio no se guarda en la Pi. Hacen falta el link de la caja y su PIN."
  echo "Enter deja lo que ya estaba [entre corchetes]."
  local_y_pin
  echo
  if [ -n "$(mic_usb)" ]; then
    bien "encontré el micrófono: $(mic_usb_nombre)"
  else
    falta "no veo ningún micrófono USB. Enchufalo cuando quieras: el oído lo busca solo cada 30 segundos."
  fi
  poner OIDO si
  poner OIDO_FUENTE usb
  local r
  echo
  echo "Mandando, el audio va al servidor y sale en el resumen de cada ticket. Sin"
  echo "mandar, la Pi escucha y sólo escribe en su registro cuánto oyó (para probar)."
  echo "OJO: si la tablet del mostrador también está escuchando, apagala antes."
  read -r -p "¿Empieza a mandar al servidor? (s/n) [$([ "$(actual MANDAR)" = "si" ] && echo s || echo n)]: " r
  case "$r" in
    s) poner MANDAR si ;;
    n) poner MANDAR no ;;
    "") ;;
    *) corta "Era s o n." ;;
  esac
  chmod 600 .env
  bien "guardado"
}

camara() {
  dice "Una cámara sola, por su dirección RTSP"
  echo "Para una cámara con RTSP (una Tapo, una cámara IP suelta) en la misma"
  echo "red que la Pi, en vez del grabador. Hacen falta su IP, usuario, clave y"
  echo "la ruta del video (en una Tapo: /stream1 el alta, /stream2 el liviano)."
  local ip puerto usuario clave ruta
  read -r -p "IP de la cámara [$(actual FRIGATE_CAMARA_IP)]: " ip
  if [ -n "$ip" ]; then
    [[ "$ip" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || corta "«$ip» no es una IP ni un nombre. Va como 192.168.1.61."
    poner FRIGATE_CAMARA_IP "$ip"
  fi
  [ -n "$(actual FRIGATE_CAMARA_IP)" ] || corta "Sin la IP de la cámara no puedo seguir."
  read -r -p "Puerto del video (RTSP) [$([ -n "$(actual FRIGATE_CAMARA_PUERTO)" ] && actual FRIGATE_CAMARA_PUERTO || echo 554)]: " puerto
  if [ -n "$puerto" ]; then
    [[ "$puerto" =~ ^[0-9]{1,5}$ ]] && [ "$puerto" -ge 1 ] && [ "$puerto" -le 65535 ] || corta "«$puerto» no es un puerto. El de siempre es 554."
    poner FRIGATE_CAMARA_PUERTO "$puerto"
  fi
  [ -n "$(actual FRIGATE_CAMARA_PUERTO)" ] || poner FRIGATE_CAMARA_PUERTO 554
  read -r -p "Usuario de la cámara [$(actual FRIGATE_RTSP_USER)]: " usuario
  [ -z "$usuario" ] || poner FRIGATE_RTSP_USER "$(codificar "$usuario")"
  read -r -s -p "Clave de la cámara (no se ve al escribirla)$([ -n "$(actual FRIGATE_RTSP_PASSWORD)" ] && echo ' [la que estaba]'): " clave
  echo
  [ -z "$clave" ] || poner FRIGATE_RTSP_PASSWORD "$(codificar "$clave")"
  read -r -p "Ruta del video [$([ -n "$(actual FRIGATE_CAMARA_RUTA)" ] && actual FRIGATE_CAMARA_RUTA || echo /stream1)]: " ruta
  if [ -n "$ruta" ]; then
    [ "${ruta#/}" = "$ruta" ] && ruta="/$ruta"
    poner FRIGATE_CAMARA_RUTA "$ruta"
  fi
  [ -n "$(actual FRIGATE_CAMARA_RUTA)" ] || poner FRIGATE_CAMARA_RUTA /stream1
  anotar_mac FRIGATE_CAMARA_ "$(actual FRIGATE_CAMARA_IP)"
  if [ -f frigate/config.yml ] && grep -q '{FRIGATE_CAMARA_IP}' frigate/config.yml; then
    # Ya lee una cámara sola: sólo cambió el .env, y las zonas dibujadas quedan como están.
    bien "Frigate sigue con su configuración (y sus zonas): sólo cambió la dirección de la cámara"
  else
    if [ -f frigate/config.yml ]; then cp frigate/config.yml "frigate/config.yml.bak-$(date +%Y%m%d-%H%M%S)"; fi
    cp frigate/config.una-camara.ejemplo.yml frigate/config.yml
    bien "Frigate lee la cámara $(actual FRIGATE_CAMARA_IP). Las zonas se corrigen en su pantalla."
  fi
  REINICIAR_FRIGATE=si
  chmod 600 .env
}

anotar_mac() {  # anotar_mac PREFIJO IP: la placa (MAC) de la cámara, para que buscar_camara.py la siga si cambia de dirección
  local p="$1" ip="$2" mac
  [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 0
  ping -c 1 -W 1 "$ip" >/dev/null 2>&1 || true
  mac="$(ip neigh show "$ip" 2>/dev/null | awk '/lladdr/ {print tolower($5); exit}' || true)"
  if [ -n "$mac" ]; then
    poner "${p}MAC" "$mac"
    bien "la cámara tiene la placa $mac: si el router le cambia la dirección, el equipo la vuelve a encontrar"
  else
    falta "no vi la placa (MAC) de la cámara en $ip: si el router le cambia la dirección, hay que corregirla a mano"
  fi
}

nombre_canal() {  # el nombre de un canal sin lo que rompería OIDO_CAMARAS o el .env (las tildes quedan)
  printf '%s' "$1" | tr -d ',:=$"`\\<>;&|' | sed 's/^ *//; s/ *$//'
}

canales_oido() {  # canales_oido N NOMBRE|"": pone (o saca, sin nombre) la cámara N de OIDO_CAMARAS
  local n="$1" nombre="$2" parte salida="" partes=()
  IFS=, read -r -a partes <<< "$(actual OIDO_CAMARAS)"
  for parte in "${partes[@]}"; do
    [ -z "$parte" ] || [ "${parte%%:*}" = "$n" ] || salida="${salida:+$salida,}$parte"
  done
  if [ -n "$nombre" ]; then salida="${salida:+$salida,}$n:$nombre"; fi
  poner OIDO_CAMARAS "$(printf '%s' "$salida" | tr ',' '\n' | sort -t: -k1,1n | paste -sd, -)"
}

otra_camara() {  # otra_camara N: suma la cámara N (de 2 a 6) a un equipo que ya lee la cámara 1 por RTSP
  local n="$1" p="FRIGATE_CAMARA${1}_" ip puerto usuario clave ruta r nombre uno cred tmp
  dice "La cámara $n"
  [ -f frigate/config.yml ] && grep -q '{FRIGATE_CAMARA_IP}' frigate/config.yml \
    || corta "Primero la cámara 1, sola: ./instalar.sh --camara  (y después ./instalar.sh --camara=$n)"
  echo "Otra cámara con RTSP en la misma red. Frigate la mira y, si querés, también"
  echo "escucha: su audio va en su propio canal y no se mezcla con el de las otras."
  echo "Enter deja lo que ya estaba [entre corchetes]."
  read -r -p "IP de la cámara $n [$(actual "${p}IP")]: " ip
  if [ -n "$ip" ]; then
    [[ "$ip" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || corta "«$ip» no es una IP ni un nombre. Va como 192.168.1.62."
    poner "${p}IP" "$ip"
  fi
  [ -n "$(actual "${p}IP")" ] || corta "Sin la IP de la cámara no puedo seguir."
  read -r -p "Puerto del video (RTSP) [$([ -n "$(actual "${p}PUERTO")" ] && actual "${p}PUERTO" || echo 554)]: " puerto
  if [ -n "$puerto" ]; then
    [[ "$puerto" =~ ^[0-9]{1,5}$ ]] && [ "$puerto" -ge 1 ] && [ "$puerto" -le 65535 ] || corta "«$puerto» no es un puerto. El de siempre es 554."
    poner "${p}PUERTO" "$puerto"
  fi
  [ -n "$(actual "${p}PUERTO")" ] || poner "${p}PUERTO" 554
  read -r -p "Ruta del video [$([ -n "$(actual "${p}RUTA")" ] && actual "${p}RUTA" || echo /stream1)]: " ruta
  if [ -n "$ruta" ]; then
    [ "${ruta#/}" = "$ruta" ] && ruta="/$ruta"
    poner "${p}RUTA" "$ruta"
  fi
  [ -n "$(actual "${p}RUTA")" ] || poner "${p}RUTA" /stream1
  echo "Lo más simple es que todas las cámaras tengan el mismo usuario y clave de cámara."
  read -r -p "Usuario de la cámara $n (Enter: el mismo de la cámara 1) [$([ -n "$(actual "${p}USER")" ] && actual "${p}USER" || actual FRIGATE_RTSP_USER)]: " usuario
  if [ -n "$usuario" ] && [ "$(codificar "$usuario")" != "$(actual FRIGATE_RTSP_USER)" ]; then
    poner "${p}USER" "$(codificar "$usuario")"
    read -r -s -p "Clave de la cámara $n (no se ve al escribirla): " clave
    echo
    [ -n "$clave" ] || corta "Con otro usuario hace falta su clave."
    poner "${p}PASSWORD" "$(codificar "$clave")"
  fi
  anotar_mac "$p" "$(actual "${p}IP")"
  # En Frigate: la cámara N, sin zonas (se dibujan en su pantalla). Si ya estaba, no se toca.
  if [ -n "$(actual "${p}USER")" ]; then cred="{${p}USER}:{${p}PASSWORD}"; else cred="{FRIGATE_RTSP_USER}:{FRIGATE_RTSP_PASSWORD}"; fi
  if grep -qE "^  camara${n}:" frigate/config.yml; then
    if ! grep -qF "rtsp://${cred}@" frigate/config.yml; then
      falta "frigate/config.yml ya tiene la camara$n con otro usuario: revisá su dirección a mano"
    fi
    bien "Frigate ya tenía la camara$n: queda como estaba, con sus zonas"
  else
    cp frigate/config.yml "frigate/config.yml.bak-$(date +%Y%m%d-%H%M%S)"
    tmp="$(mktemp)"
    awk -v n="$n" -v url="rtsp://${cred}@{${p}IP}:{${p}PUERTO}{${p}RUTA}" '
      function bloque() {
        print "  # La cámara " n ", sumada con ./instalar.sh --camara=" n " (169). Sin zonas: se dibujan"
        print "  # en la pantalla de Frigate. Si la cuenta de gente ya la hace otra cámara, a esta"
        print "  # no le pongas puerta ni salon: la misma persona se contaría dos veces."
        print "  camara" n ":"
        print "    ffmpeg:"
        print "      hwaccel_args: \"\""
        print "      inputs:"
        print "        - path: " url
        print "          roles:"
        print "            - detect"
        hecho = 1
      }
      /^cameras:/ { dentro = 1; print; next }
      dentro && !hecho && /^[A-Za-z]/ { bloque(); print ""; dentro = 0 }
      { print }
      END { if (!hecho) bloque() }
    ' frigate/config.yml > "$tmp"
    cat "$tmp" > frigate/config.yml
    rm -f "$tmp"
    bien "Frigate mira también la camara$n. Sus zonas (si hacen falta) se dibujan en su pantalla."
  fi
  REINICIAR_FRIGATE=si
  echo
  echo "Si escucha, su audio va en su propio canal, con un nombre que se ve en el panel"
  echo "(por ejemplo: Caja, Caja 2, Salón). OJO: cada cámara que escucha suma su costo"
  echo "de Gemini, y escuchar charlas del salón tiene su lado legal: mejor sólo donde se cobra."
  read -r -p "¿La cámara $n también escucha? (s/n) " r
  case "$r" in
    s)
      if [ -z "$(actual OIDO_CAMARAS)" ]; then
        read -r -p "Nombre del canal de la cámara 1 [Caja]: " uno
        canales_oido 1 "$(nombre_canal "${uno:-Caja}")"
      fi
      read -r -p "Nombre del canal de la cámara $n [Caja $n]: " nombre
      canales_oido "$n" "$(nombre_canal "${nombre:-Caja $n}")"
      bien "el oído escucha por: $(actual OIDO_CAMARAS)"
      [ "$(actual OIDO)" = si ] || falta "el oído está apagado (OIDO=no en el .env): prendelo con OIDO=si"
      ;;
    n) canales_oido "$n" "" ;;
    *) corta "Era s o n." ;;
  esac
  chmod 600 .env
}

buscador() {  # deja a buscar_camara.py en el crontab de este usuario, si alguna cámara tiene su MAC anotada
  grep -qE '^FRIGATE_CAMARA[0-9]*_MAC=..' .env 2>/dev/null || return 0
  command -v crontab >/dev/null 2>&1 || { falta "no hay crontab: buscar_camara.py no va a correr solo"; return 0; }
  local aqui actual_cron nuevo
  aqui="$(pwd)"
  actual_cron="$(crontab -l 2>/dev/null || true)"
  nuevo="$(printf '%s\n' "$actual_cron" | grep -v 'buscar_camara.py' | sed '/^$/d' || true)"
  nuevo="$(printf '%s\n@reboot sleep 90 && python3 %s/buscar_camara.py\n*/5 * * * * python3 %s/buscar_camara.py\n' "$nuevo" "$aqui" "$aqui" | sed '/^$/d')"
  if [ "$nuevo" != "$(printf '%s\n' "$actual_cron" | sed '/^$/d')" ]; then
    printf '%s\n' "$nuevo" | crontab -
    bien "buscar_camara.py corre cada 5 minutos: si una cámara cambia de dirección, la vuelve a encontrar"
  fi
}

if [ "$SOLO_ESTADO" = si ]; then estado; exit 0; fi

[ "$ARQ" = "aarch64" ] || [ "$PC" = si ] || corta "Este programa es para una Raspberry Pi o una PC de 64 bits. Acá hay $ARQ."
[ "$(id -u)" -ne 0 ] || corta "Corrélo con tu usuario, sin sudo: pide la clave sólo cuando hace falta."

# ── 0. Tailscale (sólo si se pidió) ─────────────────────────────────────────
if [ "$REMOTO" = si ]; then
  dice "Este equipo, en tu red de Tailscale"
  echo "Tailscale es una red privada entre tus equipos. Hace falta una cuenta"
  echo "(gratis, en tailscale.com); todos tus equipos entran con la misma."
  if ! command -v tailscale >/dev/null 2>&1; then
    echo "Instalo Tailscale (con su instalador oficial, tailscale.com/install.sh)."
    curl -fsSL https://tailscale.com/install.sh -o /tmp/tailscale-install.sh
    sudo sh /tmp/tailscale-install.sh
    rm -f /tmp/tailscale-install.sh
  fi
  echo
  echo "Con la terminal habilitada vas a poder entrar a esta Pi desde tus otros"
  echo "equipos de Tailscale escribiendo:  ssh $USER@NOMBRE-DE-ESTA-PI"
  read -r -p "¿Habilito entrar a la terminal de esta Pi por Tailscale? (s/n) " r
  echo
  echo "Ahora va a aparecer una dirección: abrila en un navegador y entrá con"
  echo "tu cuenta de Tailscale. Cuando lo hagas, esto sigue solo."
  # Sin --accept-routes (196): el equipo de un local no tiene por qué mandar su tráfico por las redes que
  # anuncien otros equipos de la cuenta. Con eso prendido, una red anunciada con la misma numeración que la
  # del local (192.168.1.x es la de casi todos) le saca al equipo su propia red: deja de ver la cámara.
  if [ "$r" = "s" ]; then
    sudo tailscale up --ssh
  else
    sudo tailscale up
  fi
  TS="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
  [ -n "$TS" ] || corta "Tailscale no terminó de entrar. Probá de nuevo: ./instalar.sh --remoto"
  dice "Listo: esta Pi está en tu red de Tailscale como $TS"
  cat <<FIN
  Desde otro equipo tuyo con Tailscale, la pantalla de Frigate de esta Pi es:
       https://$TS:8971

  Para que no pida entrar de nuevo cada seis meses: en la consola de
  Tailscale, página «Machines», en el menú de la derecha de este equipo,
  «Disable Key Expiry».

  Si en el local hay una computadora con Tailscale que comparte su red, esta
  Pi ya ve el grabador de ese local con su IP de siempre. Probalo:
       ping IP-DEL-GRABADOR
  y después cargá esa IP con:  ./instalar.sh --configurar
  (El lugar donde está la Pi y el local no pueden tener la misma numeración
  de red: si los dos son 192.168.1.x, no anda hasta cambiar uno.)
FIN
  exit 0
fi

# ── 1. Docker ───────────────────────────────────────────────────────────────
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  dice "Instalo Docker (con el instalador oficial, get.docker.com)"
  curl -fsSL https://get.docker.com -o /tmp/get-docker.sh
  sudo sh /tmp/get-docker.sh
  rm -f /tmp/get-docker.sh
  sudo usermod -aG docker "$USER"
fi
# Recién instalado, este usuario todavía no está en el grupo docker en esta sesión.
if docker info >/dev/null 2>&1; then DOCKER="docker"; else DOCKER="sudo docker"; fi

# ── 2. El controlador del Hailo que pide Frigate (sólo si se pidió) ─────────
# Frigate trae libhailort 4.21.0; el host tiene que tener EL MISMO driver. El
# `hailo-all` de Raspberry instala uno más nuevo (p. ej. 4.23.0) y entonces el
# detector no arranca (HAILO_INVALID_DRIVER_VERSION) y Frigate reinicia en loop.
# Este paso, en dos corridas con un reinicio en el medio: primero saca el driver
# viejo (de apt, o el .ko que queda tirado, o el que trae el kernel) y después
# instala el 4.21.0 que compila Frigate.
VER_HAILO_FRIGATE="4.21.0"

limpiar_driver_viejo() {  # saca cualquier driver del Hailo que no sea el de Frigate
  if dpkg -l 2>/dev/null | grep -qE '^ii +(hailort-pcie-driver|hailo-all) '; then
    dice "Saco el driver del Hailo que instaló apt (hailo-all / hailort-pcie-driver)"
    sudo apt-get remove -y hailort-pcie-driver hailo-all || true
  fi
  sudo modprobe -r hailo_pci 2>/dev/null || true
  local f
  f="$(modinfo -n hailo_pci 2>/dev/null || true)"
  if [ -n "$f" ] && [ -e "$f" ]; then
    case "$f" in
      */kernel/*) dice "Desactivo el módulo que trae el sistema: $f"; sudo mv "$f" "$f.bak" ;;
      *)          dice "Borro el módulo huérfano: $f"; sudo rm -f "$f" ;;
    esac
    sudo depmod -a
  fi
}

if [ "$CONTROLADOR" = si ]; then
  [ "$PC" != si ] || corta "En una PC no hay Hailo: no hace falta ningún controlador."
  dice "El controlador del Hailo para Frigate ($VER_HAILO_FRIGATE)"
  ver_actual="$(cat /sys/module/hailo_pci/version 2>/dev/null || true)"
  hay_apt=no
  if dpkg -l 2>/dev/null | grep -qE '^ii +(hailort-pcie-driver|hailo-all) '; then hay_apt=si; fi
  # Fase 1: si hay un driver que no es el 4.21.0, sacarlo y pedir un reinicio.
  if [ "$hay_apt" = si ] || { [ -n "$ver_actual" ] && [ "$ver_actual" != "$VER_HAILO_FRIGATE" ]; }; then
    echo "Hay un driver del Hailo que no es el de Frigate (versión: ${ver_actual:-la de apt})."
    echo "Lo saco. Después hay que REINICIAR y volver a correr ./instalar.sh --controlador."
    read -r -p "¿Lo saco? (s/n) " r
    [ "$r" = "s" ] || corta "Listo, no toqué nada."
    limpiar_driver_viejo
    dice "Driver viejo fuera. Reiniciá (sudo reboot) y corré ./instalar.sh --controlador de nuevo."
    exit 0
  fi
  if [ "$ver_actual" = "$VER_HAILO_FRIGATE" ]; then
    bien "el controlador ya es el $VER_HAILO_FRIGATE: nada que hacer"
    exit 0
  fi
  # Fase 2: host limpio, instalar el driver de Frigate.
  echo "El host está limpio. Esto baja y compila el driver v$VER_HAILO_FRIGATE que pide"
  echo "Frigate. Los ejemplos de ~/hailo-apps pueden dejar de andar. Al terminar, reiniciar."
  read -r -p "¿Instalo el controlador de Frigate? (s/n) " r
  [ "$r" = "s" ] || corta "Listo, no toqué nada."
  curl -fsSL "$SCRIPT_HAILO" -o /tmp/hailo_frigate.sh
  chmod +x /tmp/hailo_frigate.sh
  /tmp/hailo_frigate.sh
  rm -f /tmp/hailo_frigate.sh
  dice "Controlador instalado. Reiniciá la Pi (sudo reboot) y corré ./instalar.sh de nuevo."
  exit 0
fi

# ── 3. Las carpetas, el .env y la configuración de Frigate ──────────────────
mkdir -p clips datos almacen
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  dice "Creé el .env en modo de prueba (MANDAR=no): cuenta y no manda nada."
fi
if [ ! -f frigate/config.yml ]; then
  cp frigate/config.ejemplo.yml frigate/config.yml
  bien "la configuración de Frigate, desde la plantilla"
fi

detector_pc() {  # en una PC, cambia el detector del Hailo de la plantilla por OpenVINO (una sola vez)
  grep -q 'type: hailo8l' frigate/config.yml 2>/dev/null || return 0
  local donde=CPU tmp
  if [ -e "$GRAFICA" ]; then donde=GPU; fi
  tmp="$(mktemp)"
  awk -v donde="$donde" '
    /^detectors:/ {
      saltar = 1
      print "detectors:"
      print "  ov:"
      print "    type: openvino"
      print "    device: " donde
      print ""
      print "# El modelo que trae Frigate para OpenVINO (SSDLite MobileNet v2): no hay que bajar nada."
      print "model:"
      print "  width: 300"
      print "  height: 300"
      print "  input_tensor: nhwc"
      print "  input_pixel_format: bgr"
      print "  path: /openvino-model/ssdlite_mobilenet_v2.xml"
      print "  labelmap_path: /openvino-model/coco_91cl_bkgr.txt"
      print ""
      next
    }
    /^objects:/ { saltar = 0 }
    !saltar { print }
  ' frigate/config.yml > "$tmp"
  cat "$tmp" > frigate/config.yml
  rm -f "$tmp"
  REINICIAR_FRIGATE=si
  bien "Frigate mira con OpenVINO ($donde), sin el Hailo"
}

REINICIAR_FRIGATE=no
if [ "$CONFIGURAR" = si ]; then configurar; fi
if [ "$CAMARA" = si ]; then camara
elif [ "$CAMARA" != no ]; then otra_camara "$CAMARA"; fi
if [ "$OIDO_USB" = si ]; then oido_usb; fi
if [ "$PC" = si ]; then
  # Lo que el contenedor de Frigate necesita ver: la gráfica, o nada.
  if [ -e "$GRAFICA" ]; then poner FRIGATE_DISPOSITIVO "$GRAFICA"; else poner FRIGATE_DISPOSITIVO /dev/null; fi
  detector_pc
fi

reintentar() {  # reintentar "qué" comando...: hasta 10 veces, 5 s entre medio
  local que="$1"; shift
  local n=0
  until "$@"; do
    n=$((n + 1))
    [ "$n" -ge 10 ] && corta "No pude $que (se cortó 10 veces). Casi siempre es la conexión: probá la Pi por cable y volvé a correr ./instalar.sh; lo ya bajado no se vuelve a bajar."
    echo "  (se cortó; reintento $n de: $que ...)"
    sleep 5
  done
}

if [ "$PC" != si ] && [ ! -e /dev/hailo0 ]; then
  if [ "$(actual OIDO)" != "si" ]; then
    estado
    corta "Sin el Hailo, Frigate no arranca. Si la cinta está bien puesta: ./instalar.sh --controlador. Para usar esta Pi sólo como oído, con un micrófono USB: ./instalar.sh --oido"
  fi
  # ── Sin el AI HAT+: sólo el oído ──────────────────────────────────────────
  poner COMPOSE_PROFILES ""
  dice "Armo el oído (la primera vez tarda unos minutos)"
  reintentar "armar el oído" $DOCKER compose build oido
  $DOCKER compose up -d --remove-orphans || dice "Algo falló al levantar. Mirá: $DOCKER compose logs oido"
  estado
  dice "Listo. Lo que sigue:"
  cat <<FIN
  Lo que va oyendo y mandando, cada 45 segundos:
       $DOCKER compose logs -f oido
  (con MANDAR=no dice cuánto oyó y a qué volumen, sin mandar nada)

  Al prender la Pi arranca sola. Si se desenchufa el micrófono, lo vuelve a
  buscar cada 30 segundos.

  Para cambiar el local, el PIN o si manda:  ./instalar.sh --oido
  Para actualizar más adelante:             git pull && ./instalar.sh
FIN
  exit 0
fi
[ -n "$(actual COMPOSE_PROFILES)" ] || poner COMPOSE_PROFILES camaras
buscador

# ── 4. Levantar ─────────────────────────────────────────────────────────────
dice "Bajo Frigate y armo el puente (la primera vez tarda varios minutos)"
# La imagen de Frigate es grande: si la conexión se corta a mitad, Docker ya
# guardó lo que bajó, así que reintentar avanza desde ahí. Por eso cada bajada
# va en un bucle, y un timeout no frena todo el instalador.
reintentar "bajar Frigate" $DOCKER compose pull mosquitto frigate
reintentar "armar el puente" $DOCKER compose build puente
reintentar "armar el oído" $DOCKER compose build oido
$DOCKER compose up -d || dice "Algo falló al levantar. Mirá el estado de abajo y, si Frigate no quedó andando: $DOCKER compose logs frigate"
if [ "$REINICIAR_FRIGATE" = si ]; then $DOCKER compose restart frigate; fi

estado

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
dice "Listo. Lo que sigue:"
cat <<FIN
  1. La clave de Frigate sale una sola vez en su registro:
       $DOCKER logs frigate 2>&1 | grep -i password
  2. Abrir la pantalla de Frigate en el navegador de esta misma Pi:
       https://localhost:8971
     o desde otra computadora de la misma red:  https://${IP:-IP-DE-LA-PI}:8971
     (avisa que el certificado no es conocido: es el propio de Frigate)
  3. Lo que va contando el puente, cada minuto:
       $DOCKER compose logs -f puente

  Si Frigate dice que no puede usar el Hailo, falta su controlador:
       ./instalar.sh --controlador
  Para ponerle un local a este equipo (el link de la caja y el PIN):
       ./instalar.sh --configurar
  Para usar una cámara sola por su dirección (una Tapo, etc.):
       ./instalar.sh --camara
  Para actualizar más adelante:
       git pull && ./instalar.sh
FIN
