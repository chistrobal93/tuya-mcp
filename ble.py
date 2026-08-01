#!/usr/bin/env python3
"""Control local de las ampolletas Tuya por **Bluetooth (BLE)**.

Complementa el control por nube de `server.py`. Las ampolletas son combo BLE+WiFi
(categoría `dj`), así que aceptan comandos por Bluetooth aunque no sean alcanzables
en la LAN. Se usa la librería `tuya_ble` (sobre `bleak`) con las mismas credenciales
del wizard que ya viven en `devices.json` (id, key/local_key, uuid, product_id).

Detalles que se confirmaron probando contra el hardware real:
- El emparejamiento/autenticación funciona con las credenciales de `devices.json`.
- Estas ampolletas hablan el protocolo BLE v3 y **no** publican sus datapoints solas,
  así que para escribir un DP lo inyectamos en la colección y lo enviamos.
- El anuncio BLE no expone el uuid de forma decodificable, por lo que el mapeo
  dirección-BLE → ampolleta se hace por "prueba de emparejamiento" (la credencial
  correcta autentica en ~2-3s; una incorrecta falla con timeout en ~10s) y se cachea
  en `ble_addr.json`.
- Datapoints (ids numéricos, no los "codes" de la nube):
  20 switch_led (bool), 21 work_mode (enum: white=0/colour=1/scene=2/music=3),
  22 bright_value_v2 (int 10-1000), 24 colour_data_v2 (string hex "hhhhssssvvvv").
"""

import asyncio
import json
import time
from pathlib import Path

from bleak import BleakScanner
from tuya_ble import AbstaractTuyaDeviceManager, TuyaBLE, TuyaDeviceInfo
from tuya_ble.const import MANUFACTURER_DATA_ID, SERVICE_UUID
from tuya_ble.const import TuyaBLEDataPointType as DT

PROJECT_DIR = Path(__file__).resolve().parent
BLE_CACHE = PROJECT_DIR / "ble_addr.json"  # {device_id: "AA:BB:CC:DD:EE:FF"}

# work_mode (DP 21) es un enum; sobre BLE se envía el índice dentro de este rango.
WORK_MODES = ["white", "colour", "scene", "music"]

_SCAN_TIMEOUT = 12.0      # segundos de escaneo BLE
_INIT_TIMEOUT = 15.0      # segundos para emparejar/inicializar
_SETTLE = 0.6             # espera tras enviar para que el comando llegue


# --------------------------------------------------------------------------- #
# Credenciales / device manager
# --------------------------------------------------------------------------- #
def _device_info(dev: dict) -> TuyaDeviceInfo:
    return TuyaDeviceInfo(
        uuid=dev["uuid"],
        local_key=dev["key"],
        device_id=dev["id"],
        device_name=dev.get("name", ""),
        product_id=dev.get("product_id", ""),
        product_name=dev.get("product_name") or None,
        category=dev.get("category"),
    )


def _manager(dev: dict) -> AbstaractTuyaDeviceManager:
    info = _device_info(dev)

    class _M(AbstaractTuyaDeviceManager):
        async def get_device_info(self, mac_address, force_update=False):
            return info

    return _M()


# --------------------------------------------------------------------------- #
# Cache de direcciones BLE
# --------------------------------------------------------------------------- #
def _load_cache() -> dict:
    if BLE_CACHE.exists():
        try:
            return json.load(open(BLE_CACHE))
        except (ValueError, OSError):
            return {}
    return {}


def _save_cache(cache: dict) -> None:
    BLE_CACHE.write_text(json.dumps(cache, indent=2))


# --------------------------------------------------------------------------- #
# Escaneo / identificación de dispositivos
# --------------------------------------------------------------------------- #
async def _scan_tuya(timeout=_SCAN_TIMEOUT):
    """Devuelve [(BLEDevice, AdvertisementData)] de dispositivos que parecen Tuya."""
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    out = []
    for _addr, (dev, adv) in found.items():
        sd = adv.service_data or {}
        md = adv.manufacturer_data or {}
        if SERVICE_UUID in sd or MANUFACTURER_DATA_ID in md:
            out.append((dev, adv))
    return out


def _cache_set(dev_id: str, addr: str) -> None:
    cache = _load_cache()
    if cache.get(dev_id) != addr:
        cache[dev_id] = addr
        _save_cache(cache)


def _cache_drop(dev_id: str) -> None:
    cache = _load_cache()
    if cache.pop(dev_id, None) is not None:
        _save_cache(cache)


