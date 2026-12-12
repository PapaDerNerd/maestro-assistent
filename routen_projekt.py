"""HTTP-Routen: Projekt planen, pruefen, rendern, speichern, Darsteller, Prompt-Check, Testlauf.

Teil des Maestro Assistenten (aus app.py ausgelagert in v1.9.0)."""
from __future__ import annotations

import steckbrief

import briefing

import protokoll
from urllib.parse import parse_qs

import claude_bruecke
import re
import drehbuch
import planer
import pruefung as promptcheck
from mcp_client import MaestroFehler
from ollama_client import OllamaFehler
from pathlib import Path
from planung import SONG_ANALYSE, claude_uebernehmen, erneut_pruefen, konzept_neu, plan_erstellen, prompts_schreiben, song_analysieren
from render import rendern, testlauf_starten, testlauf_status, testlauf_vorbereiten
from zustand import AKTUELL, im_hintergrund, oeffentliches_projekt, ollama, ollama_bild


NICHT = object()   # "Route gehoert nicht zu diesem Modul"


def nebenfiguren_liste() -> list[dict]:
    """Nebenfiguren fuer Seite 2: Name, Konzepttext, englisches Aussehen und woher es stammt."""
    konzept = dict(steckbrief.nebenfiguren_konzept(AKTUELL))
    eigen = AKTUELL.get("nebenfiguren") or {}
    auto = AKTUELL.get("nebenfiguren_auto") or {}
    namen = list(konzept) + [n for n in list(eigen) + list(auto) if n not in konzept]
    haupt = set(planer.namen(AKTUELL))
    clips = AKTUELL.get("prompts") or []
    aus = []
    for n in dict.fromkeys(namen):
        if n in haupt:
            continue
        in_clips = [i + 1 for i, p in enumerate(clips) if steckbrief._kommt_vor(n, (p or {}).get("video_prompt", ""))]
        aus.append({"name": n, "konzept": konzept.get(n, ""), "aussehen": eigen.get(n) or auto.get(n, ""),
                    "quelle": "eigen" if eigen.get(n) else ("auto" if auto.get(n) else ""), "clips": in_clips})
    return aus


def get(h, url):
    if url.path == "/api/nebenfiguren":
        return h._json({"liste": nebenfiguren_liste()})
    if url.path == "/api/protokoll":
        q = parse_qs(url.query)
        name = q.get("name", [""])[0] or AKTUELL.get("name", "")
        return h._json({"name": name, "arten": protokoll.ARTEN,
                        "eintraege": protokoll.lesen(name, int(q.get("anzahl", ["400"])[0]), q.get("art", [""])[0])})
    if url.path == "/api/protokoll_text":
        name = parse_qs(url.query).get("name", [""])[0] or AKTUELL.get("name", "")
        roh = protokoll.als_text(name).encode("utf-8")
        h.send_response(200)
        h.send_header("Content-Type", "text/plain; charset=utf-8")
        h.send_header("Content-Disposition", f'attachment; filename="protokoll_{planer.sicherer_name(name)}.txt"')
        h.send_header("Content-Length", str(len(roh)))
        h.end_headers()
        h.wfile.write(roh)
        return True
    if url.path == "/api/darsteller":
        return h._json(planer.darsteller_liste())
    if url.path == "/api/eingaben":
        return h._json(planer.eingaben_liste())
    if url.path == "/api/projekte":
        return h._json(planer.projekte_liste())
    return NICHT


