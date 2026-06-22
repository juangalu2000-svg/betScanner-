"""
BETSCANNER — versión GitHub Actions
Se ejecuta cada 10 minutos, revisa mensajes NUEVOS desde la
última ejecución, los procesa y se apaga.
"""
import os
import json
import re
import asyncio
from datetime import datetime
from telethon import TelegramClient
from telethon.sessions import StringSession
import gspread
from google.oauth2.service_account import Credentials

# ============================================
# CONFIGURACIÓN (desde variables de entorno / secrets)
# ============================================
API_ID = int(os.environ["TELEGRAM_API_ID"])
API_HASH = os.environ["TELEGRAM_API_HASH"]
SESSION_STRING = os.environ["TELEGRAM_SESSION"]
GOOGLE_CREDENTIALS_JSON = os.environ["GOOGLE_CREDENTIALS"]

SHEET_ID = "1l616wz5PSta0xkiz4bjTjFNh05vGGT9tlF2KvrS21JY"
SHEET_NAME = "Hoja 1"

BOTS_OBJETIVO = {
    "futbolbrain_bot": "futbolbrain",
    "betpracticestudiobot": "betpractice"
}

MIN_VALUE_PCT = 10
MIN_ODDS = 1.40
MAX_ODDS = 2.00

STATE_FILE = "state.json"

# ============================================
# ESTADO (qué mensajes ya procesamos)
# ============================================
def cargar_estado():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {bot: 0 for bot in BOTS_OBJETIVO}

def guardar_estado(estado):
    with open(STATE_FILE, "w") as f:
        json.dump(estado, f)

# ============================================
# GOOGLE SHEETS
# ============================================
def get_sheet():
    info = json.loads(GOOGLE_CREDENTIALS_JSON)
    creds = Credentials.from_service_account_info(
        info,
        scopes=["https://spreadsheets.google.com/feeds",
                "https://www.googleapis.com/auth/drive"]
    )
    client = gspread.authorize(creds)
    return client.open_by_key(SHEET_ID).worksheet(SHEET_NAME)

def añadir_pick(sheet, pick):
    sheet.append_row([
        pick.get("fecha", ""),
        pick.get("partido", ""),
        pick.get("liga", ""),
        pick.get("mercado", ""),
        pick.get("seleccion", ""),
        pick.get("cuota_bp", ""),
        pick.get("cuota_b365", ""),
        pick.get("valor_pct", ""),
        pick.get("stake", ""),
        pick.get("fuente", "")
    ])
    print(f"✅ Pick: {pick.get('partido')} | {pick.get('mercado')} | B365:{pick.get('cuota_b365')} | {pick.get('valor_pct')}%")

# ============================================
# PARSERS
# ============================================
def calcular_valor(bp, b365):
    if not bp or not b365 or bp == 0:
        return 0
    return round(((1/bp) - (1/b365)) / (1/b365) * 100, 1)

def calcular_stake(val):
    if val >= 20: return "2u"
    if val >= 15: return "1.5u"
    return "1u"

def parsear_futbolbrain(texto):
    picks = []
    try:
        liga_match = re.search(r'^([A-Z]{2,3}-[A-Z]{2,3}):\s*(.+?)\s*$', texto, re.MULTILINE)
        partido = liga_match.group(2).strip() if liga_match else None
        liga = liga_match.group(1).strip() if liga_match else None

        mercado_match = re.search(r'Market\s+(.+?)\s*\(Bet365\):\s*([\d.]+)', texto)
        mercado = mercado_match.group(1).strip() if mercado_match else None
        cuota_b365 = float(mercado_match.group(2)) if mercado_match else None

        kickoff_match = re.search(r'Kickoff:\s*(\d{2}:\d{2})', texto)
        kickoff = kickoff_match.group(1) if kickoff_match else ""

        if partido and mercado and cuota_b365:
            picks.append({
                "fecha": datetime.now().strftime("%d/%m/%Y"),
                "partido": partido,
                "liga": liga or "",
                "mercado": mercado,
                "seleccion": mercado.split()[0] if mercado else "",
                "cuota_bp": "",
                "cuota_b365": cuota_b365,
                "valor_pct": "",
                "stake": "1u",
                "fuente": f"FutbolBrain {kickoff}"
            })
    except Exception as e:
        print(f"Error parseando FutbolBrain: {e}")
    return picks

def parsear_betpractice(texto):
    picks = []
    try:
        lineas = texto.strip().split('\n')
        for linea in lineas:
            bp_match = re.search(r'BP[:\s]*([\d.]+)', linea)
            b365_match = re.search(r'B365[:\s]*([\d.]+)', linea)

            if bp_match and b365_match:
                bp = float(bp_match.group(1))
                b365 = float(b365_match.group(1))
                valor = calcular_valor(bp, b365)

                if valor >= MIN_VALUE_PCT and MIN_ODDS <= b365 <= MAX_ODDS and b365 > bp:
                    picks.append({
                        "fecha": datetime.now().strftime("%d/%m/%Y"),
                        "partido": "",
                        "liga": "",
                        "mercado": "",
                        "seleccion": "",
                        "cuota_bp": bp,
                        "cuota_b365": b365,
                        "valor_pct": valor,
                        "stake": calcular_stake(valor),
                        "fuente": "Betpractice"
                    })
    except Exception as e:
        print(f"Error parseando Betpractice: {e}")
    return picks

PARSERS = {
    "futbolbrain": parsear_futbolbrain,
    "betpractice": parsear_betpractice
}

# ============================================
# MAIN
# ============================================
async def main():
    print(f"🚀 BetScanner GitHub Actions — {datetime.now()}")

    sheet = get_sheet()
    if sheet.row_count == 0 or not sheet.row_values(1):
        sheet.append_row(["fecha","partido","liga","mercado","selección",
                         "cuota_BP","cuota_B365","valor_pct","stake","fuente"])
    print("✅ Google Sheets conectado")

    estado = cargar_estado()
    print(f"📂 Estado anterior: {estado}")

    client = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
    await client.start()
    print("✅ Telegram conectado")

    total_picks = 0

    for username, tipo in BOTS_OBJETIVO.items():
        try:
            entity = await client.get_entity(username)
            last_id = estado.get(username, 0)

            mensajes = await client.get_messages(entity, min_id=last_id, limit=50)
            print(f"\n📩 @{username}: {len(mensajes)} mensaje(s) nuevo(s)")

            if not mensajes:
                continue

            # Procesar en orden cronológico (Telethon los da del más nuevo al más viejo)
            for i, msg in enumerate(reversed(mensajes)):
                if not msg.text:
                    continue
                # DEBUG: mostrar los primeros 3 mensajes en crudo
                if i < 3:
                    print(f"--- DEBUG msg {msg.id} ---")
                    print(repr(msg.text[:400]))
                    print("--- fin debug ---")
                parser = PARSERS[tipo]
                picks = parser(msg.text)
                for pick in picks:
                    añadir_pick(sheet, pick)
                    total_picks += 1

            # Actualizar estado con el ID del mensaje más reciente
            estado[username] = max(m.id for m in mensajes)

        except Exception as e:
            print(f"❌ Error con @{username}: {e}")

    guardar_estado(estado)
    print(f"\n=== FIN. Picks añadidos: {total_picks} ===")

    await client.disconnect()

if __name__ == "__main__":
    asyncio.run(main())
