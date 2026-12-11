# -*- coding: utf-8 -*-
"""El oído del equipo: el audio del local al oído del servidor de Autcala.

El audio sale de un MICRÓFONO USB enchufado a la Pi (OIDO_FUENTE=usb), del
RTSP de una cámara (rtsp) o del micrófono de una PC Windows (mic), y va en
tramos al mismo oído del servidor que usa la tablet del mostrador
(`/caja/turno/{id}/oido`). El servidor los junta por ventanas, los transcribe
con Whisper y arma el resumen de cada ticket. De acá no sale texto ni video, y
el audio no se guarda en ningún lado: vive en la memoria lo que tarda en
subir, y si no puede subir en unos minutos se tira.

Dos maneras de cortar el audio en tramos (OIDO_MODO):
  - «corrido» (la de la tablet desde la 124b, y la de fábrica con el micrófono
    USB): se manda todo, en tramos de 45 s, y decide Whisper. En el local se
    midió que es mucho mejor que mandar sólo lo que un detector cree que es voz.
  - «voz»: sólo los tramos con voz según webrtcvad (la primera versión, para
    la cámara).

SÓLO LOS RATOS CON VOZ, CON MARGEN (2026-11-28). Desde que lo que se oye lo
escucha un modelo que recibe audio y cobra por segundo, mandar los ratos en
que no habla nadie es pagar por nada: en el local, tres cuartos del tiempo no
hay voz. El modo «voz» vuelve a servir, pero con más aire que el de la primera
versión, para no cortar frases ni partir una charla: OIDO_SILENCIO_MS es
cuánto silencio cierra un tramo (de fábrica 700; con 2000 una pausa entre dos
frases no lo corta) y OIDO_PREROLL_MS, cuánto se guarda de antes de la primera
voz (de fábrica 240). Lo de «corrido es mucho mejor» se midió con Whisper, que
necesitaba el contexto de corrido.

LA PUERTA DE NIVEL (2026-11-28). Medido en el local: el detector de voz solo
deja pasar un tercio de los cuadros, pero con el margen eso termina siendo el
80 % del audio, porque también toma por voz la música y las charlas lejanas.
OIDO_PUERTA_DB pide además que el cuadro suene esa cantidad de decibeles por
encima del ruido de fondo del último minuto (`Piso`): con 14, queda cerca del
40 % del audio, que es la voz que está cerca del mostrador. Vacío = sin puerta.

Como en la tablet, el audio se amplifica según la sensibilidad que el dueño
elige en su panel (Máxima, Alta, Normal), con un tope para que una voz pegada
al micrófono no sature. El equipo la vuelve a preguntar cada cinco minutos.

La subida va en un hilo aparte: si la red tarda, la grabación no se corta.

VARIAS CÁMARAS, CADA UNA EN SU CANAL (169). Pedido de Martín del
2026-12-01. Con OIDO_CAMARAS=1:Caja,2:Salón escuchan las cámaras 1 y 2 a la
vez, cada una en su hilo (`escuchar`) con su propio corte en tramos y su piso
de ruido, y cada tramo sale con el nombre de su canal: el servidor arma las
ventanas de cada una por separado y Gemini las oye juntas pero sin mezclar,
sabiendo que la misma charla puede llegar por dos lados. La subida y el
latido son de todas: si alguna se calla, el latido dice «sin señal». Sin
OIDO_CAMARAS, una sola cámara, como siempre. Los datos de cada cámara son
los de Frigate: FRIGATE_CAMARA_IP la primera, FRIGATE_CAMARA2_IP la segunda…

Cada tramo va como WAV mono, 16 bits, 16 kHz, que es lo que el servidor pide
(si no coincide, lo descarta). El equipo abre el «día» de la caja con el PIN,
igual que la tablet, y lo mantiene vivo con un latido por minuto.

La cuenta (Segmentador, Corrido, realzar), el trato con el servidor (Caja) y la
cola de subida (Mensajero) no dependen de ffmpeg, de la red ni de una
biblioteca de voz: se prueban con audio y respuestas de mentira
(test_oido.py). ffmpeg y webrtcvad se usan sólo en main().

SALIR SI LA CÁMARA NO VUELVE (2026-12-10). En una PC (el instalador del
panel) nadie corrige el .env a mano: si el router le cambia la dirección a la
cámara, este programa se quedaría buscándola para siempre donde ya no está.
Con OIDO_SALIR_S (segundos; vacío o 0 = nunca, lo de siempre en el equipo del
local) el programa TERMINA cuando ninguna cámara dio audio en ese tiempo: el
que lo corre la vuelve a buscar en la red por su placa y lo arranca de nuevo.

SÓLO CON EL LOCAL ABIERTO (2026-12-11). Pedido de Martín: el audio se manda
entre la hora en que abre el local y la hora en que cierra (ABRE y CIERRA del
.env, las mismas que ya usa la cámara; puede cerrar pasada la medianoche).
Fuera de ese horario el programa sigue prendido, sigue el ruido de fondo y
manda su latido, pero no arma ni manda ningún tramo: en un local donde algo
suena toda la noche se pagaba por escuchar eso. Sin ABRE o sin CIERRA (la PC
de un negocio que no cargó horario) manda siempre, como antes. OIDO_SIEMPRE=si
vuelve a mandar a toda hora sin tocar el horario de la cámara.
"""
from __future__ import annotations

import io
import json
import logging
import math
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.request
import wave
from array import array
from collections import deque
from datetime import datetime, timedelta, timezone

log = logging.getLogger("oido")

VERSION = "equipo-oido-2026-12-11"
ZONA = timezone(timedelta(hours=-3))        # la hora del local: Argentina, sin horario de verano

