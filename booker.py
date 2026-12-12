"""
Reserva automática de clases en AimHarder.

Cada ejecución:
  1. Inicia sesión.
  2. Mira las clases de hoy a hoy + N días que encajan con las reglas de config.json.
  3. Si alguna ya tiene la reserva abierta y no estás apuntado, la reserva al momento.
  4. Si a alguna se le abre la reserva en los próximos minutos (VENTANA_ESPERA_MIN),
     espera hasta ese segundo exacto y la reserva insistiendo durante un rato.

Variables de entorno:
  AIMHARDER_EMAIL, AIMHARDER_PASSWORD  (obligatorias)
  DRY_RUN=1   -> solo muestra lo que haría, sin reservar
  VENTANA_ESPERA_MIN  -> minutos hacia delante en los que espera aperturas (por defecto 15).
                         Con ejecuciones cada 15 min, así solo UNA ejecución espera cada apertura
                         (si esperan dos a la vez, AimHarder las frena con "Espera unos segundos" y HTTP 429).
"""

import json
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

LOGIN_URL = "https://aimharder.com/login"
LOGIN_API_URL = "https://aimharder.com/api/login"
SETREFRESH_URL = "https://aimharder.com/setrefresh"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

# Cuánto rato insiste tras la apertura y cada cuánto lo intenta
INSISTIR_SEGUNDOS = 120
PAUSA_REINTENTO = 0.7
# Pausas cuando AimHarder pide calma: "Espera unos segundos…" y HTTP 429 (demasiadas peticiones)
# Las pausas por "Espera unos segundos" crecen (3, 5, 8, 8… s): si se insiste antes,
# AimHarder vuelve a poner la cuenta a cero y no deja reservar nunca.
PAUSAS_ESPERA = [3, 5, 8]
PAUSA_429 = 10
# Primer intento un poco después de la apertura: un intento adelantado ("más de 5 días")
# también cuenta para el freno de AimHarder.
MARGEN_APERTURA = 0.5
# Si una ejecución llega tarde, aún intenta reservar clases que abrieron hace menos de esto.
# Pasado este margen no toca la clase, para no volver a reservar algo que hayas cancelado.
RECUPERAR_HASTA = timedelta(hours=2)


