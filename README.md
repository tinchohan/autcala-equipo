# El equipo del local de Comercios por Autcala

Lo que corre en una Raspberry Pi 5 dentro de cada local. Hace dos cosas, y
se puede usar para una sola:

- **El oído** (alcanza con la Pi y un micrófono USB): escucha el mostrador y
  manda el audio al servidor de Autcala, que arma el resumen de cada ticket.
  Es lo mismo que hace la tablet del mostrador. Ver «La Pi como oído».
- **Las cámaras** (hace falta el AI HAT+, Hailo-8): Frigate mira las cámaras
  que el local ya tiene y un programa chico, el puente, lleva la cuenta y la
  manda al servidor. El dueño lo ve en su tablero.

**De este equipo no sale ninguna imagen.** Frigate no graba ni saca fotos
(el grabador del local ya graba) y el puente manda sólo cuentas, duraciones y
horas. Cuenta personas; no las reconoce.

En el local el equipo va sin monitor ni teclado: enchufado a la corriente y
con un cable de red al router. Se prepara una vez, antes de llevarlo.

**Estado: escrito y probado en una PC; todavía no corrió en una Pi.** El
puente tiene sus pruebas (`puente/test_puente.py`). La configuración de
Frigate sale de su documentación (versión 0.18) y de clips de las cámaras de
un local; la primera vez que arranque en una Pi puede haber algo para tocar.

## Qué hay acá

| Archivo | Qué es |
|---|---|
| `instalar.sh` | El instalador: deja todo andando, configura el equipo para un local y, si se pide, lo deja accesible desde afuera |
| `docker-compose.yml` | Levanta las cuatro piezas: Frigate, el correo interno (MQTT), el puente y el oído (sin el AI HAT+, sólo el oído) |
| `frigate/config.ejemplo.yml` | La plantilla de Frigate: las cámaras, las zonas (puerta, salón, fila, caja) y las máscaras de la calle |
| `puente/puente.py` | El puente: escucha a Frigate, cuenta, guarda en disco y manda |
| `puente/test_puente.py` | Sus pruebas: `python -X utf8 test_puente.py` |
| `oido/oido.py` | El oído: el audio de un micrófono USB (o de la cámara), en tramos, al oído del servidor (sólo con `OIDO=si`) |
| `oido/test_oido.py` | Sus pruebas: `python -X utf8 test_oido.py` |
| `.env.example` | Lo que es de cada equipo (se copia a `.env`) |

De cada equipo, y fuera del repositorio: `.env` (el local, el PIN, el
grabador) y `frigate/config.yml` (Frigate guarda ahí las zonas que se
corrigen en su pantalla). Por eso actualizar con `git pull` no los pisa.

## Instalar

Con la Pi conectada a un monitor y un teclado, como una computadora más,
abrir la terminal y escribir:

```
git clone https://github.com/tinchohan/autcala-equipo.git
cd autcala-equipo
./instalar.sh
```

Instala Docker si falta, crea el `.env` en modo de prueba (`MANDAR=no`:
cuenta pero no manda nada), baja Frigate, arma el puente y levanta todo. La
primera vez tarda varios minutos. Al final dice cómo entrar a la pantalla de
Frigate y cómo ver lo que cuenta el puente.

Se puede correr las veces que haga falta. `./instalar.sh --estado` sólo dice
cómo está cada cosa.

La pantalla de Frigate se abre en el navegador de la misma Pi, en
`https://localhost:8971`, o desde otra computadora de la misma red, en
`https://IP-DE-LA-PI:8971`.

(Si se prefiere no conectarle monitor, todo esto se puede hacer igual desde
otra computadora, entrando por SSH: `ssh usuario@IP-DE-LA-PI`. El SSH se
activa al grabar la tarjeta con Raspberry Pi Imager.)

### El controlador del Hailo

Frigate necesita su propia versión del controlador del Hailo. Instalarla
reemplaza la que pone `hailo-all`, así que **los ejemplos de `hailo-apps`
pueden dejar de andar**. Por eso el instalador no lo hace solo:

```
./instalar.sh --controlador
```

Pregunta antes de tocar nada y al terminar pide reiniciar la Pi. En
Bookworm (`cat /etc/os-release`) hay que desactivar antes, a mano, el
controlador que trae el sistema: los pasos están en la guía oficial, sección
Hailo-8, https://docs.frigate.video/frigate/installation

### Probar con clips, antes de ir al local

La plantilla arranca leyendo un clip por cámara, que se repite como si fuera
la cámara. Copiarlos a la carpeta `clips/` con estos nombres:

