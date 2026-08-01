#!/usr/bin/env python3
"""Servidor MCP para controlar ampolletas Tuya / SmartLife desde Claude.

Controla las ampolletas a través de la **nube de Tuya** (tinytuya.Cloud), usando
las credenciales generadas por `tinytuya wizard` (tinytuya.json) y la lista de
dispositivos (devices.json). Se usa la nube en vez del control local porque los
veladores no son alcanzables en la LAN del PC (otro SSID / aislamiento de
clientes), pero sí están online contra la nube.
"""

import colorsys
import json
from pathlib import Path

import tinytuya
from mcp.server.fastmcp import FastMCP

import ble

PROJECT_DIR = Path(__file__).resolve().parent
DEVICES_FILE = PROJECT_DIR / "devices.json"
CONFIG_FILE = PROJECT_DIR / "tinytuya.json"

mcp = FastMCP("tuya-luces")

# Nombres de color comunes (ES/EN) -> RGB
COLORES = {
    "rojo": (255, 0, 0), "red": (255, 0, 0),
    "verde": (0, 255, 0), "green": (0, 255, 0),
    "azul": (0, 0, 255), "blue": (0, 0, 255),
    "amarillo": (255, 255, 0), "yellow": (255, 255, 0),
    "naranjo": (255, 120, 0), "naranja": (255, 120, 0), "orange": (255, 120, 0),
    "morado": (140, 0, 255), "violeta": (140, 0, 255), "purple": (140, 0, 255),
    "rosado": (255, 60, 160), "rosa": (255, 60, 160), "pink": (255, 60, 160),
    "celeste": (0, 180, 255), "cyan": (0, 255, 255), "cian": (0, 255, 255),
    "blanco": (255, 255, 255), "white": (255, 255, 255),
    "calido": (255, 180, 100), "cálido": (255, 180, 100), "warm": (255, 180, 100),
    "frio": (200, 220, 255), "frío": (200, 220, 255), "cool": (200, 220, 255),
}

_cloud = None
_home_id = None


def _get_cloud():
    """Devuelve un cliente tinytuya.Cloud (cacheado) con las credenciales del wizard."""
    global _cloud
    if _cloud is None:
        with open(CONFIG_FILE) as f:
            c = json.load(f)
        _cloud = tinytuya.Cloud(c["apiRegion"], c["apiKey"], c["apiSecret"])
    return _cloud


def _get_home_id():
    """Devuelve el home_id (cacheado) consultando el owner_id del primer dispositivo.

    Las escenas viven a nivel de "home" en la nube de Tuya, no del dispositivo, así
    que necesitamos este id para los endpoints de Scene Linkage.
    """
    global _home_id
    if _home_id is None:
        devices = _load_devices()
        if not devices:
            raise RuntimeError("No hay dispositivos configurados para derivar el home_id.")
        info = _get_cloud().cloudrequest(f"/v1.0/devices/{devices[0]['id']}")
        _home_id = (info.get("result") or {}).get("owner_id")
        if not _home_id:
            raise RuntimeError(f"No pude obtener el home_id desde la nube: {info}")
    return _home_id


def _load_devices():
    """Carga devices.json -> lista de dicts con id, key, name."""
    if not DEVICES_FILE.exists():
        return []
    with open(DEVICES_FILE) as f:
        return json.load(f)


def _find_device(nombre):
    """Busca un dispositivo por nombre (parcial, sin distinguir mayúsculas)."""
    nombre = nombre.strip().lower()
    devices = _load_devices()
    for d in devices:  # match exacto primero
        if d.get("name", "").lower() == nombre:
            return d
    for d in devices:  # luego parcial
        if nombre in d.get("name", "").lower():
            return d
    return None


def _status_dict(dev):
    """Devuelve {code: value} con el estado actual del dispositivo desde la nube."""
    st = _get_cloud().getstatus(dev["id"])
    result = st.get("result", []) if isinstance(st, dict) else []
    return {item["code"]: item["value"] for item in result}


def _send(dev, commands):
    """Envía una lista de comandos [{'code':..,'value':..}] al dispositivo."""
    return _get_cloud().sendcommand(dev["id"], {"commands": commands})


def _color_a_hsv(color):
    """Convierte un nombre/hex de color a HSV de Tuya (h:0-360, s:0-1000, v:0-1000).

    Devuelve (h, s, v, r, g, b) o None si el color no se reconoce.
    """
    c = color.strip().lower()
    if c in COLORES:
        r, g, b = COLORES[c]
    elif c.startswith("#") and len(c) == 7:
        try:
            r, g, b = int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
        except ValueError:
            return None
    else:
        return None
    hh, ss, vv = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    return round(hh * 360), round(ss * 1000), round(vv * 1000), r, g, b