def log(msg: str) -> None:
    print(f"[{datetime.now(ZoneInfo('Europe/Madrid')):%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


# --------------------------------------------------------------------------- config


@dataclass
class Regla:
    nombre: str
    dias: list[int]  # 0 = lunes ... 6 = domingo
    desde: dtime
    hasta: dtime

    def encaja(self, nombre_clase: str, inicio: datetime) -> bool:
        return (
            nombre_clase.strip().upper() == self.nombre.strip().upper()
            and inicio.weekday() in self.dias
            and self.desde <= inicio.time() <= self.hasta
        )


def _hora(txt: str) -> dtime:
    h, m = txt.split(":")
    return dtime(int(h), int(m))


def cargar_config(ruta: Path) -> dict:
    cfg = json.loads(ruta.read_text(encoding="utf-8"))
    cfg["reglas"] = [
        Regla(r["nombre"], list(r["dias"]), _hora(r["desde"]), _hora(r["hasta"]))
        for r in cfg["reglas"]
    ]
    return cfg


# --------------------------------------------------------------------------- cliente


class ErrorLogin(Exception):
    pass


class AimHarder:
    def __init__(self, email: str, password: str, box_name: str, box_id: int):
        self.email = email
        self.password = password
        self.box_name = box_name
        self.box_id = box_id
        self.s = requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT

    def login(self) -> None:
        """Login con la web nueva de AimHarder (dic 2026).

        1. POST JSON a /api/login -> devuelve data.auth.refreshToken
        2. GET /setrefresh?token=... -> pone la cookie de sesión 'amhrdrauth' (válida en *.aimharder.com)
        """
        self.s.cookies.clear()
        self.s.get(LOGIN_URL, timeout=20)  # cookies iniciales (PHPSESSID, balanceador)
        huella = secrets.token_hex(25)
        r = self.s.post(
            LOGIN_API_URL,
            json={"username": self.email, "password": self.password, "fingerprint": huella, "iniframe": 0},
            headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest", "Referer": LOGIN_URL},
            timeout=20,
        )
        try:
            resp = r.json()
        except ValueError:
            raise ErrorLogin(f"Respuesta inesperada del login (HTTP {r.status_code}).")
        if os.getenv("DEBUG_CLASES") == "1":
            datos = resp.get("data") if isinstance(resp, dict) else None
            log(f"  DEBUG login: HTTP {r.status_code} claves={sorted(resp) if isinstance(resp, dict) else type(resp)} "
                f"data={sorted(datos) if isinstance(datos, dict) else type(datos)}")
        token = ((resp.get("data") or {}).get("auth") or {}).get("refreshToken") if isinstance(resp, dict) else None
        if not token:
            err = None
            if isinstance(resp, dict):
                datos = resp.get("data") if isinstance(resp.get("data"), dict) else {}
                err = resp.get("error") or resp.get("errorMssg") or resp.get("message") or datos.get("error")
            raise ErrorLogin(f"Login rechazado (HTTP {r.status_code}): {err or 'sin token; revisa email y contraseña'}")
        self.s.get(
            SETREFRESH_URL,
            params={"redirect": f"https://{self.box_name}.aimharder.com/schedule", "token": token, "fingerprint": huella},
            timeout=20,
        )
        if not any(ck.name == "amhrdrauth" for ck in self.s.cookies):
            raise ErrorLogin("El login no dejó la cookie de sesión (amhrdrauth).")
        log("Sesión iniciada")

    def clases(self, dia: datetime) -> list[dict]:
        r = self.s.get(
            f"https://{self.box_name}.aimharder.com/api/bookings",
            params={"day": dia.strftime("%Y%m%d"), "familyId": "", "box": self.box_id},
            timeout=20,
        )
        r.raise_for_status()
        if os.getenv("DEBUG_CLASES") == "1":
            j = r.json()
            log(f"  DEBUG {dia:%d/%m} claves={sorted(j.keys())} n={len(j.get('bookings') or [])} "
                f"cookies={sorted({(ck.name, ck.domain) for ck in self.s.cookies})}")
        return r.json().get("bookings") or []

    def reservar(self, dia: datetime, clase_id: int) -> tuple[bool, str, bool]:
        """Devuelve (ok, mensaje, definitivo). definitivo=True -> no tiene sentido reintentar."""
        r = self.s.post(
            f"https://{self.box_name}.aimharder.com/api/book",
            data={"id": clase_id, "day": dia.strftime("%Y%m%d"), "insist": 0, "familyId": ""},
            timeout=20,
        )
        if r.status_code != 200:
            return False, f"HTTP {r.status_code}", False
        try:
            resp = r.json()
        except ValueError:
            return False, "Respuesta no JSON (¿sesión caducada?)", False
        if os.getenv("DEBUG_CLASES") == "1":
            log("  DEBUG respuesta book: " + json.dumps(
                {k: v for k, v in resp.items() if k in ("bookState", "errorMssg", "errorMssgLang", "id")}
                if isinstance(resp, dict) else str(type(resp)), ensure_ascii=False))
        if resp.get("bookState") == -2:
            return False, "Sin créditos/bonos disponibles", True
        msg = resp.get("errorMssg") or resp.get("errorMssgLang")
        if msg:
            return False, str(msg), False
        if str(resp.get("bookState")) not in ("0", "1"):
            return False, f"Respuesta sin reserva (bookState={resp.get('bookState')})", False
        return True, f"OK (bookState={resp.get('bookState')})", True


# --------------------------------------------------------------------------- lógica


@dataclass
class Objetivo:
    id: int
    nombre: str
    inicio: datetime
    apertura: datetime
    dia: datetime
    fin: datetime | None = None
    sala: str = ""

    def __str__(self) -> str:
        return f"{self.nombre} {self.inicio:%a %d/%m %H:%M}"


def _inicio_clase(dia: datetime, clase: dict) -> datetime | None:
    m = re.match(r"\s*(\d{1,2}):(\d{2})", clase.get("time") or "")
    if not m and clase.get("timeid"):
        m = re.match(r"(\d{2})(\d{2})", clase["timeid"])
    if not m:
        return None
    return dia.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)


