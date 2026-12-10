"""Pruefung "leerer Anfang" nach dem Rendern (seit v1.24.0).

Problem (My Wife, My Life, My Destiny, 09./10.12.2026): H3 beginnt manche Clips mit dem Ortsfoto ohne Figuren
(Clip 4: 0,9 s, Clip 9: 1,9 s) oder mit dem grauen Hintergrund des Referenzbildes, der erst nach ~1 s in den Ort
ueberblendet (Testclip 21). Erkannt wird das an den ersten 3,5 s des Clips (10 Bilder/s, 48x27 Graustufen):
- harter Schnitt: ein Bildsprung >= 25 und >= 5x so gross wie die uebliche Bewegung im Clip
- Ueberblendung: Bild 0 -> 1,5 s veraendert sich >= 1,6x so stark wie 1,5 s -> 3,0 s (und mindestens 30)
Eingestellt an den 26 Clips des Projekts und zwei Testclips: trifft Clip 4, 9 und den grauen Testclip,
keinen der uebrigen (Blitze in Clip 20 bleiben mit 22,9 unter der Schwelle).
Ohne numpy, damit es mit jeder Python-Installation des Assistenten laeuft.
"""
from __future__ import annotations

import statistics
import subprocess
from pathlib import Path

B, H, FPS, DAUER = 48, 27, 10, 3.5
SCHNITT_MIN, SCHNITT_FAKTOR = 25.0, 5.0
BLENDE_MIN, BLENDE_FAKTOR = 30.0, 1.6


def _bilder(ffmpeg: str, datei: Path) -> list[bytes]:
    r = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-t", str(DAUER), "-i", str(datei),
                        "-vf", f"fps={FPS},scale={B}:{H},format=gray", "-f", "rawvideo", "-"],
                       capture_output=True, timeout=120)
    roh, n = r.stdout, B * H
    return [roh[i:i + n] for i in range(0, len(roh) - n + 1, n)]


def _diff(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def bewerten(bilder: list[bytes]) -> dict | None:
    """{'art': 'schnitt'|'blende', 'bis': Sekunden, 'wert': …} oder None (Anfang in Ordnung)."""
    if len(bilder) < 31:
        return None
    sprung = [_diff(bilder[i], bilder[i + 1]) for i in range(len(bilder) - 1)]
    ruhe = statistics.median(sprung) or 0.1
    j = max(range(len(sprung)), key=lambda i: sprung[i])
    if sprung[j] >= SCHNITT_MIN and sprung[j] >= SCHNITT_FAKTOR * ruhe and (j + 1) / FPS <= 3.0:
        return {"art": "schnitt", "bis": round((j + 1) / FPS, 1), "wert": round(sprung[j], 1)}
    frueh, spaet = _diff(bilder[0], bilder[15]), _diff(bilder[15], bilder[30])
    if frueh >= BLENDE_MIN and frueh >= BLENDE_FAKTOR * max(spaet, 1.0):
        # Ende der Blende: letzter grosser Sprung in den ersten 2 s
        grenze = 2 * ruhe
        bis = max((i + 1 for i in range(min(20, len(sprung))) if sprung[i] > grenze), default=15)
        return {"art": "blende", "bis": round(bis / FPS, 1), "wert": round(frueh, 1)}
    return None


def pruefen(ffmpeg: str, datei: Path) -> dict | None:
    return bewerten(_bilder(ffmpeg, datei))


def text(befund: dict | None) -> str:
    if not befund:
        return ""
    if befund["art"] == "schnitt":
        return f"leerer Anfang: ungeplanter Schnitt bei {befund['bis']:.1f} s".replace(".", ",")
    return f"Anfang blendet erst bis ca. {befund['bis']:.1f} s in die Szene über".replace(".", ",")


def fuer_clips(ffmpeg: str, projekt: dict, clips: list[dict]) -> dict[int, dict]:
    """{Clip-Nr: Befund} fuer die Clips mit auffaelligem Anfang. Ergebnisse je Datei im Projekt zwischengespeichert."""
    speicher = projekt.setdefault("anfang_pruefung", {})
    aus = {}
    for c in clips:
        name = Path(c["datei"]).name
        if name not in speicher:
            try:
                speicher[name] = pruefen(ffmpeg, Path(c["datei"])) or {}
            except (OSError, subprocess.SubprocessError):
                continue
        if speicher[name]:
            aus[int(c["nr"])] = speicher[name]
    return aus


def filter_text(befund: dict | None) -> str:
    """ffmpeg-Filter: das erste gute Bild ueber den kaputten Anfang halten – Laenge und Lippensync bleiben gleich."""
    if not befund:
        return ""
    ab = min(3.0, float(befund["bis"]) + 0.1)
    return f"trim=start={ab:.2f},setpts=PTS-STARTPTS,tpad=start_mode=clone:start_duration={ab:.2f},"