| Archivo | Qué ve esa cámara |
|---|---|
| `camara1.mp4` | El mostrador, desde donde se empieza a pedir. Es la que cuenta |
| `camara2.mp4` | Desde atrás de la caja, mirando a la puerta. Mide el segundo mostrador, si lo hay |
| `camara3.mp4` | El salón desde el fondo, con la vereda por los vidrios |
| `camara4.mp4` | La cocina |

Si falta alguno, Frigate muestra esa cámara caída y las otras siguen. Con
los cuatro clips en alta resolución la Pi trabaja más que en el local, donde
lee el canal liviano de cada cámara.

Qué mirar en la pantalla de Frigate:

- **Que detecte.** En la vista de la cámara, modo «Debug», con «Bounding
  boxes» y «Zones»: cada persona con su recuadro, y las zonas dibujadas.
- **Que use el Hailo.** En «System metrics», el detector tiene que decir
  unos pocos milisegundos por imagen.
- **Las zonas.** En Ajustes → «Masks / Zones» se arrastran los puntos. Lo
  que cuenta es dónde caen LOS PIES (el centro de abajo del recuadro). La
  gente de la calle no tiene que tener recuadro; la de atrás del mostrador
  sí, pero fuera de toda zona.
- **Dos mostradores.** La cámara 1 mide el mostrador principal y la 2, el
  segundo (una heladería, por ejemplo): cada una con su `fila` y su `caja`.
  La puerta y el salón van dibujados en una sola cámara, para no contar dos
  veces a la misma persona. Si el local tiene un solo mostrador, se le
  borran las dos zonas a la cámara 2.
- **La calle.** Las cámaras 2 y 3 ven la vereda por la puerta y los vidrios.
  Si alguien que pasa por afuera queda con recuadro, hay que agrandar la
  máscara de esa cámara: con el local cerrado sería un aviso falso.
- **Lo que cuenta el puente.** Cada minuto escribe lo que hubiera mandado:
  `docker compose logs -f puente`. Con un clip que se repite los números no
  significan nada: sirve para ver que entra, espera y caja se mueven.

## Ponerle un local

```
./instalar.sh --configurar
```

Pregunta, de a una cosa:

1. **El link de la caja del local** (en el panel de Autcala, «Link de la
   caja»). De ahí sale qué local es.
2. **El PIN de esa caja.** No se ve al escribirlo. El equipo entra al
   servidor igual que la caja: con ese PIN.
3. **El horario del local**, para avisar si se ve a alguien con el local
   cerrado.
4. **El grabador de las cámaras**: su IP en la red del local, el puerto
   del video (554, salvo que se haya cambiado), el usuario y la clave. Con
   eso Frigate deja los clips y pasa a leer las cámaras
   (camara1 el canal 1 del grabador, camara2 el 2, y así). Las zonas quedan
   como estaban. Si se deja la IP vacía, sigue con los clips.
5. **Si empieza a mandar.** Con «s», lo que cuenta aparece en el tablero del
   dueño.

Se puede correr de nuevo para cambiar una sola cosa: Enter deja lo que
estaba. Lo deja guardado en el `.env` del equipo, que sólo puede leer su
usuario.

En el local alcanza con enchufar el equipo a la corriente y al router: al
prender arranca solo, sin monitor. Para corregir zonas más adelante hay que
entrar a la pantalla de Frigate desde una computadora de esa misma red.

## Una cámara sola por su dirección (una Tapo, etc.)

Si en vez de un grabador tenés una cámara con RTSP conectada a la misma red
que la Pi (una TP-Link Tapo, una cámara IP suelta):

```
./instalar.sh --camara
```

Pregunta la IP de la cámara, el puerto del video (554), el usuario y la clave
(en una Tapo, los de la «Cuenta de cámara», no los de la nube) y la ruta del
stream (en una Tapo, `/stream1` es la imagen en alta y `/stream2` la liviana).
Deja Frigate leyendo esa cámara, con cuatro zonas de prueba que se corrigen en
su pantalla.

Antes conviene confirmar la cámara en VLC:
`rtsp://usuario:clave@IP:554/stream1`

Si Frigate ya leía esa cámara, volver a correrlo sólo cambia la dirección en el
`.env`: las zonas dibujadas quedan como están. También anota la placa (MAC) de
la cámara: `buscar_camara.py` la busca cada cinco minutos y, si el router le
dio otra dirección (pasa después de un corte de luz), corrige el `.env` y
vuelve a levantar el equipo solo. El instalador lo deja en el crontab del
usuario; lo que cambia queda anotado en `datos/buscar_camara.log`.

### Más cámaras (de la 2 a la 6)

```
./instalar.sh --camara=2
```

