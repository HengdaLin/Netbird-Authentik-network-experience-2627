import json
import logging
import os
from pathlib import Path

import requests
from flask import Flask, request, jsonify

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("orchestrator")

AUTHENTIK_URL = os.environ.get("AUTHENTIK_URL", "https://authentik.test.lab")
API_TOKEN = os.environ["AUTHENTIK_API_TOKEN"]  # verplicht, geen fallback
STATE_FILE = Path(os.environ.get("STATE_FILE", "group_state.json"))

HEADERS = {"Authorization": f"Bearer {API_TOKEN}"}

app = Flask(__name__)


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2))


def get_group_members(group_pk: str) -> dict[int, str] | None:
    """pk -> username voor alle huidige leden van de groep, of None als de
    groep niet bestaat (bv. het event ging over iets anders dan een groep)."""
    resp = requests.get(
        f"{AUTHENTIK_URL}/api/v3/core/groups/{group_pk}/",
        params={"include_users": "true"},
        headers=HEADERS,
        timeout=10,
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    return {u["pk"]: u["username"] for u in data.get("users_obj", [])}


def get_user_details(user_pk: int) -> dict:
    resp = requests.get(
        f"{AUTHENTIK_URL}/api/v3/core/users/{user_pk}/",
        headers=HEADERS,
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


@app.post("/webhook")
def webhook():
    payload = request.get_json(force=True, silent=True) or {}
    log.info("Webhook ontvangen: %s", payload)

    group_pk = payload.get("group_pk")
    group_name = payload.get("group_name")
    http_path = payload.get("http_path", "")

    if not group_pk:
        log.warning("Geen group_pk in payload, genegeerd (waarschijnlijk geen group-event).")
        return jsonify({"status": "ignored"}), 200

    action = "add_user" if http_path.endswith("/add_user/") else (
        "remove_user" if http_path.endswith("/remove_user/") else "unknown"
    )

    current_members = get_group_members(group_pk)
    if current_members is None:
        log.info("group_pk=%s bestaat niet als groep (waarschijnlijk een config-event), genegeerd.", group_pk)
        return jsonify({"status": "ignored", "reason": "not_a_group"}), 200
    state = load_state()
    previous_members = {int(k): v for k, v in state.get(group_pk, {}).items()}

    added = set(current_members) - set(previous_members)
    removed = set(previous_members) - set(current_members)

    for pk in added:
        details = get_user_details(pk)
        log.info(
            "NIEUW LID in %s: pk=%s username=%s email=%s",
            group_name, pk, details["username"], details["email"],
        )
        # TODO: hier komt straks de mail-logica (NetBird setup-key / VM-gegevens)

    for pk in removed:
        log.info(
            "LID VERWIJDERD uit %s: pk=%s username=%s",
            group_name, pk, previous_members[pk],
        )
        # TODO: hier komt straks eventuele offboarding-logica

    state[group_pk] = current_members
    save_state(state)

    return jsonify({"status": "ok", "action": action, "added": list(added), "removed": list(removed)})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)

    