@mcp.tool()
def listar_luces() -> str:
    """Lista todas las ampolletas configuradas con su estado (on/off) actual."""
    devices = _load_devices()
    if not devices:
        return (
            "No hay dispositivos configurados todavía. Falta correr "
            "`tinytuya wizard` para generar devices.json."
        )
    lineas = []
    for d in devices:
        nombre = d.get("name", "(sin nombre)")
        try:
            estado = "encendida" if _status_dict(d).get("switch_led") else "apagada"
        except Exception as e:
            estado = f"sin respuesta ({e})"
        lineas.append(f"• {nombre}: {estado}")
    return "\n".join(lineas)


@mcp.tool()
def estado(nombre: str) -> str:
    """Muestra el estado detallado de una ampolleta por su nombre."""
    dev = _find_device(nombre)
    if not dev:
        return f"No encontré ninguna luz que coincida con '{nombre}'."
    try:
        return json.dumps(_status_dict(dev), ensure_ascii=False)
    except Exception as e:
        return f"Error consultando '{dev['name']}': {e}"


@mcp.tool()
def encender(nombre: str) -> str:
    """Enciende una ampolleta por su nombre."""
    dev = _find_device(nombre)
    if not dev:
        return f"No encontré ninguna luz que coincida con '{nombre}'."
    try:
        _send(dev, [{"code": "switch_led", "value": True}])
        return f"Encendí '{dev['name']}'."
    except Exception as e:
        return f"Error encendiendo '{dev['name']}': {e}"


@mcp.tool()
def apagar(nombre: str) -> str:
    """Apaga una ampolleta por su nombre."""
    dev = _find_device(nombre)
    if not dev:
        return f"No encontré ninguna luz que coincida con '{nombre}'."
    try:
        _send(dev, [{"code": "switch_led", "value": False}])
        return f"Apagué '{dev['name']}'."
    except Exception as e:
        return f"Error apagando '{dev['name']}': {e}"


@mcp.tool()
def brillo(nombre: str, nivel: int) -> str:
    """Ajusta el brillo de una ampolleta (nivel 0-100)."""
    dev = _find_device(nombre)
    if not dev:
        return f"No encontré ninguna luz que coincida con '{nombre}'."
    nivel = max(0, min(100, int(nivel)))
    # bright_value_v2 va de 10 a 1000; mapeamos el porcentaje a ese rango.
    valor = max(10, round(nivel / 100 * 1000))
    try:
        actual = _status_dict(dev)
        cmds = [{"code": "switch_led", "value": True}]
        if actual.get("work_mode") == "colour":
            # En modo color el brillo vive en el campo "v" del colour_data.
            cd = json.loads(actual.get("colour_data_v2") or '{"h":0,"s":1000,"v":1000}')
            cd["v"] = valor
            cmds.append({"code": "colour_data_v2", "value": json.dumps(cd)})
        else:
            cmds.append({"code": "bright_value_v2", "value": valor})
        _send(dev, cmds)
        return f"Brillo de '{dev['name']}' al {nivel}%."
    except Exception as e:
        return f"Error ajustando brillo de '{dev['name']}': {e}"


@mcp.tool()
def color(nombre: str, color: str) -> str:
    """Cambia el color de una ampolleta. Acepta nombres (rojo, azul, cálido...) o hex #RRGGBB."""
    dev = _find_device(nombre)
    if not dev:
        return f"No encontré ninguna luz que coincida con '{nombre}'."
    parsed = _color_a_hsv(color)
    if parsed is None:
        disponibles = ", ".join(sorted(set(COLORES)))
        return f"No reconozco el color '{color}'. Usa hex (#RRGGBB) o uno de: {disponibles}."
    h, s, v, r, g, b = parsed
    hsv = {"h": h, "s": s, "v": v}
    try:
        _send(dev, [
            {"code": "switch_led", "value": True},
            {"code": "work_mode", "value": "colour"},
            {"code": "colour_data_v2", "value": json.dumps(hsv)},
        ])
        return f"Color de '{dev['name']}' cambiado a {color} (RGB {r},{g},{b})."
    except Exception as e:
        return f"Error cambiando color de '{dev['name']}': {e}"


@mcp.tool()
def listar_escenas() -> str:
    """Lista las escenas (tap-to-run) que programaste en la app SmartLife/Tuya."""
    try:
        home = _get_home_id()
        r = _get_cloud().cloudrequest(f"/v1.1/homes/{home}/scenes")
    except Exception as e:
        return f"Error consultando escenas: {e}"
    escenas = r.get("result") if isinstance(r, dict) else None
    if not escenas:
        return f"No encontré escenas en la nube. Respuesta: {json.dumps(r, ensure_ascii=False)}"
    lineas = []
    for s in escenas:
        estado = "activa" if s.get("enabled", True) else "deshabilitada"
        lineas.append(f"• {s.get('name', '(sin nombre)')} ({estado})")
    return "\n".join(lineas)


