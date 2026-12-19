"""Update direkt von GitHub (seit v1.34.0).

Ablauf:
1. Neuestes Release von PapaDerNerd/Maestro-Assistent-AI abfragen (seit 1.35.1 – Umzug; vorher maestro-assistent) (öffentlich, ohne Schlüssel).
2. Ist es neuer als die installierte Version, Versionsnummer, Datum und Änderungstext zeigen.
3. Erst nach Bestätigung update-X.Y.Z.zip herunterladen.
4. SHA-256 der Datei mit der Prüfsumme vergleichen, die GitHub für den Anhang angibt (Feld "digest";
   ersatzweise die Prüfsumme im Release-Text). Ohne passende Prüfsumme wird nichts eingespielt.
5. Die Version im ZIP muss zur Release-Version passen. Danach wie beim ZIP-Upload: sichern, einspielen, neu starten.

Nur dieses eine Repository, nur HTTPS. Eingespielt wird nie automatisch.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.request
from pathlib import Path

import aktualisieren

REPO = "PapaDerNerd/Maestro-Assistent-AI"   # v1.35.1: Umzug – Weiterentwicklung als „Maestro Assistent AI“
API = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD_PRAEFIX = f"https://github.com/{REPO}/releases/download/"
ASSET_PRAEFIX = f"https://api.github.com/repos/{REPO}/releases/assets/"   # v1.35.1: Download ueber die API
CACHE = aktualisieren.BASIS / "daten" / "update_check_ai.json"   # v1.35.1: neuer Cache, alter Stand gilt nicht mehr
TAG_SEKUNDEN = 24 * 3600


class GithubFehler(Exception):
    pass


class ZuGross(GithubFehler):
    pass


def _holen(url: str, max_bytes: int, datei: bool = False) -> bytes:
    """HTTPS-Abruf mit Zeitlimit und Größengrenze (in Tests ersetzt)."""
    anfrage = urllib.request.Request(url, headers={"User-Agent": "Maestro-Assistent",
                                                   "Accept": "application/octet-stream" if datei else "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(anfrage, timeout=30) as r:
            daten = r.read(max_bytes + 1)
    except OSError as e:
        raise GithubFehler(f"GitHub nicht erreichbar ({e}).") from e
    if len(daten) > max_bytes:
        raise ZuGross("Die Datei ist zu groß für ein Update.")
    return daten


def version_tupel(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", str(v or ""))[:3])


def _pruefsumme(release: dict, asset: dict) -> str:
    digest = str(asset.get("digest") or "")
    if digest.lower().startswith("sha256:") and re.fullmatch(r"[0-9a-f]{64}", digest[7:].lower()):
        return digest[7:].lower()
    funde = set(re.findall(r"\b[0-9a-f]{64}\b", (release.get("body") or "").lower()))
    return funde.pop() if len(funde) == 1 else ""


def pruefen(installiert: str) -> dict:
    """Neuestes Release abfragen. Rückgabe {neu, version, datum, text, url, groesse_mb, sha256} oder {neu: False, …}."""
    try:
        release = json.loads(_holen(API, 2 * 1024 * 1024).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise GithubFehler("Unerwartete Antwort von GitHub.") from e
    version = str(release.get("tag_name") or "").lstrip("vV")
    if not version_tupel(version):
        raise GithubFehler("Das neueste Release hat keine Versionsnummer.")
    erg = {"neu": version_tupel(version) > version_tupel(installiert), "version": version, "installiert": installiert,
           "datum": str(release.get("published_at") or "")[:10], "titel": release.get("name") or "",
           "text": (release.get("body") or "")[:6000], "seite": release.get("html_url") or "",
           "geprueft": int(time.time())}
    name = f"update-{version}.zip"
    asset = next((a for a in release.get("assets") or [] if a.get("name") == name), None)
    if asset:
        url = str(asset.get("browser_download_url") or "")
        api_url = str(asset.get("url") or "")
        erg.update(url=url if url.startswith(DOWNLOAD_PRAEFIX) else "", groesse_mb=round((asset.get("size") or 0) / 1e6, 1),
                   api_url=api_url if api_url.startswith(ASSET_PRAEFIX) else "", sha256=_pruefsumme(release, asset))
    if erg["neu"] and not erg.get("url"):
        erg["hinweis"] = f"Im Release fehlt {name} – bitte die ZIP von Hand über „Update einspielen“ laden."
    elif erg["neu"] and not erg.get("sha256"):
        erg["hinweis"] = "GitHub nennt für dieses Release keine Prüfsumme – automatisch einspielen ist deshalb gesperrt."
    _merken(erg)
    return erg


def _merken(erg: dict) -> None:
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(erg, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def letzte_pruefung() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def still_pruefen(installiert: str) -> dict:
    """Höchstens einmal am Tag wirklich fragen, sonst das gemerkte Ergebnis (für den Hinweis beim Start)."""
    alt = letzte_pruefung()
    if alt and time.time() - float(alt.get("geprueft") or 0) < TAG_SEKUNDEN:
        alt = dict(alt)
        alt["neu"] = version_tupel(alt.get("version")) > version_tupel(installiert)
        return alt
    return pruefen(installiert)


def herunterladen(installiert: str, version: str) -> bytes:
    """Release erneut abfragen, ZIP laden und prüfen. Gibt die geprüften Bytes zurück."""
    info = pruefen(installiert)
    if info["version"] != str(version or "").lstrip("vV"):
        raise GithubFehler(f"Auf GitHub ist inzwischen Version {info['version']} die neueste – bitte erneut prüfen.")
    if not info["neu"]:
        raise GithubFehler(f"Version {info['version']} ist nicht neuer als die installierte ({installiert}).")
    if not info.get("url"):
        raise GithubFehler(f"Im Release fehlt update-{info['version']}.zip.")
    if not info.get("sha256"):
        raise GithubFehler("Keine Prüfsumme auf GitHub – Update wird aus Sicherheitsgründen nicht eingespielt.")
    roh = laden(info)
    ist = hashlib.sha256(roh).hexdigest()
    if ist != info["sha256"]:
        raise GithubFehler(f"Prüfsumme stimmt nicht (erwartet {info['sha256'][:12]}…, erhalten {ist[:12]}…) – "
                           "nichts eingespielt.")
    try:
        neu = aktualisieren.pruefen(roh)["neu"]
    except aktualisieren.UpdateFehler as e:
        raise GithubFehler(str(e)) from e
    if version_tupel(neu) != version_tupel(info["version"]):
        raise GithubFehler(f"Das ZIP enthält Version {neu}, das Release heißt {info['version']} – nichts eingespielt.")
    return roh


def laden(info: dict) -> bytes:
    """v1.35.1: erst über die API-Adresse (bei manchen PCs bricht github.com/…/releases/download die Verbindung ab,
    WinError 10054), dann über den normalen Download-Link – je bis zu drei Versuche mit kurzer Pause."""
    wege = [u for u in (info.get("api_url"), info.get("url")) if u]
    letzter = None
    for url in wege:
        for versuch in range(3):
            try:
                return _holen(url, aktualisieren.MAX_GROESSE, datei=True)
            except ZuGross:
                raise
            except GithubFehler as e:
                letzter = e
                time.sleep(1.5 * (versuch + 1) if not _TEST else 0)
    raise GithubFehler(f"Download von GitHub fehlgeschlagen ({letzter}). Bitte die ZIP von der Release-Seite laden "
                       "und über „Update einspielen“ von Hand einspielen.")


def download_testen(installiert: str) -> dict:
    """Lädt das neueste Release-ZIP und prüft die Prüfsumme – spielt nichts ein (für den Einrichtungs-Check)."""
    info = pruefen(installiert)
    if not info.get("sha256"):
        raise GithubFehler("Keine Prüfsumme auf GitHub – Update wird aus Sicherheitsgründen nicht eingespielt.")
    roh = laden(info)
    ok = hashlib.sha256(roh).hexdigest() == info["sha256"]
    return {"ok": ok, "version": info["version"], "mb": round(len(roh) / 1e6, 1)}


_TEST = False


# --- Dateien importieren (seit v1.34.0) ---------------------------------------------------------------------
IMPORT_ORDNER = "Import"
MAX_BILD = 50 * 1024 * 1024
MAX_AUDIO = 300 * 1024 * 1024


def import_ziel(medien: Path, dateiname: str, bild_endungen, audio_endungen) -> tuple[Path, int]:
    """Sicherer Zielpfad in <Medienordner>/Import (kein Überschreiben) und erlaubte Größe."""
    name = Path(str(dateiname or "").replace("\\", "/")).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    stamm, endung = Path(name).stem, Path(name).suffix.lower()
    if endung in bild_endungen:
        grenze = MAX_BILD
    elif endung in audio_endungen:
        grenze = MAX_AUDIO
    else:
        raise ValueError("Nur Bilder (png, jpg, webp …) und Songs (mp3, wav …) können importiert werden.")
    if not stamm:
        stamm = "import"
    ordner = Path(medien) / IMPORT_ORDNER
    ziel = ordner / f"{stamm}{endung}"
    n = 2
    while ziel.exists():
        ziel = ordner / f"{stamm}_{n}{endung}"
        n += 1
    return ziel, grenze
