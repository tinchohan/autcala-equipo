#!/usr/bin/env python3
"""Busca las cámaras del local por su número de placa (MAC) y, si alguna
cambió de dirección, corrige el .env y vuelve a levantar el equipo.

Una cámara Wi-Fi (una Tapo) toma la dirección que le da el router, y el router
puede darle otra después de un corte de luz: sin esto, Frigate y el oído se
quedan buscándola donde ya no está. Nació el 2026-11-30 en la mini PC de
Scalabrini Ortiz; desde la 169 sirve para todas las cámaras del equipo:
FRIGATE_CAMARA_MAC con FRIGATE_CAMARA_IP la primera, FRIGATE_CAMARA2_MAC con
FRIGATE_CAMARA2_IP la segunda, y así hasta la sexta. Una cámara sin MAC en el
.env no se busca. `./instalar.sh --camara` anota la MAC sola.

Lo corre el usuario cada cinco minutos y al arrancar (el crontab que deja
./instalar.sh). No guarda ni manda nada: mira la red del local, compara y, si
hace falta, cambia una línea del .env. Deja registro sólo cuando cambia algo o
no encuentra una cámara (datos/buscar_camara.log).

Uso:  ./buscar_camara.py            corrige si hace falta
      ./buscar_camara.py --probar   sólo dice lo que encontró
"""
import ipaddress
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

# Desde el crontab el camino de búsqueda es corto: se agrega donde viven ip, ping y docker.
os.environ["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:" + os.environ.get("PATH", "")
CASA = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(CASA, ".env")
REGISTRO = os.path.join(CASA, "datos", "buscar_camara.log")
MAX_EQUIPOS = 1022          # hasta una red /22; más grande no se recorre
MAX_CAMARAS = 6
MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")


def anotar(texto):
    linea = time.strftime("%Y-%m-%d %H:%M:%S ") + texto
    print(linea)
    try:
        os.makedirs(os.path.dirname(REGISTRO), exist_ok=True)
        with open(REGISTRO, "a", encoding="utf-8") as f:
            f.write(linea + "\n")
        if os.path.getsize(REGISTRO) > 200000:      # que no crezca sin fin
            lineas = open(REGISTRO, encoding="utf-8").read().splitlines()[-500:]
            open(REGISTRO, "w", encoding="utf-8").write("\n".join(lineas) + "\n")
    except OSError:
        pass


def leer_env(texto):
    """{clave: valor} de las líneas del .env."""
    salida = {}
    for linea in texto.splitlines():
        if "=" in linea and not linea.lstrip().startswith("#"):
            k, v = linea.split("=", 1)
            salida[k.strip()] = v.strip()
    return salida


def prefijo(n):
    return "FRIGATE_CAMARA_" if n == 1 else "FRIGATE_CAMARA%d_" % n


def camaras(env):
    """[(número, mac, ip del .env)] de las cámaras que tienen MAC."""
    salida = []
    for n in range(1, MAX_CAMARAS + 1):
        mac = env.get(prefijo(n) + "MAC", "").lower()
        if MAC.fullmatch(mac):
            salida.append((n, mac, env.get(prefijo(n) + "IP", "")))
    return salida


def con_ip(texto, clave, ip):
    """El .env con esa línea cambiada (o agregada al final)."""
    if re.search(r"^%s=.*$" % re.escape(clave), texto, re.M):
        return re.sub(r"^%s=.*$" % re.escape(clave), clave + "=" + ip, texto, flags=re.M)
    return texto.rstrip("\n") + "\n" + clave + "=" + ip + "\n"


def correr(cmd, espera=20):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=espera).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def ping(ip):
    correr(["ping", "-c", "1", "-W", "1", str(ip)], 4)


def vecinos():
    """{mac: ip} de lo que la red contestó hace poco."""
    salida = {}
    for linea in correr(["ip", "-4", "neigh"]).splitlines():
        m = re.match(r"(\S+) dev (\S+) lladdr ([0-9a-f:]{17}) (\S+)", linea.strip(), re.I)
        if m and m.group(4).upper() not in ("FAILED", "INCOMPLETE"):
            salida[m.group(3).lower()] = m.group(1)
    return salida


def redes():
    """Las redes del local a las que está enchufado el equipo (ni Docker ni Tailscale)."""
    salida = []
    for linea in correr(["ip", "-4", "-o", "addr", "show", "scope", "global"]).splitlines():
        partes = linea.split()
        if len(partes) < 4 or re.match(r"(docker|br-|veth|tailscale|lo)", partes[1]):
            continue
        try:
            red = ipaddress.ip_interface(partes[3]).network
        except ValueError:
            continue
        if red.num_addresses - 2 <= MAX_EQUIPOS and red not in salida:
            salida.append(red)
    return salida


def recorrer():
    """Le golpea la puerta a cada dirección de la red del local y devuelve quién contestó."""
    for red in redes():
        with ThreadPoolExecutor(max_workers=64) as tanda:
            list(tanda.map(ping, red.hosts()))
    return vecinos()


def main():
    probar = "--probar" in sys.argv
    try:
        texto = open(ENV, encoding="utf-8").read()
    except OSError:
        if probar:
            print("no encuentro el .env en", CASA)
        return
    lista = camaras(leer_env(texto))
    if not lista:
        if probar:
            print("ninguna cámara tiene su MAC en el .env (FRIGATE_CAMARA_MAC, FRIGATE_CAMARA2_MAC…): no busco nada")
        return
    for _n, _mac, ip in lista:
        if ip:
            ping(ip)
    vistos = vecinos()
    perdidas = [c for c in lista if vistos.get(c[1]) != c[2] or not c[2]]
    if probar:
        for n, mac, ip in lista:
            if (n, mac, ip) not in perdidas:
                print("la cámara %d sigue en %s" % (n, ip))
    if not perdidas:
        return
    vistos = recorrer()
    cambios = []
    for n, mac, ip in perdidas:
        nueva = vistos.get(mac, "")
        if not nueva:
            anotar("no encuentro la cámara %d (%s) en la red (configurada: %s)" % (n, mac, ip or "ninguna"))
        elif nueva != ip:
            cambios.append((n, ip, nueva))
    if not cambios:
        return
    if probar:
        for n, ip, nueva in cambios:
            print("la cámara %d está en %s (el .env dice %s): con --probar no cambio nada" % (n, nueva, ip or "ninguna"))
        return
    for n, ip, nueva in cambios:
        texto = con_ip(texto, prefijo(n) + "IP", nueva)
        anotar("la cámara %d pasó de %s a %s: corrijo el .env" % (n, ip or "ninguna", nueva))
    with open(ENV, "w", encoding="utf-8") as f:
        f.write(texto)
    os.chmod(ENV, 0o600)
    r = subprocess.run(["docker", "compose", "up", "-d"], cwd=CASA, capture_output=True, text=True, timeout=300)
    anotar("docker compose up -d: %s" % ("bien" if r.returncode == 0 else "falló (%d)" % r.returncode))


if __name__ == "__main__":
    main()