@mcp.tool()
def activar_escena(nombre: str) -> str:
    """Ejecuta una escena por su nombre (las que programaste en la app)."""
    try:
        home = _get_home_id()
        r = _get_cloud().cloudrequest(f"/v1.1/homes/{home}/scenes")
    except Exception as e:
        return f"Error consultando escenas: {e}"
    escenas = r.get("result") if isinstance(r, dict) else []
    nombre_l = nombre.strip().lower()
    match = next((s for s in escenas if s.get("name", "").lower() == nombre_l), None)
    if not match:
        match = next((s for s in escenas if nombre_l in s.get("name", "").lower()), None)
    if not match:
        disponibles = ", ".join(s.get("name", "?") for s in escenas)
        return f"No encontré una escena que coincida con '{nombre}'. Disponibles: {disponibles}."
    try:
        # Disparar requiere /v1.0 (la /v1.1 sólo sirve para *listar*) y método POST
        # explícito: cloudrequest manda GET si el body es falsy, y {} lo es.
        resp = _get_cloud().cloudrequest(
            f"/v1.0/homes/{home}/scenes/{match['scene_id']}/trigger",
            action="POST",
            post={},
        )
    except Exception as e:
        return f"Error activando '{match['name']}': {e}"
    if not (isinstance(resp, dict) and resp.get("success")):
        return f"La nube rechazó la escena '{match['name']}': {json.dumps(resp, ensure_ascii=False)}"
    return f"Activé la escena '{match['name']}'."


# --------------------------------------------------------------------------- #
# Control local por Bluetooth (BLE)
#
# Alternativa al control por nube: habla directo con las ampolletas por Bluetooth
# usando las mismas credenciales de devices.json. Útil sin internet / cuando la
# nube falla. La primera vez que se usa una ampolleta se identifica su dirección
# BLE (puede tardar unos segundos) y se cachea en ble_addr.json.
# --------------------------------------------------------------------------- #
@mcp.tool()
def escanear_ble() -> str:
    """Escanea por Bluetooth e identifica qué ampolletas están al alcance (BLE)."""
    devices = _load_devices()
    if not devices:
        return "No hay dispositivos configurados."
    try:
        cache = ble.escanear(devices)
    except Exception as e:
        return f"Error escaneando por Bluetooth: {e}"
    lineas = []
    for d in devices:
        addr = cache.get(d["id"])
        nombre = d.get("name", "(sin nombre)")
        lineas.append(f"• {nombre}: {addr}" if addr else f"• {nombre}: no encontrada por BLE")
    return "\n".join(lineas)


@mcp.tool()
def encender_ble(nombre: str) -> str:
    """Enciende una ampolleta por Bluetooth (control local, sin nube)."""
    dev = _find_device(nombre)
    if not dev:
        return f"No encontré ninguna luz que coincida con '{nombre}'."
    try:
        ble.encender(dev)
        return f"Encendí '{dev['name']}' por Bluetooth."
    except Exception as e:
        return f"Error encendiendo '{dev['name']}' por BLE: {e}"


@mcp.tool()
def apagar_ble(nombre: str) -> str:
    """Apaga una ampolleta por Bluetooth (control local, sin nube)."""
    dev = _find_device(nombre)
    if not dev:
        return f"No encontré ninguna luz que coincida con '{nombre}'."
    try:
        ble.apagar(dev)
        return f"Apagué '{dev['name']}' por Bluetooth."
    except Exception as e:
        return f"Error apagando '{dev['name']}' por BLE: {e}"


@mcp.tool()
def brillo_ble(nombre: str, nivel: int) -> str:
    """Ajusta el brillo (0-100) de una ampolleta por Bluetooth (control local)."""
    dev = _find_device(nombre)
    if not dev:
        return f"No encontré ninguna luz que coincida con '{nombre}'."
    nivel = max(0, min(100, int(nivel)))
    valor = max(10, round(nivel / 100 * 1000))  # bright_value_v2 va de 10 a 1000
    try:
        ble.brillo(dev, valor)
        return f"Brillo de '{dev['name']}' al {nivel}% por Bluetooth."
    except Exception as e:
        return f"Error ajustando brillo de '{dev['name']}' por BLE: {e}"


@mcp.tool()
def color_ble(nombre: str, color: str) -> str:
    """Cambia el color de una ampolleta por Bluetooth. Nombres (rojo, azul...) o hex #RRGGBB."""
    dev = _find_device(nombre)
    if not dev:
        return f"No encontré ninguna luz que coincida con '{nombre}'."
    parsed = _color_a_hsv(color)
    if parsed is None:
        disponibles = ", ".join(sorted(set(COLORES)))
        return f"No reconozco el color '{color}'. Usa hex (#RRGGBB) o uno de: {disponibles}."
    h, s, v, r, g, b = parsed
    try:
        ble.color(dev, h, s, v)
        return f"Color de '{dev['name']}' cambiado a {color} (RGB {r},{g},{b}) por Bluetooth."
    except Exception as e:
        return f"Error cambiando color de '{dev['name']}' por BLE: {e}"


if __name__ == "__main__":
    mcp.run()
