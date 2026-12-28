import json
import logging
import os
import random
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

import requests
from dotenv import load_dotenv
from flask import Flask, request, jsonify

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("orchestrator")

AUTHENTIK_URL = os.environ.get("AUTHENTIK_URL", "https://authentik.test.lab")
API_TOKEN = os.environ["AUTHENTIK_API_TOKEN"]  # verplicht, geen fallback
STATE_FILE = Path(os.environ.get("STATE_FILE", "group_state.json"))

HEADERS = {"Authorization": f"Bearer {API_TOKEN}"}

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = os.environ["SMTP_USER"]
SMTP_PASSWORD = os.environ["SMTP_PASSWORD"]

TERRAFORM_WEBHOOK_URL = os.environ.get("TERRAFORM_WEBHOOK_URL", "")

app = Flask(__name__)


def send_mail(to_address: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = SMTP_USER
    msg["To"] = to_address
    msg.set_content(body)

    context = ssl.create_default_context()
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
        server.starttls(context=context)
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.send_message(msg)


def build_terraform_payload(student_email: str, group_name: str) -> dict:
    return {
        "requested_by": "orchestrator@test.lab",
        "isolate_per_student": True,
        "student_vms": [{"email": student_email}],
        "vm_specs": {
            "os_template": "debian-12",
            "cores": 2,
            "ram_mb": 2048,
            "disk_gb": 20,
            "vlan_names": [group_name],
        },
        "callback_url": "http://10.50.0.10:5000/api/terraform-callback",
    }


def send_to_terraform(payload: dict) -> dict:
    """Stuurt de VM-aanvraag door naar het Terraform-team. Er is momenteel
    nog geen echte ontvanger, dus bij een lege URL of een fout wordt een
    GEMOCKT antwoord teruggegeven zodat de rest van de flow (tweede mail
    met VM-gegevens) toch gedemonstreerd kan worden."""
    if TERRAFORM_WEBHOOK_URL:
        try:
            resp = requests.post(TERRAFORM_WEBHOOK_URL, json=payload, timeout=10)
            resp.raise_for_status()
            return resp.json()
        except Exception:
            log.exception("Terraform-webhook niet bereikbaar, val terug op mock-respons.")

    mock_ip = f"10.50.20.{random.randint(100, 200)}"
    log.info("GEMOCKT Terraform-antwoord gebruikt (geen echte koppeling actief).")
    return {
        "vms": [{
            "email": payload["student_vms"][0]["email"],
            "ip": mock_ip,
            "username": "student",
            "password": "ChangeMe123!",
        }]
    }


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
        try:
            send_mail(
                to_address=details["email"],
                subject="Jouw NetBird toegang voor het labo",
                body=f"Hallo {details['username']},\n\nJe bent toegevoegd aan groep '{group_name}'.\n\n(PoC: hier komt later de echte NetBird setup-key.)",
            )
            log.info("Mail verzonden naar %s", details["email"])
        except Exception:
            log.exception("Mail versturen mislukt voor %s", details["email"])

        terraform_payload = build_terraform_payload(details["email"], group_name)
        terraform_response = send_to_terraform(terraform_payload)

        for vm in terraform_response.get("vms", []):
            try:
                send_mail(
                    to_address=vm["email"],
                    subject="Jouw VM-inloggegevens",
                    body=(
                        f"Hallo {details['username']},\n\n"
                        f"Je VM is klaar.\n"
                        f"IP-adres: {vm['ip']}\n"
                        f"Gebruikersnaam: {vm['username']}\n"
                        f"Wachtwoord: {vm['password']}\n\n"
                        "(Demo: deze gegevens zijn GEMOCKT, er is nog geen "
                        "echte Terraform-koppeling actief.)"
                    ),
                )
                log.info("VM-mail verzonden naar %s", vm["email"])
            except Exception:
                log.exception("VM-mail versturen mislukt voor %s", vm["email"])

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