Con la cámara 1 ya andando, suma otra: su IP, puerto, ruta y, si no usa el
mismo usuario y clave que la primera, los suyos (lo más simple es crear la
misma «Cuenta de cámara» en todas). La agrega a Frigate sin zonas (se dibujan
en su pantalla) y sin tocar las de las otras. OJO con la cuenta de gente: si
una cámara ya tiene `puerta` y `salon`, a las demás no les pongas esas zonas,
o la misma persona se cuenta dos veces.

Después pregunta si **también escucha**. Si escucha, su audio va en su propio
canal, con un nombre («Caja», «Caja 2», «Salón»), en `OIDO_CAMARAS=1:Caja,2:Salón`.
Los canales no se mezclan: el servidor arma el audio de cada uno aparte y
Gemini los oye juntos en el mismo pedido, avisado de que una misma charla
puede llegar por dos micrófonos, para contarla una sola vez. Cada cámara que
escucha suma su costo de Gemini; conviene que escuchen sólo las que están
donde se cobra. Una Tapo acepta dos conexiones: una para Frigate y otra para el
oído, así que alcanza.

## Entrar al equipo sin ir al local

```
./instalar.sh --remoto
```

Instala Tailscale, una red privada entre los equipos de una misma cuenta
(gratis, tailscale.com), y pide entrar con esa cuenta. Con eso, desde otra
computadora de la misma cuenta se abre la pantalla de Frigate del equipo y,
si se habilitó, su terminal. No hay que abrir nada en el router del local.

También sirve para probar con las cámaras de un local sin llevar el equipo:
si en el local hay una computadora con Tailscale que comparte su red
(«subnet router»), el equipo ve el grabador con su IP de siempre, y se carga
con `./instalar.sh --configurar`. El lugar donde está el equipo y el local
no pueden tener la misma numeración de red.

## La Pi como oído

La Pi escucha el mostrador con un **micrófono USB** y manda el audio al
**mismo oído del servidor** que usa la tablet: el servidor lo transcribe y
arma el resumen de cada ticket. No hace falta el AI HAT+ ni las cámaras.

Escucha igual que la tablet con la cadena natural, que es la que mejor anduvo
en el local: **de corrido**, en tramos de 45 segundos, sin filtros de ruido
(se probaron y le sacaban a Whisper lo poco que oía), amplificado según la
sensibilidad que el dueño elige en su panel (×24 en Máxima, ×12 en Alta, ×6
en Normal). Si el micrófono ya viene fuerte, amplifica menos, para no
aplastar todo contra el tope.

**El audio no se guarda en la Pi.** Vive en la memoria lo que tarda en
subir. Si se corta internet, espera unos 3 minutos de audio y, pasado eso,
tira lo más viejo.

### Instalarlo

Con la Pi conectada a un monitor y un teclado, y el micrófono enchufado:

```
git clone https://github.com/tinchohan/autcala-equipo.git
cd autcala-equipo
./instalar.sh --oido
```

Pregunta el link de la caja del local y su PIN (como `--configurar`), busca
el micrófono USB y pregunta si empieza a mandar. Con «n», la Pi escucha y
sólo escribe en su registro cuánto oyó y a qué volumen, sin mandar nada:
sirve para probar en la oficina. Después arma el oído y lo deja andando. La
primera vez tarda unos minutos.

Lo que va oyendo, cada 45 segundos:

```
docker compose logs -f oido
```

Ahí tiene que aparecer, con «n», algo como «oí un tramo de 45.0 s, a −38 dB».
Si el número queda cerca de −120, el micrófono no está mandando sonido. Para
pasar a mandar, correr de nuevo `./instalar.sh --oido` y contestar «s».

En el local va sin monitor: corriente, cable de red y el micrófono. Al
prender arranca sola. Si se desenchufa el micrófono, lo vuelve a buscar cada
30 segundos; si en un minuto entero no llega audio, el servidor le avisa al
dueño que el micrófono no tiene señal, igual que con la tablet.

### Cosas del oído

- **Una sola cosa escuchando.** Si la tablet del mostrador sigue escuchando,
  los tramos de las dos se mezclan en el mismo día. Mientras se prueba la Pi,
  la tablet va apagada. (Para que escuchen varias a la vez está el puesto,
  `OIDO_PUESTO`, que todavía no se usa.)
- **El micrófono.** Lo que más pesa es la distancia a la boca del que atiende:
  cuanto más cerca de la caja, mejor. Uno omnidireccional de mesa (los de
  conferencia) toma a los dos lados del mostrador.
