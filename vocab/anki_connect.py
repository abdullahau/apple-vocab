"""Push cards straight into Anki desktop through the AnkiConnect add-on
(https://ankiweb.net/shared/info/2055492159), then sync to AnkiWeb so the
iPhone picks them up.

Notes are matched on the Key field: new words are added, changed ones updated,
review history is never touched. Works alongside the .apkg export: both use
the same note type, deck and Key.
"""

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request

from .cards import DECK_NAME, FIELDS, MODEL, build_cards, card_fields, full_css

URL = "http://127.0.0.1:8765"
MODEL_NAME = MODEL.name


class AnkiUnavailable(RuntimeError):
    pass


def invoke(action: str, **params):
    req = json.dumps({"action": action, "version": 6, "params": params}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, req), timeout=120) as r:
            resp = json.load(r)
    except (urllib.error.URLError, ConnectionError, TimeoutError) as ex:
        raise AnkiUnavailable(f"AnkiConnect not reachable at {URL} ({ex})") from ex
    if resp.get("error"):
        raise RuntimeError(f"AnkiConnect {action}: {resp['error']}")
    return resp["result"]


def is_up() -> bool:
    try:
        invoke("version")
        return True
    except AnkiUnavailable:
        return False


def anki_process_running() -> bool:
    r = subprocess.run(["pgrep", "-x", "Anki"], capture_output=True)
    return r.returncode == 0


def ensure_running(wait: float = 90, quit_on_failure: bool = False) -> bool:
    """Start Anki in the background if needed. Returns True if we launched it."""
    if is_up():
        return False
    subprocess.run(["open", "-g", "-a", "Anki"], check=False)
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(2)
        if is_up():
            time.sleep(3)  # let the profile finish loading
            return True
    if quit_on_failure:  # don't leave an Anki window behind that we opened
        subprocess.run(["osascript", "-e", 'quit app "Anki"'], check=False)
    raise AnkiUnavailable(
        "Anki started but AnkiConnect didn't answer. Install it: Anki → Tools → Add-ons → "
        "Get Add-ons… → code 2055492159, then restart Anki."
    )


def _templates():
    return [{"Name": t["name"], "Front": t["qfmt"], "Back": t["afmt"]} for t in MODEL.templates]


def ensure_model_and_deck() -> None:
    if MODEL_NAME not in invoke("modelNames"):
        invoke("createModel", modelName=MODEL_NAME, inOrderFields=FIELDS, css=full_css(), cardTemplates=_templates())
    else:
        have = invoke("modelFieldNames", modelName=MODEL_NAME)
        for f in FIELDS:
            if f not in have:
                invoke("modelFieldAdd", modelName=MODEL_NAME, fieldName=f, index=len(have))
                have.append(f)
        invoke("updateModelTemplates", model={"name": MODEL_NAME, "templates": {
            t["Name"]: {"Front": t["Front"], "Back": t["Back"]} for t in _templates()}})
        invoke("updateModelStyling", model={"name": MODEL_NAME, "css": full_css()})
    invoke("createDeck", deck=DECK_NAME)  # no-op if it exists


def push(reverse: bool = True, log=print, report_missing: bool = True) -> dict:
    ensure_model_and_deck()
    cards, missing = build_cards(log)

    existing: dict[str, tuple[int, dict]] = {}
    ids = invoke("findNotes", query=f'"note:{MODEL_NAME}"')
    for i in range(0, len(ids), 500):
        for n in invoke("notesInfo", notes=ids[i : i + 500]):
            key = n["fields"]["Key"]["value"]
            existing[key] = (n["noteId"], {k: v["value"] for k, v in n["fields"].items()})

    to_add, updates = [], []
    for c in cards:
        fields = dict(zip(FIELDS, card_fields(c, reverse)))
        if c.key in existing:
            nid, cur = existing[c.key]
            if any(cur.get(k) != v for k, v in fields.items()):
                updates.append({"action": "updateNoteFields", "params": {"note": {"id": nid, "fields": fields}}})
        else:
            to_add.append({"deckName": DECK_NAME, "modelName": MODEL_NAME, "fields": fields,
                           "tags": c.tags, "options": {"allowDuplicate": False}})

    added = 0
    for i in range(0, len(to_add), 200):
        res = invoke("addNotes", notes=to_add[i : i + 200])
        added += sum(1 for r in res if r)
    for i in range(0, len(updates), 200):
        invoke("multi", actions=updates[i : i + 200])

    log(f"Anki: {added} added · {len(updates)} updated · {len(cards) - added - len(updates)} unchanged")
    if missing and report_missing:
        log(f"Not in Apple's dictionary (left out, {len(missing)}): {'; '.join(missing)}")
    return {"added": added, "updated": len(updates), "missing": missing}


def sync(log=print) -> None:
    try:
        invoke("sync")
        log("Anki: synced to AnkiWeb")
    except RuntimeError as ex:
        hint = ("an Anki editor/browser window is open; Anki syncs when you close it"
                if "Close editors" in str(ex) else "log in once via Anki → Sync")
        log(f"Anki: AnkiWeb sync skipped ({hint}). Cards are in Anki either way.")


def quit_anki() -> None:
    try:
        invoke("guiExitAnki")
    except (AnkiUnavailable, RuntimeError):
        pass
