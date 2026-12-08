"""Grafik-Daten fuer die Oberflaeche (v1.16.0): Song-Wellenform und Clip-Vorschaubilder.

Beides rechnet ffmpeg aus; die Ergebnisse liegen im Zwischenspeicher daten/grafik und werden
nur neu berechnet, wenn sich die Quelldatei aendert. Maestro wird dafuer nicht gefragt."""
from __future__ import annotations

import array
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import einblendung
import galerie
import schnitt
from zustand import BASIS

PUNKTE = 720           # Balken der Wellenform (reicht fuer volle Breite)
ABTAST = 4000          # Hz fuer die Analyse (Lautstaerke-Huelle, nicht fuer den Klang)
BILD_BREITE = 240      # Pixel der Clip-Vorschaubilder
_OHNE_FENSTER = 0x08000000 if sys.platform == "win32" else 0   # kein schwarzes Konsolenfenster unter Windows


def _cache_ordner() -> Path:
    o = BASIS / "daten" / "grafik"
    o.mkdir(parents=True, exist_ok=True)
    return o


def _schluessel(pfad: Path, extra: str = "") -> str:
    st = pfad.stat()
    roh = f"{pfad.resolve()}|{st.st_size}|{int(st.st_mtime)}|{extra}"
    return hashlib.sha1(roh.encode("utf-8")).hexdigest()[:20]


def wellenform(cfg: dict, song: Path, punkte: int = PUNKTE) -> dict:
    """{'dauer': Sekunden, 'spitzen': [0..1, ...]} – Lautstaerke-Spitzen gleich breiter Abschnitte."""
    if not song.is_file():
        raise FileNotFoundError(f"Song nicht gefunden: {song}")
    ziel = _cache_ordner() / f"welle_{_schluessel(song, str(punkte))}.json"
    if ziel.is_file():
        try:
            return json.loads(ziel.read_text(encoding="utf-8"))
        except ValueError:
            pass
    ffmpeg = einblendung.ffmpeg_finden(cfg)
    if not ffmpeg:
        raise RuntimeError("ffmpeg nicht gefunden (Einstellungen → ffmpeg-Pfad).")
    roh = subprocess.run([ffmpeg, "-v", "error", "-i", str(song), "-ac", "1", "-ar", str(ABTAST), "-f", "s16le", "-"],
                         capture_output=True, timeout=180, creationflags=_OHNE_FENSTER).stdout
    werte = array.array("h")
    werte.frombytes(roh[: len(roh) // 2 * 2])
    if sys.byteorder == "big":
        werte.byteswap()
    n = len(werte)
    if not n:
        raise RuntimeError("ffmpeg konnte den Song nicht lesen.")
    schritt = max(1, n // punkte)
    spitzen = []
    for i in range(0, n, schritt):
        teil = werte[i:i + schritt]
        spitzen.append(max(max(teil), -min(teil)))
    hoechst = max(spitzen) or 1
    daten = {"dauer": round(n / ABTAST, 2), "spitzen": [round(s / hoechst, 3) for s in spitzen[:punkte]]}
    ziel.write_text(json.dumps(daten), encoding="utf-8")
    return daten


def clipbild(cfg: dict, video: Path) -> Path:
    """Standbild aus der Mitte eines Clips (JPG, 240 px breit), zwischengespeichert."""
    ziel = _cache_ordner() / f"bild_{_schluessel(video)}.jpg"
    if ziel.is_file() and ziel.stat().st_size:
        return ziel
    ffmpeg = einblendung.ffmpeg_finden(cfg)
    if not ffmpeg:
        raise RuntimeError("ffmpeg nicht gefunden.")
    dauer = 0.0
    try:
        import export
        dauer = float(export.video_info(ffmpeg, video).get("dauer") or 0)
    except Exception:
        pass
    zeit = f"{max(0.0, dauer * 0.5):.2f}" if dauer else "1"
    for ss in (zeit, "0"):
        subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", ss, "-i", str(video), "-frames:v", "1",
                        "-vf", f"scale={BILD_BREITE}:-2", "-q:v", "5", str(ziel)],
                       capture_output=True, timeout=60, creationflags=_OHNE_FENSTER)
        if ziel.is_file() and ziel.stat().st_size:
            return ziel
    raise RuntimeError(f"Kein Standbild aus {video.name}")


def _clip_dateien(cfg: dict, projekt: dict) -> dict[int, str]:
    """Clip-Nummer (1-basiert) -> Datei, die gerade im Video steckt (Original oder uebernommener Nachdreh).
    Toleriert fehlende Clips (z. B. waehrend des Renderns)."""
    if not projekt.get("job_id"):
        return {}
    ordner = galerie.ordner(cfg)
    aus = {i + 1: d for i, d in schnitt.originale(projekt, ordner).items()}
    for v in projekt.get("nachdreh_verlauf") or []:
        if not (v.get("dateien") and (ordner / v["dateien"][-1]).is_file()):
            continue
        nr = int(v.get("clip_index", -1)) + 1
        if v.get("status") == "uebernommen" or (v.get("status") == "fertig" and nr not in aus):
            aus[nr] = v["dateien"][-1]      # gewaehlte Fassung bzw. Ersatz fuer ein fehlendes Original
    return aus


def zeitleiste(cfg: dict, projekt: dict) -> dict:
    """Alles fuer die grafische Zeitleiste: Clip-Zeiten, Abschnitte, Dateien, Wellenform (falls Song da)."""
    anzeige = {int(c["nr"]): c for c in projekt.get("clips_anzeige") or [] if str(c.get("nr", "")).isdigit()}
    clips = []
    for i, f in enumerate(projekt.get("fenster") or []):
        nr = int(f.get("index") or i + 1)
        a = anzeige.get(nr, {})
        clips.append({"nr": nr, "start": float(f.get("start_seconds") or 0), "ende": float(f.get("end_seconds") or 0),
                      "label": a.get("label") or "", "abschnitt": a.get("abschnitt") or ""})
    erg = {"clips": clips, "dateien": {}, "welle": None, "hinweis": ""}
    try:
        erg["dateien"] = {str(k): v for k, v in _clip_dateien(cfg, projekt).items()}
    except Exception as e:      # Ausgabeordner fehlt o. Ae. – Zeitleiste geht trotzdem
        erg["hinweis"] = f"Vorschaubilder nicht verfuegbar: {e}"
    song = Path(projekt.get("song") or "") if projekt.get("art") != "kurzfilm" and projekt.get("song") else None
    if song:
        try:
            erg["welle"] = wellenform(cfg, song)
        except Exception as e:
            erg["hinweis"] = (erg["hinweis"] + " · " if erg["hinweis"] else "") + f"Wellenform nicht verfuegbar: {e}"
    return erg
