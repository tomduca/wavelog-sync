#!/usr/bin/env python3
"""
Revisa contra LoTW los indicativos de un ADIF y genera un informe Markdown.

Usa la lista pública de usuarios de LoTW (https://lotw.arrl.org/lotw-user-activity.csv:
indicativo + fecha/hora del último upload). No necesita cuenta ni API key. El CSV se guarda
en estado/ y se vuelve a bajar si tiene más de un día.

Uso:
  python lotw_actividad.py temp/log.adi              # escribe temp/log.lotw.md
  python lotw_actividad.py temp/log.adi -o informe.md
  python lotw_actividad.py temp/log.adi --actualizar # fuerza bajar de nuevo el CSV

El informe tiene dos listas:
  - En LoTW: ordenados del upload más reciente al más viejo.
  - No están en LoTW.
Si el indicativo exacto no figura (p. ej. EA8/DL1ABC o DL1ABC/P), se prueba con el
indicativo base y se marca en la tabla.
"""

import argparse
import csv
import io
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests

from wavelog_sync import parsear_adif

BASE = Path(__file__).resolve().parent
LOTW_CSV_URL = "https://lotw.arrl.org/lotw-user-activity.csv"
LOTW_CACHE = BASE / "estado" / "lotw-user-activity.csv"
CACHE_MAX_SEG = 24 * 3600


def lotw_usuarios(actualizar=False):
    """Devuelve {INDICATIVO: datetime UTC del último upload}."""
    viejo = not LOTW_CACHE.exists() or time.time() - LOTW_CACHE.stat().st_mtime > CACHE_MAX_SEG
    if actualizar or viejo:
        print(f"Bajando {LOTW_CSV_URL} ...")
        r = requests.get(LOTW_CSV_URL, timeout=120)
        r.raise_for_status()
        LOTW_CACHE.parent.mkdir(exist_ok=True)
        tmp = LOTW_CACHE.with_suffix(".tmp")
        tmp.write_bytes(r.content)
        tmp.replace(LOTW_CACHE)
    usuarios = {}
    texto = LOTW_CACHE.read_text(encoding="utf-8", errors="replace")
    for fila in csv.reader(io.StringIO(texto)):
        if len(fila) < 2:
            continue
        call = fila[0].strip().upper()
        hora = fila[2].strip() if len(fila) > 2 else "00:00:00"
        try:
            cuando = datetime.strptime(f"{fila[1].strip()} {hora}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue  # encabezado o línea rota
        usuarios[call] = cuando.replace(tzinfo=timezone.utc)
    return usuarios


def call_base(call):
    """EA8/DL1ABC/P -> DL1ABC: el segmento más largo (sufijos/prefijos de portable fuera)."""
    partes = [p for p in call.split("/") if p]
    return max(partes, key=len) if partes else call


def agrupar_por_call(registros):
    """{CALL: {'qsos': n, 'pais': str, 'ultimo_qso': 'YYYYMMDD', 'confirmado': bool}}"""
    calls = defaultdict(lambda: {"qsos": 0, "pais": "", "ultimo_qso": "", "confirmado": False})
    for reg in registros:
        c = reg["campos"]
        call = c.get("CALL", "").strip().upper()
        if not call:
            continue
        d = calls[call]
        d["qsos"] += 1
        d["pais"] = d["pais"] or c.get("COUNTRY", "")
        d["ultimo_qso"] = max(d["ultimo_qso"], c.get("QSO_DATE", ""))
        d["confirmado"] = d["confirmado"] or c.get("LOTW_QSL_RCVD", "").upper() in ("Y", "V")
    return calls


def fmt_fecha(yyyymmdd):
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}" if len(yyyymmdd) == 8 else yyyymmdd


def informe(ruta_adif, calls, usuarios):
    ahora = datetime.now(timezone.utc)
    en_lotw, fuera = [], []
    for call, d in calls.items():
        usado = call if call in usuarios else call_base(call)
        if usado in usuarios:
            en_lotw.append((call, usado, usuarios[usado], d))
        else:
            fuera.append((call, d))
    en_lotw.sort(key=lambda x: x[2], reverse=True)
    fuera.sort(key=lambda x: x[0])

    lineas = [
        f"# Actividad en LoTW — {ruta_adif.name}",
        "",
        f"Generado {ahora:%Y-%m-%d %H:%M} UTC. Fuente: lista pública de usuarios de LoTW "
        f"(CSV del {datetime.fromtimestamp(LOTW_CACHE.stat().st_mtime):%Y-%m-%d}).",
        "",
        f"- Indicativos en el ADIF: **{len(calls)}**",
        f"- En LoTW: **{len(en_lotw)}**",
        f"- No están en LoTW: **{len(fuera)}**",
        "",
        f"## En LoTW ({len(en_lotw)}) — del más activo al menos activo",
        "",
        "| # | Indicativo | Último upload LoTW | Hace (días) | QSOs | Último QSO | País | Confirmado LoTW |",
        "|---|---|---|---:|---:|---|---|---|",
    ]
    for i, (call, usado, cuando, d) in enumerate(en_lotw, 1):
        nombre = call if usado == call else f"{call} (como {usado})"
        dias = (ahora - cuando).days
        lineas.append(
            f"| {i} | {nombre} | {cuando:%Y-%m-%d} | {dias} | {d['qsos']} | "
            f"{fmt_fecha(d['ultimo_qso'])} | {d['pais']} | {'sí' if d['confirmado'] else ''} |"
        )
    lineas += [
        "",
        f"## No están en LoTW ({len(fuera)})",
        "",
        "| Indicativo | QSOs | Último QSO | País |",
        "|---|---:|---|---|",
    ]
    for call, d in fuera:
        lineas.append(f"| {call} | {d['qsos']} | {fmt_fecha(d['ultimo_qso'])} | {d['pais']} |")
    return "\n".join(lineas) + "\n", len(en_lotw), len(fuera)


def main():
    ap = argparse.ArgumentParser(description="Informe de actividad en LoTW de los indicativos de un ADIF.")
    ap.add_argument("adif", type=Path, help="archivo .adi a revisar")
    ap.add_argument("-o", "--salida", type=Path, help="archivo .md (default: junto al ADIF, .lotw.md)")
    ap.add_argument("--actualizar", action="store_true", help="vuelve a bajar el CSV de LoTW aunque esté al día")
    args = ap.parse_args()

    if not args.adif.exists():
        sys.exit(f"No existe {args.adif}")
    registros = parsear_adif(args.adif.read_text(encoding="utf-8", errors="replace"))
    calls = agrupar_por_call(registros)
    if not calls:
        sys.exit("El ADIF no tiene QSOs con CALL.")

    usuarios = lotw_usuarios(args.actualizar)
    texto, n_si, n_no = informe(args.adif, calls, usuarios)
    salida = args.salida or args.adif.with_suffix(".lotw.md")
    salida.write_text(texto, encoding="utf-8")
    print(f"{len(registros)} QSOs, {len(calls)} indicativos: {n_si} en LoTW, {n_no} no.")
    print(f"Informe: {salida}")


if __name__ == "__main__":
    main()
