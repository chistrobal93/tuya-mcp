# tuya-mcp

Servidor MCP para controlar ampolletas Tuya / SmartLife desde Claude, hablando
en español: *"prende el velador"*, *"pon la luz azul al 30%"*.

Ofrece dos transportes:

- **Nube** (`tinytuya.Cloud`): funciona aunque las ampolletas no sean alcanzables
  en la LAN del PC (otro SSID, aislamiento de clientes), y es el único que puede
  activar escenas.
- **Bluetooth / BLE** (`tuya_ble`): control local directo, sin internet, usando
  las mismas credenciales. Útil cuando la nube falla o está lenta.

## Requisitos

- Python 3.12+
- Un proyecto en [iot.tuya.com](https://iot.tuya.com) con tus dispositivos
  vinculados (para obtener ACCESS_ID / ACCESS_SECRET).
- Para BLE: un adaptador Bluetooth y las ampolletas al alcance.

## Instalación

```bash
git clone <url-del-repo> tuya-mcp
cd tuya-mcp
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Configuración

Las credenciales las genera el wizard de tinytuya:

```bash
.venv/bin/python -m tinytuya wizard
```

Eso deja en el directorio del proyecto `tinytuya.json` (credenciales de la API) y
`devices.json` (dispositivos con su `local_key`). Ambos están en `.gitignore`
porque contienen secretos; en el repo sólo viven sus plantillas:

- `tinytuya.example.json` → copiar a `tinytuya.json`
- `devices.example.json` → copiar a `devices.json`

`ble_addr.json` se genera solo: es la cache de direcciones BLE por dispositivo.

## Registrar el servidor en Claude

```bash
claude mcp add tuya-luces -s user -- /ruta/a/tuya-mcp/.venv/bin/python /ruta/a/tuya-mcp/server.py
```

## Tools disponibles

### Vía nube

| Tool | Qué hace |
| --- | --- |
| `listar_luces` | Lista las ampolletas configuradas y si están encendidas |
| `encender` / `apagar` | Enciende o apaga una ampolleta por nombre (match parcial) |
| `brillo` | Ajusta el brillo, 0-100 |
| `color` | Cambia el color: nombre (`rojo`, `celeste`, `cálido`…) o hex `#RRGGBB` |
| `estado` | Estado detallado de una ampolleta |
| `listar_escenas` / `activar_escena` | Escenas definidas en la app SmartLife |

### Vía Bluetooth

| Tool | Qué hace |
| --- | --- |
| `escanear_ble` | Identifica qué ampolletas están al alcance por BLE |
| `encender_ble` / `apagar_ble` | Encender / apagar sin pasar por la nube |
| `brillo_ble` | Brillo 0-100 (modo blanco) |
| `color_ble` | Color por nombre o hex |

## Notas sobre BLE

Confirmado probando contra el hardware (ampolletas categoría `dj`, combo
BLE+WiFi):

- Autentican con las credenciales que ya están en `devices.json`.
- Hablan el protocolo BLE v3 y **no** publican sus datapoints solas, así que para
  escribir un DP hay que inyectarlo en la colección antes de enviarlo.
- El anuncio BLE no expone el uuid de forma decodificable: el mapeo dirección →
  ampolleta se hace por "prueba de emparejamiento" (la credencial correcta
  autentica en 2-3s, una incorrecta falla por timeout) y se cachea.
- Las direcciones BLE **rotan**, por lo que la cache se invalida sola y se
  reidentifica escaneando cuando la dirección guardada ya no aparece.