def _fin_clase(dia: datetime, clase: dict, inicio: datetime) -> datetime:
    m = re.search(r"-\s*(\d{1,2}):(\d{2})", clase.get("time") or "")
    if m:
        fin = dia.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        if fin > inicio:
            return fin
    return inicio + timedelta(minutes=int(clase.get("classLength") or 60))


# --------------------------------------------------------------------------- avisos


DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _cuando(obj: "Objetivo") -> str:
    return f"{DIAS[obj.inicio.weekday()]} {obj.inicio:%d/%m} a las {obj.inicio:%H:%M}"


def notificar(titulo: str, mensaje: str, tags: list[str]) -> None:
    """Notificación push al móvil vía ntfy.sh (si NTFY_TOPIC está configurado)."""
    topic = os.getenv("NTFY_TOPIC")
    if not topic:
        return
    try:
        requests.post(
            "https://ntfy.sh/",
            json={"topic": topic, "title": titulo, "message": mensaje, "tags": tags, "priority": 4},
            timeout=15,
        ).raise_for_status()
    except requests.RequestException as e:
        log(f"  (no se pudo enviar la notificación: {e})")


def anadir_calendario(obj: "Objetivo") -> bool:
    """Crea el evento en Google Calendar mediante el Apps Script (si CALENDAR_WEBHOOK_URL está configurado)."""
    url, token = os.getenv("CALENDAR_WEBHOOK_URL"), os.getenv("CALENDAR_WEBHOOK_TOKEN")
    if not url or not token:
        return False
    datos = {
        "token": token,
        "id": obj.id,
        "titulo": f"{obj.nombre.title()} · Thunderbox",
        "inicio": obj.inicio.isoformat(),
        "fin": (obj.fin or obj.inicio + timedelta(hours=1)).isoformat(),
        "lugar": "Thunderbox, C. Luis Braille 9, 45600 Talavera de la Reina",
        "descripcion": f"Reservado automáticamente en AimHarder.\n{obj.sala}",
    }
    try:
        r = requests.post(url, json=datos, timeout=30)
        r.raise_for_status()
        ok = "ok" in r.text.lower()
        log(f"  Calendario: {r.text.strip()[:80]}")
        return ok
    except requests.RequestException as e:
        log(f"  (no se pudo añadir al calendario: {e})")
        return False


def tras_reserva(obj: "Objetivo", ok: bool) -> None:
    if ok:
        log(f"✅ Reservada {obj}")
        en_cal = anadir_calendario(obj)
        notificar(
            f"Reservada: {obj.nombre.title()}",
            f"{_cuando(obj).capitalize()} en Thunderbox." + (" Añadida a tu calendario." if en_cal else ""),
            ["white_check_mark"],
        )
    else:
        log(f"❌ No se pudo reservar {obj}")
        notificar(
            f"No se pudo reservar {obj.nombre.title()}",
            f"{_cuando(obj).capitalize()}. Revisa la app de AimHarder.",
            ["x"],
        )


