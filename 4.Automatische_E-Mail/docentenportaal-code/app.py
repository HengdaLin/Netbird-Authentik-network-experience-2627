import ipaddress
import os
import smtplib
import sqlite3
from datetime import datetime, timedelta
from email.message import EmailMessage
from functools import wraps

import requests
import urllib3
from authlib.integrations.flask_client import OAuth
from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, render_template, request, session, url_for

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "dev-secret-key")

AUTHENTIK_URL = os.getenv("AUTHENTIK_URL").rstrip("/")
AUTHENTIK_SLUG = os.getenv("AUTHENTIK_SLUG")
AUTHENTIK_API_TOKEN = os.getenv("AUTHENTIK_API_TOKEN")
NETBIRD_URL = os.getenv("NETBIRD_URL").rstrip("/")
NETBIRD_API_TOKEN = os.getenv("NETBIRD_API_TOKEN")
TERRAFORM_WEBHOOK_URL = os.getenv("TERRAFORM_WEBHOOK_URL", "").strip()
DB_PATH = "/opt/portal/portal.db"

oauth = OAuth(app)
oauth.register(
    name="authentik",
    client_id=os.getenv("AUTHENTIK_CLIENT_ID"),
    client_secret=os.getenv("AUTHENTIK_CLIENT_SECRET"),
    server_metadata_url=f"{AUTHENTIK_URL}/application/o/{AUTHENTIK_SLUG}/.well-known/openid-configuration",
    client_kwargs={
        "scope": "openid email profile",
        "verify": False,
        "token_endpoint_auth_method": "client_secret_post",
    },
)


def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_email TEXT NOT NULL,
                vlans TEXT,
                manual_ips TEXT,
                vm_ip TEXT,
                vm_username TEXT,
                netbird_key_id TEXT,
                expires_at TEXT,
                status TEXT DEFAULT 'active',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


init_db()


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def send_email(to_email, subject, body, command=None):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.getenv("SMTP_FROM", "portaal@test.lab")
    msg["To"] = to_email
    msg.set_content(body)  # platte-tekst fallback

    if command:
        html_body = (
            "<pre style='font-family:inherit;white-space:pre-wrap;'>"
            + body.replace("\n", "<br>")
            + "</pre>"
            + "<p><b>Commando:</b></p>"
            + f"<pre style='background:#f4f4f4;padding:8px;border-radius:4px;'>{command}</pre>"
        )
        msg.add_alternative(html_body, subtype="html")

    host = os.getenv("SMTP_HOST", "127.0.0.1")
    port = int(os.getenv("SMTP_PORT", 1025))
    user = os.getenv("SMTP_USER", "")
    password = os.getenv("SMTP_PASS", "")

    with smtplib.SMTP(host, port, timeout=5) as server:
        if user and password:
            server.starttls()
            server.login(user, password)
        server.send_message(msg)


def get_authentik_users_and_groups():
    headers = {"Authorization": f"Bearer {AUTHENTIK_API_TOKEN}"}
    u_resp = requests.get(f"{AUTHENTIK_URL}/api/v3/core/users/?page_size=200", headers=headers, verify=False, timeout=10)
    u_resp.raise_for_status()
    g_resp = requests.get(f"{AUTHENTIK_URL}/api/v3/core/groups/?page_size=200", headers=headers, verify=False, timeout=10)
    g_resp.raise_for_status()

    users = [u for u in u_resp.json().get("results", []) if u.get("email") and u.get("is_active")]
    groups = g_resp.json().get("results", [])
    return users, groups


def get_netbird_vlan_groups():
    headers = {"Authorization": f"Token {NETBIRD_API_TOKEN}"}
    resp = requests.get(f"{NETBIRD_URL}/api/groups", headers=headers, verify=False, timeout=10)
    resp.raise_for_status()
    return [g for g in resp.json() if g["name"].startswith("VLAN_")]