# El formato que pide el servidor. Un tramo que no coincida lo descarta.
RATE = 16000
CANALES = 1
ANCHO = 2                                   # 16 bits
FRAME_MS = 20                               # webrtcvad acepta 10, 20 o 30 ms
FRAME_BYTES = (RATE * FRAME_MS // 1000) * ANCHO      # 640 bytes

INICIO_VOZ_MS = 160                         # cuánta voz seguida hace falta para empezar un tramo
SILENCIO_FIN_MS = 700                       # cuánto silencio cierra el tramo
PRE_ROLL_MS = 240                           # lo que se guarda de antes del primer «sí, es voz»
TRAMO_MAX_S = 45                            # un tramo no pasa de esto (45 s de WAV ≈ 1,4 MB: entra en nginx)

INICIO_VOZ_FRAMES = INICIO_VOZ_MS // FRAME_MS
SILENCIO_FIN_FRAMES = SILENCIO_FIN_MS // FRAME_MS
PRE_ROLL_FRAMES = PRE_ROLL_MS // FRAME_MS
TRAMO_MAX_FRAMES = TRAMO_MAX_S * 1000 // FRAME_MS

LATIDO_S = 55                               # cada cuánto el equipo le dice al servidor que sigue vivo
ESPERA_PIN_S = 900                          # un PIN rechazado no se vuelve a probar por 15 minutos
ESPERA_APAGADO_S = 900                      # ni un «el oído no está prendido» (403): se vuelve a probar en 15 minutos
SENSIBILIDAD_S = 300                        # cada cuánto se pregunta la sensibilidad que eligió el dueño
COLA_MAX = 4                                # tramos esperando subir (unos 3 minutos); de ahí, se tira el más viejo
REINTENTO_S = 5                             # si la red falló, cuánto se espera para reintentar
SIN_MIC_S = 30                              # sin micrófono, cada cuánto se vuelve a buscar

# Lo que el servidor contesta cuando el problema es de la red o de él: se reintenta.
REINTENTAR = (0, 429, 500, 502, 503, 504)


def wav_de(pcm: bytes) -> bytes:
    """Un WAV mono de 16 bits a 16 kHz con ese PCM crudo."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(CANALES)
        w.setsampwidth(ANCHO)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def nivel_db(pcm: bytes) -> float:
    """El nivel de un pedazo de audio, en dB (0 = lo más fuerte que entra; -120 = silencio)."""
    m = array("h")
    m.frombytes(pcm[:len(pcm) - (len(pcm) % 2)])
    if not m:
        return -120.0
    rms = math.sqrt(sum(x * x for x in m) / len(m)) / 32768.0
    return max(-120.0, 20 * math.log10(rms)) if rms > 0 else -120.0


# ── La amplificación: la misma idea que la cadena natural de la tablet ───────

# Cuánto amplifica como mucho según la sensibilidad del panel (el umbral que
# manda el servidor): la misma cuenta que la tablet (gananciaNaturalDe):
# ×24 en Máxima, ×12 en Alta, ×6 en Normal.
def ganancia_de(umbral: float) -> float:
    return 24.0 if umbral <= 0.35 else 12.0 if umbral <= 0.5 else 6.0


UMBRAL_DE_FABRICA = 0.5                     # Alta, hasta que el servidor diga otra cosa
TOPE = 16422                                # −6 dB: de acá para arriba, el tope (el de la tablet, TOPE_B)
TOPE_RAZON = 20


def realzar(pcm: bytes, gmax: float) -> tuple:
    """El tramo amplificado. Devuelve (el audio, la ganancia que se usó).

    En la tablet la amplificación es fija porque el micrófono es siempre el
    mismo. Un micrófono USB puede venir mucho más fuerte: amplificarlo ×24
    aplastaría todo contra el tope. Por eso la ganancia se elige por tramo:
    la de la sensibilidad, salvo que con menos ya alcance para que casi todo
    el tramo (el 95 % de sus pedazos de 20 ms) quede por debajo del tope. Lo
    que igual pasa del tope (un golpe, una voz pegada) se aplasta en vez de
    romperse. Nunca baja el volumen: como mucho, lo deja como está."""
    m = array("h")
    m.frombytes(pcm[:len(pcm) - (len(pcm) % 2)])
    if not m:
        return pcm, 1.0
    paso = RATE * FRAME_MS // 1000
    picos = sorted(max(max(m[i:i + paso]), -min(m[i:i + paso])) for i in range(0, len(m), paso))
    p95 = picos[min(len(picos) - 1, int(len(picos) * 0.95))]
    g = max(1.0, min(gmax, TOPE / max(1, p95)))
    if g == 1.0:
        return pcm, 1.0
    salida = array("h", bytes(len(m) * 2))
    for i, x in enumerate(m):
        y = x * g
        a = -y if y < 0 else y
        if a > TOPE:
            a = min(32767.0, TOPE + (a - TOPE) / TOPE_RAZON)
            y = -a if y < 0 else a
        salida[i] = int(y)
    return salida.tobytes(), round(g, 2)


# ── La cadena del navegador (OIDO_CADENA) ────────────────────────────────────
#
# El mejor día del oído fue el 2026-11-12: el micrófono lo abría la web de la
# caja en el navegador de la PC, que antes de entregar el audio le pasa su
# propia limpieza (filtro de ruido y ganancia automática). Esa limpieza es una
# biblioteca abierta (la de WebRTC), y acá se le aplica la misma al audio de la
# cámara, para medir cuánto de aquel día era la limpieza y cuánto que el
# micrófono estaba al lado del cajero.
#   OIDO_CADENA=natural    lo de siempre: el audio como viene, amplificado (de fábrica)
#   OIDO_CADENA=navegador  siempre con la limpieza del navegador
#   OIDO_CADENA=turnos     media hora cada una, por el reloj: así se comparan
#                          contra los tickets, como se hizo con la tablet (124)
# La cancelación de eco del navegador no se emula: no hay parlante que cancelar.
NAVEGADOR_RUIDO = 3                         # el filtro de ruido en «alto», como lo pone Chrome (0 a 4)
NAVEGADOR_NIVEL = 3                         # la ganancia automática apunta a −3 dB del tope (0 la apaga)
BLOQUE_S = 30 * 60


def cadena() -> str:
    v = os.environ.get("OIDO_CADENA", "").strip().lower()
    return v if v in ("navegador", "turnos") else "natural"


def turno_de(t: float) -> int:
    """0 o 1: qué media hora es. La misma cuenta que el servidor (kiosco.py,
    `turno_de`); se le suma el día para que una hora no caiga siempre igual."""
    s = int(t)
    return (s // BLOQUE_S + s // 86400) % 2


def toca_navegador(cad: str, t: float) -> bool:
    """Si en ese momento se escucha con la limpieza del navegador (en `turnos`, el turno 1)."""
    return cad == "navegador" or (cad == "turnos" and turno_de(t) == 1)


class Navegador:
    """La limpieza del navegador, cuadro por cuadro. La biblioteca trabaja de a
    10 ms y los cuadros son de 20: se parten en dos. `procesar10` se puede
    reemplazar en las pruebas, que no tienen la biblioteca."""

    def __init__(self, procesar10=None):
        if procesar10 is None:
            from webrtc_noise_gain import AudioProcessor   # sólo hace falta acá
            ap = AudioProcessor(NAVEGADOR_NIVEL, NAVEGADOR_RUIDO)
            procesar10 = lambda b: ap.Process10ms(b).audio  # noqa: E731
        self.procesar10 = procesar10

    def cuadro(self, pcm: bytes) -> bytes:
        mitad = len(pcm) // 2
        return bytes(self.procesar10(pcm[:mitad])) + bytes(self.procesar10(pcm[mitad:]))


# ── El ruido de fondo, para la puerta de nivel ───────────────────────────────

PISO_CUADROS = 3000                         # un minuto de cuadros de 20 ms
PISO_CADA = 50                              # el piso se vuelve a calcular una vez por segundo
PISO_MIN_CUADROS = 250                      # con menos de 5 s todavía no se sabe: pasa todo


class Piso:
    """El ruido de fondo del último minuto: el nivel que supera el 90 % de los
    cuadros. Se le pasa el nivel (dB) de cada cuadro y devuelve el piso; hasta
    juntar unos segundos devuelve −120, o sea que la puerta deja pasar todo."""

    def __init__(self):
        self.niveles: deque = deque(maxlen=PISO_CUADROS)
        self.piso = -120.0
        self.desde_calculo = 0

    def cuadro(self, db: float) -> float:
        self.niveles.append(db)
        self.desde_calculo += 1
        if self.desde_calculo >= PISO_CADA and len(self.niveles) >= PISO_MIN_CUADROS:
            self.desde_calculo = 0
            orden = sorted(self.niveles)
            self.piso = orden[len(orden) // 10]
        return self.piso


def pasa_la_puerta(db: float, piso: float, puerta_db: float | None) -> bool:
    """Si un cuadro suena lo bastante por encima del ruido de fondo. Sin puerta, siempre."""
    return puerta_db is None or db >= piso + puerta_db


# ── La cuenta: de los cuadros de audio a los tramos ──────────────────────────

class Segmentador:
    """Junta los cuadros (20 ms) en tramos de voz. Se le pasa, por cuadro, si
    es voz o no (afuera lo decide webrtcvad) y la hora de reloj del cuadro.
    Devuelve un tramo cuando se cierra (por silencio o por llegar al tope)."""

    def __init__(self, silencio_ms: int = SILENCIO_FIN_MS, pre_ms: int = PRE_ROLL_MS):
        self.en_voz = False
        self.buffer: list[bytes] = []
        self.pre: list[bytes] = []          # los últimos cuadros, para el pre-roll
        self.voz_seguida = 0
        self.silencio = 0
        self.desde = 0.0
        self.silencio_fin = max(1, int(silencio_ms) // FRAME_MS)     # cuántos cuadros de silencio cierran el tramo
        self.pre_roll = max(0, int(pre_ms) // FRAME_MS)              # cuántos se guardan de antes de la primera voz

    def _cerrar(self) -> dict:
        tramo = {"pcm": b"".join(self.buffer), "dur": round(len(self.buffer) * FRAME_MS / 1000.0, 2),
                 "desde": self.desde}
        self.en_voz, self.buffer, self.voz_seguida, self.silencio = False, [], 0, 0
        return tramo

    def cuadro(self, pcm: bytes, es_voz: bool, t: float) -> dict | None:
        """Un cuadro de FRAME_BYTES. Devuelve un tramo si se acaba de cerrar."""
        if not self.en_voz:
            self.pre.append(pcm)
            if len(self.pre) > max(self.pre_roll, INICIO_VOZ_FRAMES):
                self.pre.pop(0)
            self.voz_seguida = self.voz_seguida + 1 if es_voz else 0
            if self.voz_seguida >= INICIO_VOZ_FRAMES:
                self.en_voz, self.silencio = True, 0
                self.buffer = list(self.pre[-self.pre_roll:]) if self.pre_roll else list(self.pre[-INICIO_VOZ_FRAMES:])
                self.desde = t - len(self.buffer) * FRAME_MS / 1000.0
                self.pre = []
            return None
        self.buffer.append(pcm)
        self.silencio = 0 if es_voz else self.silencio + 1
        if self.silencio >= self.silencio_fin or len(self.buffer) >= TRAMO_MAX_FRAMES:
            return self._cerrar()
        return None

    def cortar(self) -> dict | None:
        """Lo que haya en curso, cerrado a la fuerza (al apagar o al cambiar el día)."""
        return self._cerrar() if self.en_voz and self.buffer else None


class Corrido:
    """De corrido: todo el audio, en tramos de TRAMO_MAX_S, sin mirar si hay
    voz (lo decide Whisper). Mismo trato que el Segmentador: `t` es la hora de
    reloj del cuadro, y la hora del tramo es la de su primer cuadro."""

    def __init__(self):
        self.buffer: list[bytes] = []
        self.desde = 0.0

    def cuadro(self, pcm: bytes, es_voz: bool, t: float) -> dict | None:
        if not self.buffer:
            self.desde = t
        self.buffer.append(pcm)
        return self._cerrar() if len(self.buffer) >= TRAMO_MAX_FRAMES else None

    def _cerrar(self) -> dict:
        tramo = {"pcm": b"".join(self.buffer), "dur": round(len(self.buffer) * FRAME_MS / 1000.0, 2),
                 "desde": self.desde}
        self.buffer = []
        return tramo

    def cortar(self) -> dict | None:
        """Lo que haya, si alcanza para que valga mandarlo (un segundo o más)."""
        if len(self.buffer) * FRAME_MS >= 1000:
            return self._cerrar()
        self.buffer = []
        return None


# ── Lo que se manda al servidor ──────────────────────────────────────────────

def _multipart(campos: dict, nombre: str, datos: bytes, tipo: str) -> tuple:
    """Un cuerpo multipart/form-data con los campos y el archivo. Devuelve
    (cuerpo, content-type)."""
    borde = "----autcalaequipo" + secrets.token_hex(8)
    cuerpo = bytearray()
    for k, v in campos.items():
        cuerpo += (f"--{borde}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode("utf-8")
    cuerpo += (f"--{borde}\r\nContent-Disposition: form-data; name=\"archivo\"; filename=\"{nombre}\"\r\n"
               f"Content-Type: {tipo}\r\n\r\n").encode("utf-8")
    cuerpo += datos + f"\r\n--{borde}--\r\n".encode("utf-8")
    return bytes(cuerpo), f"multipart/form-data; boundary={borde}"


class Caja:
    """Entra con el PIN, abre el día y manda los tramos de audio, igual que la
    tablet. Un PIN rechazado no se vuelve a probar enseguida: trabaría la caja
    del local. `ultimo` es el código de la última respuesta (0 = sin red)."""

    def __init__(self, api: str, local_id: str, pin: str, pedir=None, puesto: str = ""):
        self.api, self.local_id, self.pin = api.rstrip("/"), local_id, pin
        self.token, self.turno, self.no_antes, self.apagado_hasta = "", "", 0.0, 0.0
        self.puesto = puesto
        self.ultimo = 0
        self.pedir = pedir or self._pedir

    @staticmethod
    def _pedir(url: str, cuerpo: bytes | None, cabeceras: dict) -> tuple:
        pedido = urllib.request.Request(url, data=cuerpo, method="POST" if cuerpo is not None else "GET",
                                        headers={"User-Agent": "autcala-equipo-oido/2", **cabeceras})
        try:
            with urllib.request.urlopen(pedido, timeout=30) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            return e.code, {}
        except (urllib.error.URLError, OSError, ValueError):
            return 0, {}                     # sin red, o una respuesta rota: se reintenta más tarde

    def _json(self, ruta: str, cuerpo: dict, con_token: bool) -> tuple:
        cab = {"Content-Type": "application/json"}
        if con_token:
            cab["X-Caja-Token"] = self.token
        codigo, r = self.pedir(f"{self.api}{ruta}", json.dumps(cuerpo).encode("utf-8"), cab)
        self.ultimo = codigo
        return codigo, r

    def _entrar(self, ahora: float) -> bool:
        if ahora < self.no_antes:
            return False
        codigo, r = self._json(f"/comercios/caja/{self.local_id}/entrar", {"pin": self.pin}, False)
        if codigo == 200 and r.get("token"):
            self.token = r["token"]
            return True
        if codigo in (401, 429):
            self.no_antes = ahora + ESPERA_PIN_S
            log.error("el servidor no aceptó el PIN (%s): vuelvo a probar en 15 minutos", codigo)
        else:
            log.warning("no pude entrar (%s)", codigo)
        return False

    def _abrir(self, ahora: float) -> bool:
        codigo, r = self._json("/comercios/caja/turno/abrir", {"cajero": "equipo"}, True)
        if codigo == 401:
            self.token = ""
            if not self._entrar(ahora):
                return False
            codigo, r = self._json("/comercios/caja/turno/abrir", {"cajero": "equipo"}, True)
        turno = (r.get("turno") or {}).get("id") if codigo == 200 else None
        if turno:
            self.turno = turno
            if r.get("token"):
                self.token = r["token"]      # abrir el día trae un token nuevo, de 30 horas
            return True
        log.warning("no pude abrir el día (%s)", codigo)
        return False

    def _listo(self, ahora: float) -> bool:
        if ahora < self.apagado_hasta:
            return False
        if not self.token and not self._entrar(ahora):
            return False
        if not self.turno and not self._abrir(ahora):
            return False
        return True

    def _subir(self, campos: dict, pcm: bytes) -> int:
        cuerpo, tipo = _multipart(campos, "tramo.wav", wav_de(pcm), "audio/wav")
        codigo, _ = self.pedir(f"{self.api}/comercios/caja/turno/{self.turno}/oido", cuerpo,
                               {"Content-Type": tipo, "X-Caja-Token": self.token})
        self.ultimo = codigo
        return codigo

    def mandar_tramo(self, pcm: bytes, dur: float, desde: float, ahora: float, puesto: str = "") -> bool:
        """Un tramo al oído del servidor. True si lo guardó (o si no tiene
        sentido reintentarlo). Con False, `ultimo` dice si conviene reintentar
        (REINTENTAR). `puesto`: el canal de la cámara que lo oyó, con varias (169)."""
        if not self._listo(ahora):
            return False
        campos = {"duracion_s": f"{dur:.2f}",
                  "capturado_en": datetime.fromtimestamp(desde, timezone.utc).isoformat()}
        if puesto or self.puesto:
            # En un local con varios equipos, cuál es este (125); con varias cámaras, cuál la oyó (169).
            campos["puesto"] = puesto or self.puesto
        codigo = self._subir(campos, pcm)
        if codigo == 401:                    # el token venció: se entra de nuevo
            self.token = self.turno = ""
            if not self._listo(ahora):
                return False
            codigo = self._subir(campos, pcm)
        if codigo in (404, 409):             # el día se cerró (cambió de día): se abre el nuevo la próxima
            self.turno = ""
            return False
        if codigo == 403:                    # el oído del servidor no está prendido para este local
            # Antes de la 196 esto lo dejaba mudo hasta que alguien reiniciara el equipo: un solo 403 (el
            # operador que apaga y prende el oído, un rechazo suelto de la red) y el local no se oía más.
            self.apagado_hasta = ahora + ESPERA_APAGADO_S
            log.error("el oído del servidor no está prendido para este local: no mando audio y pruebo de nuevo en 15 minutos")
            return False
        if codigo == 413:                    # el tramo quedó grande: se descarta, no se reintenta
            log.warning("un tramo quedó demasiado grande y se descartó")
            return True
        if codigo == 200:
            return True
        log.warning("el servidor contestó %s al tramo", codigo or "nada (¿sin internet?)")
        return False

    def sensibilidad(self, ahora: float) -> float | None:
        """El umbral de la sensibilidad que el dueño eligió en su panel (lo
        mismo que lee la tablet con la publicidad). None si no se pudo saber."""
        if not self._listo(ahora):
            return None
        codigo, r = self.pedir(f"{self.api}/comercios/caja/kiosco/anuncios", None, {"X-Caja-Token": self.token})
        self.ultimo = codigo
        if codigo == 401:
            self.token = self.turno = ""
        try:
            u = float(((r or {}).get("oido") or {}).get("umbral"))
            return u if 0.05 <= u <= 0.95 else None
        except (TypeError, ValueError):
            return None

    def latido(self, ahora: float, datos: dict | None = None) -> None:
        """Cada minuto, decir que el equipo sigue oyendo, para que el servidor
        no avise «la caja dejó de responder», con lo que le pasó al micrófono
        en ese minuto (sólo números). Si el micrófono no manda nada, lo dice
        (`mic: sin_senal`): el servidor le avisa al dueño."""
        if not self._listo(ahora):
            return
        cuerpo = {"escuchando": True, "detector": "servidor", "mic": "ok", "palabras": False,
                  "version": VERSION, **(datos or {})}
        codigo, _ = self._json(f"/comercios/caja/turno/{self.turno}/latido", cuerpo, True)
        if codigo in (404, 409):
            self.turno = ""
        elif codigo == 401:
            self.token = self.turno = ""


class SoloOir:
    """Para probar en casa (MANDAR=no): no manda nada. Escribe en el registro
    lo que oyó y lo da por enviado."""
    ultimo = 200

    def mandar_tramo(self, pcm: bytes, dur: float, desde: float, ahora: float, puesto: str = "") -> bool:
        log.info("%soí un tramo de %.1f s, a %.0f dB (no lo mando: MANDAR=no)",
                 f"[{puesto}] " if puesto else "", dur, nivel_db(pcm))
        return True

    def sensibilidad(self, ahora: float) -> float | None:
        return None

    def latido(self, ahora: float, datos: dict | None = None) -> None:
        log.info("latido: %s", json.dumps(datos or {}, ensure_ascii=False))


class Mensajero:
    """La cola de subida, en memoria. La captura deja los tramos y el latido
    acá y sigue grabando; un hilo aparte los sube. Si la red se corta, se
    reintenta cada REINTENTO_S; si se juntan más de COLA_MAX tramos, se tira el
    más viejo. Nada va al disco."""

    def __init__(self, caja, reloj=time.time, gmax=None, canales: int = 1):
        self.caja, self.reloj = caja, reloj
        self.cola_max = COLA_MAX * max(1, canales)     # con varias cámaras, lugar para las de todas (169)
        # Cuánto se puede amplificar como mucho (la sensibilidad del panel, u OIDO_GANANCIA).
        self.gmax = gmax or (lambda: ganancia_de(self.umbral))
        self.cola: deque = deque()
        self.latido_pendiente: dict | None = None
        self.umbral = UMBRAL_DE_FABRICA
        self.prox_sensibilidad = 0.0
        self.perdidos = 0                    # tramos tirados porque la cola se llenó
        self.errores = 0                     # subidas que fallaron (se reintentan)
        self.ganancia = 0.0                  # la del último tramo que se amplificó
        self.nivel_max = -120.0              # el nivel más alto de lo que se subió, ya amplificado
        self.lock = threading.Lock()
        self.hay = threading.Event()

    def tramo(self, t: dict) -> None:
        with self.lock:
            if len(self.cola) >= self.cola_max:
                self.cola.popleft()
                self.perdidos += 1
            self.cola.append(t)
        self.hay.set()

    def latir(self, datos: dict) -> None:
        with self.lock:
            self.latido_pendiente = datos
        self.hay.set()

    def paso(self) -> bool:
        """Una cosa por vez: la sensibilidad si toca, el latido si hay, o el
        tramo más viejo. Devuelve True si hay que esperar antes de seguir (la
        red falló o no había nada)."""
        ahora = self.reloj()
        if ahora >= self.prox_sensibilidad:
            self.prox_sensibilidad = ahora + SENSIBILIDAD_S
            u = self.caja.sensibilidad(ahora)
            if u is not None and u != self.umbral:
                log.info("la sensibilidad del panel cambió: amplifico hasta ×%g", ganancia_de(u))
                self.umbral = u
        with self.lock:
            latido, self.latido_pendiente = self.latido_pendiente, None
        if latido is not None:
            self.caja.latido(ahora, latido)
        with self.lock:
            t = self.cola[0] if self.cola else None
        if t is None:
            return True
        if "g" not in t:
            # La amplificación se hace acá y no al grabar: lleva un rato y la grabación no espera.
            t["pcm"], t["g"] = realzar(t["pcm"], self.gmax())
            self.ganancia = t["g"]
            self.nivel_max = max(self.nivel_max, nivel_db(t["pcm"]))
        if t.get("puesto"):
            hecho = self.caja.mandar_tramo(t["pcm"], t["dur"], t["desde"], ahora, puesto=t["puesto"])
        else:
            hecho = self.caja.mandar_tramo(t["pcm"], t["dur"], t["desde"], ahora)
        reintentar = not hecho and getattr(self.caja, "ultimo", 0) in REINTENTAR and ahora >= getattr(self.caja, "apagado_hasta", 0.0)
        if reintentar:
            self.errores += 1
            return True
        with self.lock:
            if self.cola and self.cola[0] is t:
                self.cola.popleft()
        return False

    def correr(self) -> None:
        while True:
            try:
                esperar = self.paso()
            except Exception as e:  # noqa: BLE001
                log.error("la subida falló (%s)", type(e).__name__)
                esperar = True
            if esperar:
                self.hay.wait(REINTENTO_S)
                self.hay.clear()


# ── De dónde sale el audio ───────────────────────────────────────────────────

class SinMicrofono(Exception):
    pass


MAX_CAMARAS = 6


def prefijo(n: int) -> str:
    """Cómo empiezan en el .env los datos de la cámara n: FRIGATE_CAMARA_ la
    primera (como siempre) y FRIGATE_CAMARA2_, FRIGATE_CAMARA3_… las demás (169)."""
    return "FRIGATE_CAMARA_" if n == 1 else f"FRIGATE_CAMARA{n}_"


def url_rtsp(n: int = 1) -> str:
    """La dirección RTSP de la cámara n para el audio. La primera usa el canal
    OIDO_RUTA (por defecto /stream1, el de mejor audio); las demás, su
    FRIGATE_CAMARAn_RUTA. El usuario y la clave son los de la cámara, si tiene
    los suyos, o los de siempre del .env (ya vienen codificados para la URL)."""
    p = prefijo(n)
    usuario = os.environ.get(p + "USER", "") if n > 1 else ""
    clave = os.environ.get(p + "PASSWORD", "") if n > 1 else ""
    if not usuario:
        usuario = os.environ.get("FRIGATE_RTSP_USER", "")
        clave = os.environ.get("FRIGATE_RTSP_PASSWORD", "")
    ip = os.environ.get(p + "IP", "")
    puerto = os.environ.get(p + "PUERTO", "") or "554"
    ruta = os.environ.get("OIDO_RUTA", "/stream1") if n == 1 else (os.environ.get(p + "RUTA", "") or "/stream1")
    cred = f"{usuario}:{clave}@" if usuario else ""
    return f"rtsp://{cred}{ip}:{puerto}{ruta}"


def canales() -> list:
    """Las cámaras que escuchan, con el nombre de su canal (169):
    OIDO_CAMARAS=1:Caja,2:Salón. Cada una manda su audio aparte, como un puesto
    del local, y el servidor no las mezcla. Vacío (lo de siempre): una sola, la
    cámara 1, con OIDO_PUESTO. Devuelve [(número, nombre del canal)]."""
    salida, vistos = [], set()
    for parte in os.environ.get("OIDO_CAMARAS", "").split(","):
        numero, _, nombre = parte.strip().partition(":")
        try:
            n = int(numero)
        except ValueError:
            continue
        nombre = " ".join(nombre.split())[:30] or f"Cámara {n}"
        if 1 <= n <= MAX_CAMARAS and n not in vistos:
            vistos.add(n)
            salida.append((n, nombre))
    return salida or [(1, os.environ.get("OIDO_PUESTO", "").strip().lower())]


def mic_usb(tarjetas: str) -> str:
    """El primer micrófono USB de la lista de tarjetas de sonido de Linux
    (/proc/asound/cards), como lo pide ffmpeg: plughw:CARD=<nombre>,DEV=0
    (plughw convierte solo a 16 kHz y un canal). Vacío si no hay ninguno."""
    for linea in (tarjetas or "").splitlines():
        m = re.match(r"\s*\d+\s+\[(\S+)\s*\]:\s*(\S+)", linea)
        if m and "usb" in m.group(2).lower():
            return f"plughw:CARD={m.group(1)},DEV=0"
    return ""


def fuente() -> str:
    return os.environ.get("OIDO_FUENTE", "rtsp").strip().lower() or "rtsp"


def _entrada(n: int = 1) -> list:
    """Los argumentos de ffmpeg para la FUENTE del audio: un micrófono USB en
    la Pi (OIDO_FUENTE=usb; OIDO_MIC elige uno, si no, el primero que haya),
    la cámara n por RTSP (rtsp, por defecto) o el micrófono de una PC Windows
    (mic, con OIDO_MIC = el nombre del micrófono)."""
    f = fuente()
    if f == "usb":
        mic = os.environ.get("OIDO_MIC", "").strip()
        if not mic:
            try:
                with open("/proc/asound/cards", encoding="utf-8", errors="replace") as a:
                    mic = mic_usb(a.read())
            except OSError:
                mic = ""
        if not mic:
            raise SinMicrofono("no encuentro un micrófono USB enchufado")
        return ["-f", "alsa", "-i", mic]
    if f == "mic":
        mic = os.environ.get("OIDO_MIC", "").strip()
        if not mic:
            raise SystemExit("Falta OIDO_MIC: el nombre del micrófono. Listalos con:\n"
                             "  ffmpeg -hide_banner -list_devices true -f dshow -i dummy")
        return ["-f", "dshow", "-i", "audio=" + mic]
    # -timeout: si la conexión RTSP se cuelga (el Wi-Fi de la cámara es
    # inestable), ffmpeg corta a los 10 s y main() lo vuelve a arrancar, en vez
    # de quedar colgado para siempre.
    return ["-rtsp_transport", "tcp", "-timeout", "10000000", "-i", url_rtsp(n)]


# El filtro de ffmpeg que limpia el ruido. Con OIDO_DENOISE vacío o "no" no
# toca nada. OJO: en el local, limpiar el audio antes de Whisper le jugó en
# contra (la prueba de DeepFilterNet, 2026-11-23: casi sin texto). Queda para
# probar, apagado.
DENOISE_DEFECTO = "highpass=f=150,afftdn=nf=-25:tn=1"


def _filtro_denoise() -> str:
    v = os.environ.get("OIDO_DENOISE", "").strip()
    if not v or v.lower() in ("no", "0", "false"):
        return ""
    if v.lower() in ("si", "sí", "1", "true"):
        return DENOISE_DEFECTO
    return v


def capturar(n: int = 1):
    """Los cuadros de audio de la cámara n (o del micrófono), de a
    FRAME_BYTES, con ffmpeg. Corta cuando ffmpeg se cae (se desenchufó el
    micrófono, se cortó la cámara); `escuchar` lo vuelve a arrancar."""
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error"] + _entrada(n) + ["-vn"]
    filtro = _filtro_denoise()
    if filtro:
        cmd += ["-af", filtro]
    cmd += ["-ac", str(CANALES), "-ar", str(RATE), "-f", "s16le", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    try:
        yield from cuadros_de(proc.stdout.read)
    finally:
        proc.kill()
        proc.wait()


def minutos_de(texto: str) -> int:
    """«07:30» → 450. Lo que no se entiende, -1."""
    try:
        h, m = (int(x) for x in texto.strip().split(":"))
    except (AttributeError, ValueError):
        return -1
    return h * 60 + m if 0 <= h < 24 and 0 <= m < 60 else -1


def cerrado(t: float, abre: str, cierra: str) -> bool:
    """Si el local está cerrado en ese momento (igual que en el puente de la
    cámara). Sirve también cuando cierra pasada la medianoche (abre 08:00,
    cierra 02:00). Sin horario, o con uno que no se entiende, nunca."""
    a, c = minutos_de(abre), minutos_de(cierra)
    if a < 0 or c < 0 or a == c:
        return False
    local = datetime.fromtimestamp(t, ZONA)
    ahora = local.hour * 60 + local.minute
    abierto = a <= ahora < c if a < c else (ahora >= a or ahora < c)
    return not abierto


def horario() -> tuple:
    """(abre, cierra) del .env, o ("", "") si no hay horario o si OIDO_SIEMPRE lo saltea."""
    if os.environ.get("OIDO_SIEMPRE", "no").strip().lower() in ("si", "sí", "1", "true"):
        return "", ""
    abre, cierra = os.environ.get("ABRE", "").strip(), os.environ.get("CIERRA", "").strip()
    return (abre, cierra) if minutos_de(abre) >= 0 and minutos_de(cierra) >= 0 and abre != cierra else ("", "")


def toca_salir(ultimo_audio: float, ahora: float, salir_s: float) -> bool:
    """Si ya pasó tanto sin audio que conviene terminar para que vuelvan a
    buscar la cámara (OIDO_SALIR_S). Con 0, nunca."""
    return salir_s > 0 and ahora - ultimo_audio >= salir_s


def cuadros_de(leer):
    """Los cuadros enteros, de a FRAME_BYTES, de lo que va entregando `leer`.
    Un pipe puede entregar menos de lo pedido sin que se haya terminado: se
    junta hasta completar el cuadro. Termina cuando `leer` ya no da nada."""
    resto = b""
    while True:
        datos = leer(FRAME_BYTES - len(resto))
        if not datos:
            return
        resto += datos
        if len(resto) == FRAME_BYTES:
            yield resto
            resto = b""


# ── Lo que pasó en el minuto, para el latido ────────────────────────────────

class Minuto:
    """Lo que le pasó al micrófono desde el latido anterior. Sólo números."""

    def __init__(self):
        self.cuadros = self.tramos = 0
        self.segundos = 0.0
        self.crudo_max = -120.0

    def oye(self) -> bool:
        """Sin un solo cuadro en todo el minuto, o con silencio digital puro
        (todo ceros), el micrófono está desenchufado o muteado."""
        return self.cuadros > 0 and self.crudo_max > -119

    @classmethod
    def junto(cls, minutos: list) -> "Minuto":
        """El minuto de varias cámaras (169), sumado: cuadros, tramos y segundos; el pico más alto."""
        m = cls()
        for x in minutos:
            m.cuadros += x.cuadros
            m.tramos += x.tramos
            m.segundos += x.segundos
            m.crudo_max = max(m.crudo_max, x.crudo_max)
        return m

    def para_latido(self, mensajero: Mensajero | None, variante: int) -> dict:
        errores = perdidos = 0
        umbral, ganancia, nivel = UMBRAL_DE_FABRICA, 0.0, -120.0
        if mensajero is not None:
            errores, perdidos, umbral = mensajero.errores, mensajero.perdidos, mensajero.umbral
            ganancia, nivel = mensajero.ganancia, mensajero.nivel_max
            mensajero.errores = mensajero.perdidos = 0
            mensajero.nivel_max = -120.0
        # Un corte de un segundo (ffmpeg que se reabre) no alcanza para avisar.
        oye = self.oye()
        return {
            "escuchando": True, "mic": "ok" if oye else "sin_senal", "voz": self.tramos > 0,
            "nivel": round(nivel) if nivel > -120 else None, "voz_s": round(self.segundos),
            "vosk_diag": {"cuadros": self.cuadros, "tramos": self.tramos, "segundos": round(self.segundos),
                          "errores": errores, "perdidos": perdidos, "nivel_max_db": round(nivel),
                          "crudo_max": round(self.crudo_max), "umbral": round(umbral * 100),
                          # 1 = la natural, 2 = con la limpieza del navegador (filtro de ruido y ganancia).
                          "variante": variante, "ns": int(variante == 2), "ec": 0, "agc": int(variante == 2),
                          "ganancia": round(ganancia * 10)},   # la del último tramo, por diez
        }


class Canal:
    """Una cámara que escucha (169): su número, el nombre de su canal y lo que
    le pasó en el minuto. Cada una corta su audio en tramos por su cuenta, en
    su propio hilo; la subida y el latido son de todas."""

    def __init__(self, numero: int, puesto: str = ""):
        self.numero, self.puesto = numero, puesto
        self.minuto = Minuto()
        self.limpia = False                  # si ahora se escucha con la limpieza del navegador
        self.fuera = False                   # si ahora el local está cerrado: no se arma ni se manda audio

    def cerrar_minuto(self) -> Minuto:
        m, self.minuto = self.minuto, Minuto()
        return m


def latido_de(lista: list, mensajero, variante: int) -> dict:
    """El latido del minuto, de todas las cámaras juntas. Con varias, cuenta
    cuántas son y cuántas no mandaron sonido: si alguna se calló, el
    micrófono está «sin señal» (se perdió el audio de ese lado del local)."""
    minutos = [c.cerrar_minuto() for c in lista]
    datos = Minuto.junto(minutos).para_latido(mensajero, variante)
    if len(lista) > 1:
        mudos = sum(1 for m in minutos if not m.oye())
        datos["vosk_diag"]["canales"] = len(lista)
        datos["vosk_diag"]["canales_mudos"] = mudos
        if mudos:
            datos["mic"] = "sin_senal"
    return datos


def _ms(nombre: str, de_fabrica: int, minimo: int, maximo: int) -> int:
    """Un tiempo en milisegundos leído del .env, entre sus topes. Vacío o roto = el de fábrica."""
    try:
        return max(minimo, min(maximo, int(float(os.environ.get(nombre, "").strip()))))
    except ValueError:
        return de_fabrica


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # El oído es una decisión aparte (OIDO=si): si está apagado, no toca el audio.
    if os.environ.get("OIDO", "no").strip().lower() not in ("si", "sí", "1", "true"):
        log.info("el oído está apagado (OIDO=no). No capturo audio.")
        while True:
            time.sleep(3600)
    solo = os.environ.get("MANDAR", "si").strip().lower() in ("no", "0", "false")
    falta = [k for k in ("LOCAL_ID", "PIN") if not os.environ.get(k)]
    if falta and not solo:
        raise SystemExit("Falta en el .env: " + ", ".join(falta) + " (o poné MANDAR=no para probar sin mandar)")
    f = fuente()
    if f == "mic" and not os.environ.get("OIDO_MIC"):
        raise SystemExit("Falta OIDO_MIC: el nombre del micrófono (ffmpeg -list_devices true -f dshow -i dummy)")
    # Las cámaras que escuchan (169). Con un micrófono (usb o mic) es uno solo, como siempre.
    lista = [Canal(n, p) for n, p in canales()] if f == "rtsp" else [Canal(1, os.environ.get("OIDO_PUESTO", "").strip().lower())]
    if f == "rtsp":
        sin_ip = [c.numero for c in lista if not os.environ.get(prefijo(c.numero) + "IP")]
        if sin_ip == [1]:
            raise SystemExit("Falta la cámara: corré ./instalar.sh --camara (o usá un micrófono USB: ./instalar.sh --oido)")
        if sin_ip:
            raise SystemExit("Falta la dirección de la cámara " + ", ".join(map(str, sin_ip))
                             + ": corré ./instalar.sh --camara=N para cada una, o sacala de OIDO_CAMARAS")
    varios = len(lista) > 1
    modo = (os.environ.get("OIDO_MODO", "").strip().lower() or ("corrido" if f == "usb" else "voz"))
    corrido = modo != "voz"
    fija = os.environ.get("OIDO_GANANCIA", "").strip()

    caja = SoloOir() if solo else Caja(os.environ.get("API", "https://api-bis.autcala.com/api/v1"),
                                       os.environ["LOCAL_ID"], os.environ["PIN"],
                                       puesto="" if varios else lista[0].puesto)
    def gmax() -> float:
        try:
            return max(1.0, min(50.0, float(fija)))
        except ValueError:
            return ganancia_de(mensajero.umbral)

    mensajero = Mensajero(caja, gmax=gmax, canales=len(lista))
    threading.Thread(target=mensajero.correr, name="subida", daemon=True).start()
    ajustes = {
        "corrido": corrido, "vad": int(os.environ.get("OIDO_VAD", "2")), "cadena": cadena(), "varios": varios,
        "silencio_ms": _ms("OIDO_SILENCIO_MS", SILENCIO_FIN_MS, 200, 10000),
        "pre_ms": _ms("OIDO_PREROLL_MS", PRE_ROLL_MS, 0, 3000),
        # La puerta de nivel: cuántos dB sobre el ruido de fondo tiene que sonar un cuadro para contar como voz.
        "puerta_db": float(_ms("OIDO_PUERTA_DB", 0, 0, 40)) or None,
        # Cuánto se aguanta sin audio antes de terminar, en segundos (0 = nunca): ver «SALIR SI LA CÁMARA NO VUELVE».
        "salir_s": float(_ms("OIDO_SALIR_S", 0, 0, 86400)),
        # El horario del local: fuera de él no se manda audio. Ver «SÓLO CON EL LOCAL ABIERTO».
        "horario": horario(),
    }
    if not corrido:
        import webrtcvad   # sólo hace falta acá: las pruebas no lo usan
        webrtcvad.Vad(ajustes["vad"])        # que un número raro falle ya, y no en cada cámara
    nombres = {"usb": "un micrófono USB", "mic": "el micrófono de la PC", "rtsp": "la cámara"}
    silencio_ms, pre_ms, puerta_db = ajustes["silencio_ms"], ajustes["pre_ms"], ajustes["puerta_db"]
    log.info("oído %s, por %s, %s", "de prueba: NO manda nada" if solo else "del local " + os.environ["LOCAL_ID"],
             (", ".join(f"la cámara {c.numero} («{c.puesto}»)" for c in lista) if varios else nombres.get(f, f)),
             "de corrido en tramos de 45 s" if corrido
             else f"sólo lo que suena a voz (un silencio de {silencio_ms} ms cierra el tramo; {pre_ms} ms de antes; "
                  + (f"puerta de {puerta_db:g} dB sobre el ruido de fondo)" if puerta_db else "sin puerta de nivel)"))
    if _filtro_denoise():
        log.info("limpieza de ruido activada (OIDO_DENOISE): %s", _filtro_denoise())
    if ajustes["horario"][0]:
        log.info("mando audio sólo con el local abierto: de %s a %s", *ajustes["horario"])
    else:
        log.info("sin horario del local (ABRE y CIERRA): mando audio a toda hora")

    # Cada cámara escucha en su hilo; este, cada minuto, manda el latido de todas.
    for c in lista:
        threading.Thread(target=escuchar, args=(c, mensajero, ajustes), name=f"camara{c.numero}", daemon=True).start()
    prox_latido = time.time() + LATIDO_S
    while True:
        time.sleep(1)
        ahora = time.time()
        if ahora >= prox_latido:
            mensajero.latir(latido_de(lista, mensajero, 2 if lista[0].limpia else 1 if corrido else 0))
            prox_latido = ahora + LATIDO_S


def escuchar(canal: Canal, mensajero: Mensajero, ajustes: dict) -> None:
    """Lo que hace cada cámara, para siempre: abre su audio, lo corta en tramos
    y los deja en la cola de subida (con su canal, si hay varias). Si el audio
    se corta, lo vuelve a abrir."""
    corrido, puerta_db, varios = ajustes["corrido"], ajustes["puerta_db"], ajustes["varios"]
    quien = f"[{canal.puesto}] " if varios else ""
    vad = None
    if not corrido:
        import webrtcvad
        vad = webrtcvad.Vad(ajustes["vad"])
    cad = ajustes["cadena"]
    nav = None
    if cad != "natural":
        try:
            nav = Navegador()
            log.info("%scadena de audio: %s", quien, "la limpieza del navegador, siempre" if cad == "navegador"
                     else "media hora natural y media hora con la limpieza del navegador")
        except Exception as e:  # noqa: BLE001
            log.error("%sno pude prender la limpieza del navegador (%s): sigo con la natural", quien, type(e).__name__)
            cad = "natural"
    piso = Piso()
    abre, cierra = ajustes.get("horario") or ("", "")
    salir_s = float(ajustes.get("salir_s") or 0)
    ultimo_audio = time.time()

    def dejar(tramo: dict) -> None:
        if varios:
            tramo["puesto"] = canal.puesto
        mensajero.tramo(tramo)

    while True:
        seg = Corrido() if corrido else Segmentador(ajustes["silencio_ms"], ajustes["pre_ms"])
        espera = REINTENTO_S
        try:
            for cuadro in capturar(canal.numero):
                ahora = time.time()
                ultimo_audio = ahora
                minuto = canal.minuto
                minuto.cuadros += 1
                db = nivel_db(cuadro)
                if db > minuto.crudo_max:
                    minuto.crudo_max = db
                if nav is not None:
                    # Se limpia siempre, también cuando no toca usarlo: así el filtro llega
                    # a su media hora ya acostumbrado al ruido del local.
                    limpio = nav.cuadro(cuadro)
                    toca = toca_navegador(cad, ahora)
                    if toca != canal.limpia:
                        # Al cambiar de cadena se cierra el tramo: ninguno mezcla las dos.
                        canal.limpia = toca
                        resto = seg.cortar()
                        if resto:
                            dejar(resto)
                    if canal.limpia:
                        cuadro = limpio
                # El reloj del cuadro: ahora, menos lo que dura (llega apenas termina).
                es_voz = True
                if vad:
                    es_voz = vad.is_speech(cuadro, RATE)
                    if puerta_db:
                        # El nivel es el del cuadro como va a salir (ya limpio); el piso se sigue siempre.
                        nivel = nivel_db(cuadro)
                        es_voz = pasa_la_puerta(nivel, piso.cuadro(nivel), puerta_db) and es_voz
                # Con el local cerrado no se arma ni se manda nada; el tramo que estaba abierto se suelta.
                fuera = cerrado(ahora, abre, cierra)
                if fuera != canal.fuera:
                    canal.fuera = fuera
                    log.info("%s%s", quien, f"el local cerró ({cierra}): no mando audio hasta las {abre}" if fuera
                             else f"el local abrió ({abre}): vuelvo a mandar audio")
                    if fuera:
                        seg.cortar()
                if fuera:
                    continue
                tramo = seg.cuadro(cuadro, es_voz, ahora - FRAME_MS / 1000.0)
                if tramo:
                    minuto.tramos += 1
                    minuto.segundos += tramo["dur"]
                    dejar(tramo)
            log.warning("%sse cortó el audio; lo vuelvo a abrir", quien)
        except SinMicrofono as e:
            log.error("%s%s: vuelvo a buscar en %d s", quien, e, SIN_MIC_S)
            espera = SIN_MIC_S
        except Exception as e:  # noqa: BLE001
            log.error("%sse cortó la captura (%s); reintento en %d s", quien, type(e).__name__, REINTENTO_S)
        resto = seg.cortar()
        if resto:
            dejar(resto)
        if toca_salir(ultimo_audio, time.time(), salir_s):
            log.error("%shace %d s que no llega audio: termino para que vuelvan a buscar la cámara", quien, int(time.time() - ultimo_audio))
            time.sleep(2)                # que el registro alcance a escribirse
            os._exit(3)
        time.sleep(espera)


if __name__ == "__main__":
    main()