def buscar_objetivos(api: AimHarder, cfg: dict, ahora: datetime) -> tuple[list, list]:
    """Devuelve (abiertas_sin_reservar, que_abren_pronto)."""
    tz = ZoneInfo(cfg["timezone"])
    antelacion = timedelta(days=cfg["dias_antelacion"])
    ventana = timedelta(minutes=float(os.getenv("VENTANA_ESPERA_MIN", "15")))
    hoy = ahora.replace(hour=0, minute=0, second=0, microsecond=0)

    abiertas, pronto = [], []
    for d in range(cfg["dias_antelacion"] + 1):
        dia = hoy + timedelta(days=d)
        for c in api.clases(dia):
            if os.getenv("DEBUG_CLASES") == "1" and "HYBRID" in str(c.get("className", "")).upper():
                log(f"  DEBUG {dia:%a %d/%m} " + json.dumps({k: c.get(k) for k in (
                    "id", "time", "className", "boxName", "bookState", "ocupation",
                    "limit", "waitlist", "enabled", "cancelledId")}, ensure_ascii=False))
            inicio = _inicio_clase(dia, c)
            if inicio is None or inicio <= ahora:
                continue
            if not any(r.encaja(c.get("className", ""), inicio) for r in cfg["reglas"]):
                continue
            obj = Objetivo(
                int(c["id"]), c["className"], inicio, inicio - antelacion, dia,
                fin=_fin_clase(dia, c, inicio), sala=c.get("boxName") or "",
            )
            if c.get("cancelledId") is not None or str(c.get("enabled")) != "1":
                log(f"· {obj}: cancelada o deshabilitada, se omite")
                continue
            if c.get("bookState") in (0, 1, "0", "1"):
                estado = "ya reservada" if str(c["bookState"]) == "1" else "en lista de espera"
                log(f"· {obj}: {estado}")
                continue
            if obj.apertura <= ahora:
                if ahora - obj.apertura > RECUPERAR_HASTA:
                    # Abrió hace tiempo: si no estás apuntado, seguramente la cancelaste tú
                    continue
                lleno = int(c.get("ocupation", 0)) >= int(c.get("limit", 0)) and int(c.get("waitlist", -1)) == -1
                if lleno:
                    log(f"· {obj}: abierta pero completa, se omite")
                    continue
                abiertas.append(obj)
            elif obj.apertura - ahora <= ventana:
                pronto.append(obj)
    pronto.sort(key=lambda o: o.apertura)
    return abiertas, pronto


def reservar_con_insistencia(api: AimHarder, obj: Objetivo, tz: ZoneInfo, segundos: int = INSISTIR_SEGUNDOS) -> str:
    """Devuelve "ok" (reservada ahora), "ya" (ya estabas apuntado, p. ej. por otra ejecución) o "fallo"."""
    limite = max(datetime.now(tz), obj.apertura) + timedelta(seconds=segundos)
    intento = 0
    esperas = 0
    ultimo = ""
    while datetime.now(tz) <= limite:
        intento += 1
        try:
            ok, msg, definitivo = api.reservar(obj.dia, obj.id)
        except requests.RequestException as e:
            ok, msg, definitivo = False, f"error de red: {e}", False
        if msg != ultimo:
            log(f"  intento {intento}: {msg}")
            ultimo = msg
        if ok:
            return "ok"
        if definitivo:
            return "fallo"
        # Otra ejecución puede haberla reservado ya: AimHarder responde "misma hora" o
        # "espera unos segundos". Se comprueba antes de seguir insistiendo.
        if "misma hora" in msg.lower() or intento % 5 == 0:
            if _apuntado(api, obj):
                return "ya"
            if "misma hora" in msg.lower():
                log("  Tienes otra clase reservada a esa hora")
                return "fallo"
        if "JSON" in msg:  # probablemente sesión caducada
            try:
                api.login()
            except Exception as e:  # noqa: BLE001
                log(f"  no se pudo reconectar: {e}")
        if "429" in msg:
            time.sleep(PAUSA_429)
        elif "espera unos segundos" in msg.lower():
            # Freno de AimHarder entre intentos: se baja el ritmo y se comprueba por si entró
            time.sleep(PAUSAS_ESPERA[min(esperas, len(PAUSAS_ESPERA) - 1)])
            esperas += 1
            if _apuntado(api, obj):
                return "ya"
        else:
            time.sleep(PAUSA_REINTENTO)
    return "ya" if confirmar_con_reintentos(api, obj) else "fallo"