def create_netbird_setup_key(user_name, group_ids, expires_in_seconds):
    headers = {
        "Authorization": f"Token {NETBIRD_API_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "name": f"key-{user_name}",
        "type": "one-off",
        "expires_in": max(3600, int(expires_in_seconds)),
        "auto_groups": group_ids,
        "usage_limit": 1,
    }
    resp = requests.post(f"{NETBIRD_URL}/api/setup-keys", json=payload, headers=headers, verify=False, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    return data["key"], data.get("id", "")


def revoke_netbird_key(key_id):
    if not key_id:
        return
    headers = {"Authorization": f"Token {NETBIRD_API_TOKEN}"}
    requests.delete(f"{NETBIRD_URL}/api/setup-keys/{key_id}", headers=headers, verify=False, timeout=10)


def cleanup_expired_access():
    now_str = datetime.now().strftime("%Y-%m-%d")
    revoked_count = 0
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, netbird_key_id FROM assignments WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at < ?",
            (now_str,),
        ).fetchall()
        for row in rows:
            try:
                revoke_netbird_key(row["netbird_key_id"])
            except Exception:
                pass
            conn.execute("UPDATE assignments SET status = 'expired' WHERE id = ?", (row["id"],))
            revoked_count += 1
    return revoked_count


def get_active_vm_ips():
    """Haalt alle momenteel actieve VM IP's op uit SQLite zodat ze niet dubbel worden uitgedeeld."""
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT vm_ip FROM assignments WHERE status = 'active' AND vm_ip IS NOT NULL"
        ).fetchall()
    return {r[0].split("/")[0] for r in rows if r[0]}


def allocate_vm_ips(start_ip_str, end_ip_str, excluded_ips, count):
    """Berekent vrije IP's binnen [start, end] minus excluded_ips en actieve VM-IP's."""
    start_ip = ipaddress.IPv4Address(start_ip_str)
    end_ip = ipaddress.IPv4Address(end_ip_str)
    if start_ip > end_ip:
        raise ValueError("Start IP moet kleiner of gelijk zijn aan Eind IP.")

    blocked = {ip.split("/")[0].strip() for ip in excluded_ips if ip.strip()}
    blocked.update(get_active_vm_ips())

    available = []
    current = int(start_ip)
    end_int = int(end_ip)
    while current <= end_int and len(available) < count:
        ip_str = str(ipaddress.IPv4Address(current))
        if ip_str not in blocked:
            available.append(ip_str)
        current += 1

    if len(available) < count:
        raise ValueError(
            f"Te weinig vrije IP's in range {start_ip_str} - {end_ip_str} "
            f"(nodig: {count}, beschikbaar: {len(available)})."
        )
    return available


@app.route("/login")
def login():
    redirect_uri = url_for("auth_callback", _external=True)
    return oauth.authentik.authorize_redirect(redirect_uri)