def post(h, url, body):
    if url.path == "/api/steckbrief_uebersetzen":
        text = body.get("text", "")
        if body.get("ort"):
            look = steckbrief.ort_uebersetzen(ollama(), body.get("name", ""), text) or text
        else:
            look = steckbrief.uebersetzen(ollama(), text)   # immer: uebersetzt UND ordnet (Haare, Oberteil, Hose …)
        return h._json({"look": look, "hinweise": steckbrief.pruefen_text(look)})
    if url.path == "/api/steckbrief_aus_bild":
        ziel = body.get("ziel") or "ollama"
        try:
            if ziel == "ollama":
                erg = steckbrief.aus_bild(ollama_bild(), body.get("pfad", ""), body.get("name", ""), body.get("beschreibung", ""),
                                          ort=bool(body.get("ort")))
                protokoll.eintragen(AKTUELL, "info", f"Steckbrief aus Bild ({erg['bild']}, {erg['modell']}): {erg['look']}")
                return h._json({**erg, "hinweise": steckbrief.pruefen_text(erg["look"])})
            info = claude_bruecke.ZIELE.get(ziel, claude_bruecke.ZIELE["claude"])
            if not Path(body.get("pfad", "")).is_file():
                return h._json({"fehler": "Bild nicht gefunden."}, 404)
            return h._json({"auftrag": steckbrief.bild_auftrag(info["name"], body.get("pfad", ""), body.get("name", ""),
                                                               body.get("beschreibung", ""), ort=bool(body.get("ort"))),
                            "url": info["url"], "name": info["name"]})
        except ValueError as e:
            return h._json({"fehler": str(e)}, 400)
    if url.path == "/api/nebenfiguren":
        # Aussehen einer Nebenfigur festlegen (leer = zurueck zum automatischen Vorschlag); gilt ab dem naechsten
        # "Aenderungen pruefen lassen" bzw. Nachdreh
        name = planer.eine_zeile(body.get("name"))
        if not name:
            return h._json({"fehler": "Name fehlt."}, 400)
        if name in planer.namen(AKTUELL):
            return h._json({"fehler": f"„{name}“ hat ein Referenzbild – das Aussehen steht im Figuren-Steckbrief."}, 400)
        eigen = AKTUELL.setdefault("nebenfiguren", {})
        text = planer.eine_zeile(body.get("aussehen"))
        konzept = dict(steckbrief.nebenfiguren_konzept(AKTUELL))
        if body.get("vorschlag") and body.get("ziel") in ("claude", "gemini"):   # v1.27.3: Kopierbruecke

            besch = body.get("beschreibung") or konzept.get(name) or name
            system, nutzer = steckbrief.nebenfigur_anweisung(
                name, besch, list(steckbrief.steckbriefe(AKTUELL)),
                steckbrief.gruppen_anzahl(AKTUELL, name, besch) if steckbrief.ist_gruppe(name, besch) else 0)
            info = claude_bruecke.ZIELE[body["ziel"]]
            ort = "; ".join(f"{n}: {t}" for n, t in steckbrief.orte(AKTUELL).items())
            auftrag = (f"Hello {info['name']}! Please describe the look of a supporting character for a music video "
                       "(video model MiniMax H3). Reply ONLY with the JSON block.\n\n=== TASK ===\n" + system
                       + ("\n\n=== LOCATION ===\n" + ort if ort else "")
                       + "\n\n=== CHARACTER ===\n" + nutzer
                       + '\n\n=== RESPONSE FORMAT (JSON only) ===\n```json\n{"aussehen": "one English line"}\n```')
            return h._json({"auftrag": auftrag, **info})
        if body.get("antwort"):   # v1.27.3: Antwort von Claude/Gemini einlesen

            try:
                text = planer.eine_zeile(claude_bruecke.json_lesen(body["antwort"]).get("aussehen"))
            except ValueError:
                text = planer.eine_zeile(re.sub(r"```(?:json)?", "", str(body["antwort"])))
            if len(text) < 20:
                return h._json({"fehler": "Die Antwort enthält keine brauchbare Beschreibung – bitte den JSON-Block einfügen."}, 400)
            return h._json({"aussehen": steckbrief._einzeln_sichern(name, text)})
        if body.get("vorschlag"):   # neuen Vorschlag von Ollama holen
            try:
                besch = body.get("beschreibung") or konzept.get(name) or name
                text = steckbrief.nebenfigur_uebersetzen(ollama(), name, besch, list(steckbrief.steckbriefe(AKTUELL)),
                                                         steckbrief.gruppen_anzahl(AKTUELL, name, besch)
                                                         if steckbrief.ist_gruppe(name, besch) else 0)
            except (OllamaFehler, OSError) as e:
                return h._json({"fehler": f"Ollama: {e}"}, 500)
            return h._json({"aussehen": text})
        if len(text) > steckbrief.MAX_LAENGE:
            return h._json({"fehler": f"Bitte kürzer (höchstens {steckbrief.MAX_LAENGE} Zeichen)."}, 400)
        if text:
            eigen[name] = text
        else:
            eigen.pop(name, None)
        planer.projekt_speichern(AKTUELL)
        protokoll.eintragen(AKTUELL, "info", f"Nebenfigur {name}: " + (text or "zurück zum automatischen Vorschlag"))
        return h._json({"ok": True, "liste": nebenfiguren_liste()})
    if url.path == "/api/bild_hinzufuegen":
        # Ort- oder Figurenbild nachtraeglich in einen fertigen Plan aufnehmen (ohne die Prompts neu zu planen);
        # danach "Aenderungen pruefen lassen", damit Maestro das Bild als Referenz bekommt
        pfad = Path(str(body.get("pfad") or ""))
        rolle = body.get("rolle") or "scene"
        label = planer.eine_zeile(body.get("label") or pfad.stem)
        if not pfad.is_file():
            return h._json({"fehler": f"Bild nicht gefunden: {pfad}"}, 400)
        if rolle not in ("scene", "character"):
            return h._json({"fehler": "Rolle muss scene oder character sein"}, 400)
        if not AKTUELL.get("prompts"):
            return h._json({"fehler": "Kein Projekt mit Plan geöffnet."}, 409)
        bilder = AKTUELL.setdefault("bilder", [])
        vorhanden = next((b for b in bilder if str(b.get("pfad")) == str(pfad)), None)
        eintrag = vorhanden or {"pfad": str(pfad)}
        eintrag.update(rolle=rolle, label=label, steckbrief=planer.eine_zeile(body.get("steckbrief") or eintrag.get("steckbrief") or ""))
        if not vorhanden:
            bilder.append(eintrag)
        planer.projekt_speichern(AKTUELL)
        # v1.19.0: auch in die gespeicherten Formulareingaben (Besetzung), sonst fehlt das Bild bei einem neuen Plan
        if AKTUELL.get("name"):
            ein = planer.eingaben_laden(AKTUELL["name"])
            if isinstance(ein, dict):
                bes = ein.setdefault("besetzung", {})
                alt = bes.get(str(pfad)) or {}
                bes[str(pfad)] = {**alt, "label": label, "rolle": rolle, "steckbrief": eintrag["steckbrief"],
                                  "beschreibung": alt.get("beschreibung", "")}
                planer.eingaben_speichern(AKTUELL["name"], ein)
        protokoll.eintragen(AKTUELL, "info", f"Bild nachträglich aufgenommen: {label} ({'Ort' if rolle == 'scene' else 'Figur'})",
                            steckbrief=eintrag["steckbrief"])
        return h._json({"ok": True, "bilder": [{k: b.get(k) for k in ("label", "rolle", "pfad")} for b in bilder]})
    if url.path == "/api/besetzung_aktualisieren":
        # Steckbrief/Mikro auch ins geoeffnete Projekt (wichtig fuer den Nachdreh ohne neuen Plan)
        neu = {str(b.get("pfad")): b for b in body.get("bilder") or [] if isinstance(b, dict)}
        geaendert = []
        for b in AKTUELL.get("bilder") or []:
            n = neu.get(str(b.get("pfad")))
            if not n:
                continue
            for feld in ("steckbrief", "mikro"):
                if feld not in n:
                    continue
                wert_neu = planer.eine_zeile(n.get(feld))
                if feld == "mikro" and wert_neu not in ("", "kein", "hand", "staender"):
                    continue
                if wert_neu != planer.eine_zeile(b.get(feld)):
                    b[feld] = wert_neu
                    geaendert.append(f"{b.get('label')}: {feld}")
        if geaendert and AKTUELL.get("name"):
            planer.projekt_speichern(AKTUELL)
            protokoll.eintragen(AKTUELL, "info", "Besetzung aktualisiert: " + ", ".join(geaendert))
        return h._json({"ok": True, "geaendert": geaendert})
    if url.path == "/api/steckbrief_antwort":
        try:
            erg = steckbrief.antwort_lesen(body.get("text", ""))
        except ValueError as e:
            return h._json({"fehler": str(e)}, 400)
        return h._json({**erg, "hinweise": steckbrief.pruefen_text(erg["look"])})
    if url.path == "/api/bild_zeigen":
        import galerie
        p = Path(body.get("pfad", ""))
        if p.suffix.lower() not in steckbrief.BILD_ENDUNGEN or not p.is_file():
            return h._json({"fehler": "Bild nicht gefunden."}, 404)
        galerie.im_explorer_zeigen(p)
        return h._json({"ok": True})
    if url.path == "/api/briefing_vorschlag":
        ziel = body.get("ziel") or "ollama"
        try:
            if ziel == "ollama":
                erg = briefing.mit_ollama(ollama(), body)
                protokoll.eintragen({"name": body.get("name")}, "plan", "Briefing-Vorschlag von Ollama", briefing=erg["briefing"])
                return h._json(erg)
            return h._json(briefing.auftrag(body, ziel))
        except ValueError as e:
            return h._json({"fehler": str(e)}, 400)
    if url.path == "/api/briefing_antwort":
        try:
            return h._json(briefing.antwort_lesen(body.get("text", "")))
        except ValueError as e:
            return h._json({"fehler": str(e)}, 400)
    if url.path == "/api/drehbuch_umschreiben":
        text = (body.get("text") or "").strip()
        if len(text) < 10:
            return h._json({"fehler": "Bitte zuerst einen Text (Geschichte, Notizen oder Drehbuch) ins Feld schreiben."}, 400)
        if not ollama().erreichbar():
            return h._json({"fehler": "Ollama läuft nicht. Bitte Ollama starten."}, 400)
        try:
            return h._json(drehbuch.umschreiben(ollama(), text, body.get("namen") or [],
                                                   float(body.get("dauer") or 30), bool(body.get("erfinden"))))
        except (OllamaFehler, ValueError) as e:
            return h._json({"fehler": str(e)}, 500)
    if url.path == "/api/plan":
        if body.get("art") == "kurzfilm":
            try:
                dauer = float(body.get("dauer") or 0)
            except ValueError:
                dauer = 0
            if not 5 <= dauer <= 300:
                return h._json({"fehler": "Laenge bitte zwischen 5 und 300 Sekunden angeben."}, 400)
            if not (body.get("briefing") or "").strip() and not (body.get("szenen") or "").strip():
                return h._json({"fehler": "Bitte Story oder Szenen beschreiben."}, 400)
            body["dauer"] = dauer
            body.setdefault("name", "Kurzfilm")
        else:
            if not body.get("song"):
                return h._json({"fehler": "Bitte einen Song auswaehlen."}, 400)
            body["art"] = "musikvideo"
            body.setdefault("name", Path(body["song"]).stem)
        body.setdefault("bilder", [])
        ok = im_hintergrund("plan", plan_erstellen, body)
        return h._json({"ok": ok} if ok else {"fehler": "Es laeuft schon eine Aufgabe."}, 200 if ok else 409)
    if url.path == "/api/konzept_uebernehmen":
        if AKTUELL.get("status") != "konzept_wartet" and not AKTUELL.get("konzept"):
            return h._json({"fehler": "Kein Konzept vorhanden."}, 400)
        ok = im_hintergrund("prompts", prompts_schreiben, body.get("konzept"))
        return h._json({"ok": ok} if ok else {"fehler": "Es laeuft schon eine Aufgabe."}, 200 if ok else 409)
    if url.path == "/api/song_analyse":
        ok = im_hintergrund("analyse", song_analysieren, body.get("song", ""), body.get("liedtext", ""),
                            body.get("style", ""), body.get("gesang", ""))
        return h._json({"ok": ok} if ok else {"fehler": "Es laeuft schon eine Aufgabe."}, 200 if ok else 409)
    if url.path == "/api/song_abschnitte":
        return h._json(SONG_ANALYSE.get(body.get("song", "")) or {"abschnitte": []})
    if url.path == "/api/test_pruefen":
        ok = im_hintergrund("test", testlauf_vorbereiten, int(body.get("clip") or 1), bool(body.get("kurz")),
                            str(body.get("aufloesung") or ""), body.get("self_refiner"), body.get("seed"))
        return h._json({"ok": ok} if ok else {"fehler": "Es laeuft schon eine Aufgabe."}, 200 if ok else 409)
    if url.path == "/api/test_starten":
        try:
            testlauf_starten(str(body.get("prepared_id") or ""))
        except MaestroFehler as e:
            return h._json({"fehler": str(e)}, 500)
        return h._json(testlauf_status())
    if url.path == "/api/test_status":
        try:
            return h._json(testlauf_status())
        except MaestroFehler as e:
            return h._json({"fehler": str(e)}, 500)
    if url.path == "/api/claude_antwort":
        if AKTUELL.get("status") != "claude_wartet" and not AKTUELL.get("claude_auftrag"):
            return h._json({"fehler": "Es gibt keinen offenen Claude-Auftrag. Bitte zuerst „Plan erstellen“ mit Claude."}, 400)
        try:
            claude_bruecke.antwort_lesen(body.get("text", ""))
        except ValueError as e:
            return h._json({"fehler": str(e)}, 400)
        ok = im_hintergrund("prompts", claude_uebernehmen, body.get("text", ""))
        return h._json({"ok": ok} if ok else {"fehler": "Es laeuft schon eine Aufgabe."}, 200 if ok else 409)
    if url.path == "/api/konzept_neu":
        ok = im_hintergrund("konzept", konzept_neu)
        return h._json({"ok": ok} if ok else {"fehler": "Es laeuft schon eine Aufgabe."}, 200 if ok else 409)
    if url.path == "/api/pruefen":
        if isinstance(body.get("self_refiner"), bool):
            AKTUELL["self_refiner"] = body["self_refiner"]     # nachtraeglich ein-/ausschalten, ohne neu zu planen
        ok = im_hintergrund("pruefen", erneut_pruefen, body.get("clips", []))
        return h._json({"ok": ok} if ok else {"fehler": "Es laeuft schon eine Aufgabe."}, 200 if ok else 409)
    if url.path == "/api/abbrechen":   # v1.27.1
        if body.get("bestaetigt") is not True:
            return h._json({"fehler": "Abbrechen nur nach Bestätigung."}, 400)
        import render as _render
        try:
            return h._json({"ok": True, "maestro": _render.abbrechen(AKTUELL)})
        except MaestroFehler as e:
            return h._json({"fehler": str(e)}, 400)
    if url.path == "/api/rendern":
        if body.get("bestaetigt") is not True:
            return h._json({"fehler": "Rendern nur nach ausdruecklicher Freigabe."}, 400)
        ok = im_hintergrund("rendern", rendern, str(body.get("prepared_id") or ""))
        return h._json({"ok": ok} if ok else {"fehler": "Es laeuft schon eine Aufgabe."}, 200 if ok else 409)
    if url.path == "/api/darsteller_speichern":
        try:
            return h._json(planer.darsteller_speichern(body))
        except ValueError as e:
            return h._json({"fehler": str(e)}, 400)
    if url.path == "/api/darsteller_loeschen":
        return h._json(planer.darsteller_loeschen(body.get("name", "")))
    if url.path == "/api/prompt_fix":
        def uebersetzen(text: str) -> str:
            o = ollama()
            if not o.erreichbar():
                raise OllamaFehler("Ollama läuft nicht")
            d = o.json_chat("You are a precise German-to-English translator for video prompts.",
                            "Translate every German part into natural English. Keep everything else exactly: "
                            "English text, [Shot N] markers, times, names, and placeholders like \u27e6D0\u27e7 "
                            "unchanged and in place.\n\n" + text,
                            {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
                            temperatur=0.1, max_ausgabe=2000)
            return (d.get("text") or "").strip()
        erg = promptcheck.korrigieren(body.get("prompt", ""), body.get("regeln") or None, uebersetzen,
                                      planer.namen(AKTUELL))
        erg["warnungen"] = promptcheck.pruefen(erg["prompt"], float(body.get("dauer") or 10),
                                               AKTUELL.get("format", ""), planer.namen(AKTUELL), steckbrief.steckbriefe(AKTUELL), **steckbrief.pruef_extras(AKTUELL))
        return h._json(erg)
    if url.path == "/api/prompt_check":
        return h._json(promptcheck.pruefen(body.get("prompt", ""), float(body.get("dauer") or 10),
                                           AKTUELL.get("format", ""), planer.namen(AKTUELL), steckbrief.steckbriefe(AKTUELL), **steckbrief.pruef_extras(AKTUELL)))
    if url.path == "/api/eingaben_speichern":
        daten = body.get("daten") or {}
        return h._json({"ok": True, "name": planer.eingaben_speichern(body.get("name") or daten.get("name", ""), daten)})
    if url.path == "/api/eingaben_laden":
        name = body.get("name", "")
        return h._json({"eingaben": planer.eingaben_laden(name), "projekt": planer.projekt_laden(name)})
    if url.path == "/api/projekt_laden":
        p = planer.projekt_laden(body.get("name", ""))
        if not p:
            return h._json({"fehler": "Projekt nicht gefunden."}, 404)
        AKTUELL.clear()
        AKTUELL.update(p)
        return h._json(oeffentliches_projekt())
    return NICHT