- **Varios micrófonos USB.** Toma el primero. Para elegir otro, en el `.env`:
  `OIDO_MIC=plughw:CARD=<nombre>,DEV=0` (la lista: `arecord -l`).
- **El volumen.** La amplificación sigue a la sensibilidad del panel, y la Pi
  la vuelve a preguntar cada 5 minutos. Para fijarla a mano: `OIDO_GANANCIA=`
  con un número en el `.env`, y `docker compose up -d oido`.
- **Desde afuera** se ve cómo anda, sin entrar a la Pi: cada latido le cuenta
  al servidor, en números, cuánto audio mandó, a qué nivel entra el
  micrófono y cuánto amplificó.

### En una PC, en vez de la Raspberry

El mismo instalador corre en una PC chica con procesador Intel y Ubuntu o
Debian de 64 bits. No hace falta el AI HAT+: Frigate mira con OpenVINO, en la
gráfica integrada (`/dev/dri/renderD128`) o, si no hay, en el procesador. El
instalador se da cuenta solo, cambia el detector de la plantilla y pone
`FRIGATE_DISPOSITIVO` en el `.env`. `./instalar.sh --controlador` no aplica.

### Con la cámara, en vez de un micrófono

El oído también puede sacar el audio de una cámara con RTSP (`OIDO_FUENTE=rtsp`,
el canal `OIDO_RUTA`, la cámara de `./instalar.sh --camara`). Ahí, de fábrica,
manda sólo lo que suena a voz (`OIDO_MODO=voz`; con `OIDO_SILENCIO_MS=2000` y
`OIDO_PREROLL_MS=500` una pausa entre dos frases no corta la charla). Una cámara en el techo, lejos
del mostrador, difícilmente capte la voz lo bastante bien. Hay un filtro de
ruido de ffmpeg (`OIDO_DENOISE=si`), apagado: en el local, limpiar el audio
antes de Whisper empeoró todo.

## Qué manda

Una vez por minuto, al servidor de Autcala y con el PIN de la caja:

- **Tramos de 15 minutos**: cuántas personas entraron, cuántas pasaron por el
  salón (la circulación, que puede incluir la vereda que se ve por el vidrio),
  cuántas hubo a la vez en el salón y en la fila, cuántas llegaron a la caja
  (las que estuvieron ahí `CAJA_MIN_S` segundos o más) y cuánto tardaron desde
  que empezaron a pedir, y cuántas cámaras está viendo.
- **Eventos con su hora**: alguien parado en la caja, y alguien en el local
  cuando está cerrado.

```json
{
  "tramos": [
    {"desde": "2026-11-13T16:00:00+00:00", "entraron": 7, "en_salon": 5, "en_fila": 3,
     "esperas": 4, "espera_s": 520, "espera_max_s": 310, "esperas_largas": 1, "a_caja": 6,
     "pasaron": 140, "camaras": 4}
  ],
  "eventos": [
    {"clave": "caja-1731514320.52-ab12cd", "tipo": "en_caja", "camara": 1,
     "desde": "2026-11-13T16:02:10+00:00", "segundos": 48}
  ]
}
```

Cómo se cuenta cada cosa está explicado al principio de `puente/puente.py`.

## Cosas a saber

- **Las cámaras que se mueven.** Las zonas y las máscaras son dibujos fijos
  sobre la imagen: valen para una posición de la cámara. Se puede acomodar
  la cámara para que coincida con el dibujo en vez de corregir el dibujo,
  pero una vez que coincide no hay que moverla. Si la cámara 1 se mueve,
  cuenta mal sin avisar; si se mueve una que tiene la calle tapada, la calle
  queda a la vista y de noche aparecen avisos falsos. Conviene guardar esa
  posición como punto fijo en la app de la cámara y volver siempre a él.
  Una cámara sin zonas ni máscaras (la cocina) se puede mover sin problema.
- **El PIN.** Si el servidor lo rechaza, el puente espera 15 minutos antes
  de probar de nuevo, para no trabarle la caja al local. Si se cambia el PIN
  en el panel, hay que cambiarlo acá: `./instalar.sh --configurar`.
- **El reloj.** La hora de cada cosa es la de la Pi, no la que la cámara
  escribe sobre la imagen. La Pi toma la hora de internet.
- **Sin internet.** Sigue contando, guarda en el disco y manda todo cuando
  vuelve (hasta 7 días de atraso).
- **Un corte de luz.** Al volver arranca solo y sigue.
- **Actualizar.** `git pull && ./instalar.sh`.
- **El audio** pasa por acá sólo con `OIDO=si` (ver «La Pi como oído»), y
  no se guarda: va al servidor y se borra.

Todos los derechos reservados.