async def _candidates(dev: dict):
    """BLEDevices candidatos a ser `dev`, en orden de preferencia: [(BLEDevice, adv)].

    Las ampolletas **rotan su dirección BLE**, así que la cache se invalida sola: si
    la dirección cacheada ya no aparece, se descarta y se reidentifica escaneando.
    Se excluyen dispositivos ya asignados (en cache) a OTRA ampolleta.
    """
    cache = _load_cache()
    addr = cache.get(dev["id"])
    if addr:
        b = await BleakScanner.find_device_by_address(addr, timeout=_SCAN_TIMEOUT)
        if b:
            return [(b, None)]
        _cache_drop(dev["id"])  # dirección obsoleta (rotó)
    cache = _load_cache()
    otras = {v for k, v in cache.items() if k != dev["id"]}
    return [(b, adv) for b, adv in await _scan_tuya() if b.address not in otras]


# --------------------------------------------------------------------------- #
# Envío de datapoints
# --------------------------------------------------------------------------- #
async def _connect_apply(dev: dict, ble_device, adv, updates: list[tuple]) -> None:
    """Conecta a un BLEDevice concreto y aplica updates. Lanza si no autentica.

    Inyecta cada datapoint en la colección (el dispositivo no los publica solo) y
    los envía en un único paquete FUN_SENDER_DPS. Si `initialize()` tiene éxito, las
    credenciales de `dev` corresponden a este dispositivo.
    """
    device = TuyaBLE(_manager(dev), ble_device, adv)
    await asyncio.wait_for(device.initialize(), timeout=_INIT_TIMEOUT)
    try:
        dps = device.datapoints
        ids = []
        for dp_id, dtype, value in updates:
            dps._update_from_device(dp_id, time.time(), 0, dtype, value)
            dps[dp_id]._value = value
            ids.append(dp_id)
        if ids:
            await device._send_datapoints(ids)
            await asyncio.sleep(_SETTLE)
    finally:
        try:
            await device.stop()
        except Exception:
            pass


async def _apply(dev: dict, updates: list[tuple]) -> None:
    """Resuelve la ampolleta por BLE (tolerando direcciones rotativas) y aplica updates.

    Prueba los candidatos hasta que uno autentique con las credenciales de `dev`; ese
    es el dispositivo correcto. Cachea su dirección actual al tener éxito.
    """
    candidates = await _candidates(dev)
    if not candidates:
        raise RuntimeError(
            f"No encontré '{dev.get('name')}' por Bluetooth "
            "(¿apagada del interruptor o fuera de alcance?)."
        )
    last_err = None
    for ble_device, adv in candidates:
        try:
            await _connect_apply(dev, ble_device, adv, updates)
            _cache_set(dev["id"], ble_device.address)
            return
        except Exception as e:
            last_err = e
    raise RuntimeError(
        f"No pude controlar '{dev.get('name')}' por BLE; "
        f"señal débil o fuera de alcance (último error: {last_err})."
    )


async def _identify(devices: list[dict]) -> dict:
    """Verifica en vivo qué ampolletas son alcanzables por BLE; refresca la cache.

    Devuelve {device_id: dirección o None}.
    """
    result = {}
    for dev in devices:
        try:
            await _apply(dev, [])  # conecta, identifica y cachea (sin cambios)
            result[dev["id"]] = _load_cache().get(dev["id"])
        except Exception:
            result[dev["id"]] = None
    return result


def _hsv_hex(h: int, s: int, v: int) -> str:
    """Codifica colour_data_v2 local: h(0-360), s(0-1000), v(0-1000) -> 'hhhhssssvvvv'."""
    return "%04x%04x%04x" % (h & 0xFFFF, s & 0xFFFF, v & 0xFFFF)


# --------------------------------------------------------------------------- #
# API síncrona usada por las tools del MCP
# --------------------------------------------------------------------------- #
def encender(dev: dict) -> None:
    asyncio.run(_apply(dev, [(20, DT.DT_BOOL, True)]))


def apagar(dev: dict) -> None:
    asyncio.run(_apply(dev, [(20, DT.DT_BOOL, False)]))


def brillo(dev: dict, valor: int) -> None:
    """valor en escala Tuya 10-1000 (modo blanco)."""
    asyncio.run(_apply(dev, [
        (20, DT.DT_BOOL, True),
        (21, DT.DT_ENUM, WORK_MODES.index("white")),
        (22, DT.DT_VALUE, valor),
    ]))


def color(dev: dict, h: int, s: int, v: int) -> None:
    """h(0-360), s(0-1000), v(0-1000)."""
    asyncio.run(_apply(dev, [
        (20, DT.DT_BOOL, True),
        (21, DT.DT_ENUM, WORK_MODES.index("colour")),
        (24, DT.DT_STRING, _hsv_hex(h, s, v)),
    ]))


def escanear(devices: list[dict]) -> dict:
    """Escanea, identifica y devuelve {device_id: address} (cacheado)."""
    return asyncio.run(_identify(devices))