def _apuntado(api: AimHarder, obj: Objetivo) -> bool:
    try:
        return confirmar(api, obj)
    except requests.RequestException:
        return False


def confirmar_con_reintentos(api: AimHarder, obj: Objetivo, veces: int = 5) -> bool:
    """Comprueba la reserva aunque AimHarder esté respondiendo 429 un rato."""
    for i in range(veces):
        try:
            return confirmar(api, obj)
        except requests.RequestException as e:
            log(f"  no se pudo comprobar la reserva ({e}); reintento en {PAUSA_429} s")
            time.sleep(PAUSA_429)
    return False


def confirmar(api: AimHarder, obj: Objetivo) -> bool:
    for c in api.clases(obj.dia):
        if int(c["id"]) == obj.id:
            return str(c.get("bookState")) in ("0", "1")
    return False


def main() -> int:
    cfg = cargar_config(Path(__file__).with_name("config.json"))
    tz = ZoneInfo(cfg["timezone"])
    dry = os.getenv("DRY_RUN") == "1"

    email, pw = os.getenv("AIMHARDER_EMAIL"), os.getenv("AIMHARDER_PASSWORD")
    if not email or not pw:
        log("Faltan AIMHARDER_EMAIL / AIMHARDER_PASSWORD")
        return 2

    api = AimHarder(email, pw, cfg["box_name"], cfg["box_id"])
    api.login()

    ahora = datetime.now(tz)
    abiertas, pronto = buscar_objetivos(api, cfg, ahora)
    log(f"Abiertas sin reservar: {[str(o) for o in abiertas] or 'ninguna'}")
    log(f"Abren en los próximos minutos: {[f'{o} (abre {o.apertura:%H:%M})' for o in pronto] or 'ninguna'}")

    if dry:
        log("DRY_RUN activo: no se reserva nada")
        if os.getenv("PROBAR_AVISOS") == "1":
            prueba = Objetivo(0, "PRUEBA", ahora + timedelta(hours=1), ahora, ahora, fin=ahora + timedelta(hours=2))
            log("Enviando notificación y evento de prueba…")
            anadir_calendario(prueba)
            notificar("Prueba de reservas AimHarder", "Si ves esto, las notificaciones funcionan.", ["tada"])
        return 0

    fallos = []
    for obj in abiertas:
        log(f"Reservando {obj} (ya estaba abierta)")
        res = reservar_con_insistencia(api, obj, tz, segundos=3)
        if res == "ya":
            log(f"· {obj}: ya la había reservado otra ejecución")
            continue
        tras_reserva(obj, res == "ok" or confirmar_con_reintentos(api, obj))

    for obj in pronto:
        espera = (obj.apertura - datetime.now(tz)).total_seconds()
        if espera > 60:
            log(f"Esperando {espera/60:.1f} min a la apertura de {obj}")
            time.sleep(espera - 45)
            api.login()  # sesión fresca justo antes de la apertura
        espera = (obj.apertura - datetime.now(tz)).total_seconds()
        if espera > -MARGEN_APERTURA:
            time.sleep(espera + MARGEN_APERTURA)
        if _apuntado(api, obj):
            log(f"· {obj}: ya la había reservado otra ejecución")
            continue
        log(f"¡Apertura! Reservando {obj}")
        res = reservar_con_insistencia(api, obj, tz)
        # "ya" aquí casi siempre es nuestra propia reserva, que AimHarder procesó mientras
        # respondía "Espera unos segundos": se avisa como reservada.
        ok = res in ("ok", "ya") or confirmar_con_reintentos(api, obj)
        tras_reserva(obj, ok)
        if not ok:
            fallos.append(str(obj))

    if fallos:
        log(f"Fallos en apertura: {fallos}")
        return 1  # el workflow falla -> GitHub te avisa por email
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ErrorLogin as e:
        log(f"❌ Error de login: {e}")
        sys.exit(1)