@app.route("/auth/callback")
def auth_callback():
    token = oauth.authentik.authorize_access_token()
    session["user"] = token.get("userinfo")
    return redirect(url_for("index"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/revoke/<int:assignment_id>", methods=["POST"])
@login_required
def revoke_assignment(assignment_id):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT netbird_key_id FROM assignments WHERE id = ?", (assignment_id,)).fetchone()
        if row:
            try:
                revoke_netbird_key(row["netbird_key_id"])
            except Exception:
                pass
            conn.execute("UPDATE assignments SET status = 'revoked' WHERE id = ?", (assignment_id,))
    return redirect(url_for("index"))


@app.route("/cleanup-expired", methods=["POST"])
@login_required
def trigger_cleanup():
    cleanup_expired_access()
    return redirect(url_for("index"))


@app.route("/", methods=["GET", "POST"])
@login_required
def index():
    message = None
    error = None

    cleanup_expired_access()

    try:
        users, auth_groups = get_authentik_users_and_groups()
        vlan_groups = get_netbird_vlan_groups()
    except Exception as e:
        users, auth_groups, vlan_groups = [], [], []
        error = f"Kon gegevens niet ophalen uit Authentik/NetBird: {e}"

    vlan_map = {g["id"]: g["name"] for g in vlan_groups}
    default_expiry = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")

    if request.method == "POST":
        selected_emails = request.form.getlist("users")
        enable_netbird = "enable_netbird" in request.form
        enable_vm = "enable_vm" in request.form
        selected_vlans = request.form.getlist("vlan_groups")
        manual_ips = [ip.strip() for ip in request.form.getlist("manual_ips") if ip.strip()]
        excluded_ips = [ip.strip() for ip in request.form.getlist("excluded_ips") if ip.strip()]
        expiry_date_str = request.form.get("expiry_date", default_expiry).strip()

        # Vervaldatum valideren
        try:
            expiry_dt = datetime.strptime(expiry_date_str, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            expires_in_seconds = int((expiry_dt - datetime.now()).total_seconds())
            if expires_in_seconds <= 0:
                error = "De vervaldatum moet in de toekomst liggen."
        except ValueError:
            error = "Ongeldige vervaldatum."
            expires_in_seconds = 604800

        # Specifieke IP's per student berekenen als Terraform aan staat
        student_vm_map = {}
        start_ip_str = ""
        end_ip_str = ""
        if not error and not selected_emails:
            error = "Selecteer minstens één user."
        elif not error and enable_vm:
            try:
                start_ip_str = ".".join(request.form.get(f"ip_start_{i}", "").strip() for i in range(1, 5))
                end_ip_str = ".".join(request.form.get(f"ip_end_{i}", "").strip() for i in range(1, 5))
                allocated = allocate_vm_ips(start_ip_str, end_ip_str, excluded_ips, len(selected_emails))
                student_vm_map = dict(zip(selected_emails, allocated))
            except Exception as e:
                error = f"Ongeldige IP-range: {e}"

        if not error:
            successes = []
            errors = []
            selected_vlan_names = [vlan_map.get(vid, vid) for vid in selected_vlans]
            vlans_text = ", ".join(selected_vlan_names) if selected_vlan_names else "Geen (enkel specifieke VM/IP)"
            ips_text = ", ".join(manual_ips) if manual_ips else "Geen"

            # 1. NetBird Setup Keys + Opslaan in DB + Mail 1
            if enable_netbird:
                if not selected_vlans and not manual_ips and not enable_vm:
                    errors.append("NetBird overgeslagen: kies minstens één VLAN, manueel IP of VM.")
                else:
                    for email in selected_emails:
                        user_name = email.split("@")[0]
                        assigned_vm_ip = student_vm_map.get(email)
                        try:
                            key, key_id = create_netbird_setup_key(user_name, selected_vlans, expires_in_seconds)
                            successes.append(f"NetBird key aangemaakt voor {email}")
                        except Exception as e:
                            errors.append(f"NetBird API fout voor {email}: {e}")
                            continue

                        with sqlite3.connect(DB_PATH) as conn:
                            conn.execute(
                                """
                                INSERT INTO assignments (student_email, vlans, manual_ips, vm_ip, netbird_key_id, expires_at, status)
                                VALUES (?, ?, ?, ?, ?, ?, 'active')
                                """,
                                (
                                    email,
                                    vlans_text,
                                    ips_text,
                                    f"{assigned_vm_ip}/32" if assigned_vm_ip else None,
                                    key_id,
                                    expiry_date_str,
                                ),
                            )

                        vm_note = (
                            f"\n- Jouw eigen VM IP: {assigned_vm_ip} (login volgt zodra Terraform klaar is)"
                            if assigned_vm_ip
                            else ""
                        )
                        body = (
                            f"Hallo {user_name},\n\n"
                            f"Je NetBird-toegang voor het labo is klaargezet.\n\n"
                            f"Overzicht van jouw toegang:\n"
                            f"- Netwerk(en) / VLAN: {vlans_text}\n"
                            f"- Specifieke IP-adressen: {ips_text}{vm_note}\n"
                            f"- Geldig tot en met: {expiry_date_str}\n\n"
                            f"Na {expiry_date_str} vervalt je toegang automatisch.\n"
                            f"Succes!"
                        )
                        command = f"netbird up --setup-key {key} --management-url https://netbird.test.lab"
                        try:
                            send_email(email, "Jouw NetBird toegang voor het labo", body, command=command)
                            successes.append(f"Mail verstuurd naar {email}")
                        except Exception as e:
                            errors.append(f"Mail niet verstuurd naar {email} (SMTP-fout): {e}")

            # 2. Terraform aanvraag versturen (met exact IP per student + range/excludes)
            if enable_vm:
                if not enable_netbird:
                    # Ook zonder NetBird de toegewezen VM-IP's bijhouden in de database
                    with sqlite3.connect(DB_PATH) as conn:
                        for email, assigned_vm_ip in student_vm_map.items():
                            conn.execute(
                                """
                                INSERT INTO assignments (student_email, vlans, manual_ips, vm_ip, expires_at, status)
                                VALUES (?, ?, ?, ?, ?, 'active')
                                """,
                                (email, vlans_text, ips_text, f"{assigned_vm_ip}/32", expiry_date_str),
                            )

                tf_payload = {
                    "requested_by": session["user"].get("email"),
                    "expires_at": expiry_date_str,
                    "isolate_per_student": True,
                    "ip_range": {
                        "start": start_ip_str,
                        "end": end_ip_str,
                        "excluded": excluded_ips,
                    },
                    "student_vms": [
                        {"email": email, "ip": ip} for email, ip in student_vm_map.items()
                    ],
                    "vm_specs": {
                        "os_template": request.form.get("os_template", "debian-12"),
                        "cores": int(request.form.get("cores", 2)),
                        "ram_mb": int(request.form.get("ram", 2048)),
                        "disk_gb": int(request.form.get("disk", 20)),
                        "vlan_group_ids": selected_vlans,
                        "vlan_names": selected_vlan_names,
                        "manual_ips": manual_ips,
                    },
                    "callback_url": url_for("terraform_callback", _external=True),
                }
                if TERRAFORM_WEBHOOK_URL:
                    try:
                        requests.post(TERRAFORM_WEBHOOK_URL, json=tf_payload, verify=False, timeout=10)
                        successes.append("VM-aanvraag verstuurd naar Terraform-team.")
                    except Exception as e:
                        errors.append(f"Fout bij versturen naar Terraform: {e}")
                else:
                    assigned_summary = ", ".join(f"{e.split('@')[0]}={ip}" for e, ip in student_vm_map.items())
                    errors.append(f"Terraform webhook URL is nog leeg in .env (gereserveerde VM-IP's: {assigned_summary}).")

            if successes:
                message = " | ".join(successes)
            if errors:
                error = " | ".join(errors)

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        assignments = conn.execute(
            "SELECT * FROM assignments ORDER BY id DESC LIMIT 50"
        ).fetchall()

    return render_template(
        "index.html",
        user=session["user"],
        users=users,
        auth_groups=auth_groups,
        vlan_groups=vlan_groups,
        assignments=assignments,
        default_expiry=default_expiry,
        message=message,
        error=error,
    )


@app.route("/api/terraform-callback", methods=["POST"])
def terraform_callback():
    data = request.get_json(silent=True) or {}
    vms = data.get("vms", [])
    sent = []

    for vm in vms:
        email = vm.get("email")
        ip = vm.get("ip")
        username = vm.get("username", "student")
        password = vm.get("password")
        if email and ip:
            with sqlite3.connect(DB_PATH) as conn:
                conn.execute(
                    """
                    UPDATE assignments
                    SET vm_ip = ?, vm_username = ?
                    WHERE id = (
                        SELECT id FROM assignments
                        WHERE student_email = ? AND status = 'active'
                        ORDER BY id DESC LIMIT 1
                    )
                    """,
                    (f"{ip}/32", username, email),
                )

            body = (
                f"Hallo,\n\n"
                f"Je persoonlijke virtuele machine voor het labo is klaar!\n"
                f"Je hebt exclusief toegang tot jouw eigen VM:\n\n"
                f"IP-adres: {ip}\n"
                f"Gebruikersnaam: {username}\n"
                f"Wachtwoord: {password}\n\n"
                f"Zorg dat je eerst verbonden bent met NetBird."
            )
            command = f"ssh {username}@{ip}"
            send_email(email, "Je labo VM is klaar!", body, command=command)
            sent.append(email)

    return jsonify({"status": "ok", "emails_sent": sent}), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)