# Technische Documentatie: VM & NetBird Docentenportaal

Het **VM & NetBird Portaal** is een gecentraliseerde webapplicatie (Flask/Python) waarmee docenten geautomatiseerd NetBird-netwerktoegang en geïsoleerde virtuele machines (via Terraform) kunnen toewijzen aan studenten. Het systeem integreert met Authentik voor Single Sign-On (OIDC) en gebruikersbeheer, met de NetBird API voor tijdgebonden Setup Keys, met SQLite voor lokale status- en IP-tracking, en met SMTP/Mailpit voor automatische e-mailnotificaties.

---

## 1. Systeemarchitectuur & Netwerkomgeving

De omgeving draait op een Proxmox VE-host en bestaat uit de volgende componenten:

| Component | Type | ID | IP-adres | Domeinnaam / Poort | Functie |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Docentenportaal** | LXC Container | 501 | `10.50.50.10` | `http://10.50.50.10:5000` | Flask-webapplicatie, SQLite DB, IP-allocatie |
| **Mailpit (SMTP)** | Service op CT 501 | 501 | `127.0.0.1` / `10.50.50.10` | SMTP `:1025` / Web UI `:8025` | Lokale mailserver voor test-notificaties |
| **Authentik** | VM | 101 | `10.50.0.10` | `https://authentik.test.lab` | Identity Provider (OIDC) & User/Group API |
| **NetBird** | VM | 102 | `10.50.0.11` | `https://netbird.test.lab` | VPN Management, VLAN-groepen & Setup Keys |

### Lokale Naamresolutie (`/etc/hosts`)

Omdat de interne `.test.lab`-domeinen niet via een publieke DNS-server worden opgelost, zijn ze statisch vastgelegd in `/etc/hosts` op container `501`. Deze regels staan bewust **onder** het `# --- END PVE ---`-blok zodat Proxmox ze niet overschrijft bij een herstart:

```text
# --- END PVE ---
10.50.0.10 authentik.test.lab
10.50.0.11 netbird.test.lab
```

---

## 2. Authenticatie & Beveiliging (Authentik)

De toegang tot het portaal is beveiligd via **OpenID Connect (OIDC)** met Authlib:

* **Provider:** `Provider for VM & Netbird Portal` (Confidential Client, slug: `vm-netbird-portal`)
* **Redirect URI:** `http://10.50.50.10:5000/auth/callback` (Mode: `Strict`, Type: `Authorization`)
* **Token Authenticatie:** In `app.py` wordt expliciet `"token_endpoint_auth_method": "client_secret_post"` geforceerd om `invalid_client`-fouten bij het ophalen van het OAuth-token te voorkomen
* **Toegangscontrole (RBAC):** Via een Policy Binding op de Authentik-applicatie hebben uitsluitend leden van de groep **`teachers`** toegang tot het portaal. Andere accounts (zoals studenten of niet-geautoriseerde admins) krijgen een *Permission Denied*-melding
* **API-koppeling:** Het portaal gebruikt een Authentik Bearer Token (`AUTHENTIK_API_TOKEN`) om actieve gebruikers (`/api/v3/core/users/`) en groepen (`/api/v3/core/groups/`) op te halen

---

## 3. Bestandsstructuur & Configuratie

Alle applicatiebestanden bevinden zich in `/opt/portal/` op container `501`:

```text
/opt/portal/
├── .env                  # Omgevingsvariabelen, API-tokens en SMTP-instellingen
├── app.py                # Flask backend, API-integraties, IP-allocatie & SQLite-logica
├── portal.db             # SQLite-database (automatisch aangemaakt bij start)
├── templates/
│   └── index.html        # Frontend UI (HTML, CSS, Vanilla JS)
└── venv/                 # Python 3.11 Virtual Environment
```

### Omgevingsvariabelen (`/opt/portal/.env`)

```env
FLASK_SECRET_KEY=<WILLEKEURIGE_HEX_SLEUTEL>

# Authentik OIDC & API
AUTHENTIK_URL=https://authentik.test.lab
AUTHENTIK_SLUG=vm-netbird-portal
AUTHENTIK_CLIENT_ID=<CLIENT_ID>
AUTHENTIK_CLIENT_SECRET=<CLIENT_SECRET>
AUTHENTIK_API_TOKEN=<BEARER_TOKEN>

# NetBird API
NETBIRD_URL=https://netbird.test.lab
NETBIRD_API_TOKEN=<NETBIRD_PERSONAL_ACCESS_TOKEN>

# Terraform Webhook (optioneel voor lokale tests)
TERRAFORM_WEBHOOK_URL=

# SMTP (Gmail, bevestigd werkend end-to-end ✅ — zie §8)
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=<gmail-adres>
SMTP_PASS=<gmail-app-password>   # 2FA verplicht op het Google-account
SMTP_FROM=<gmail-adres>

# Alternatief voor lokale tests zonder echte mail (Mailpit):
# SMTP_HOST=127.0.0.1
# SMTP_PORT=1025
# SMTP_USER=
# SMTP_PASS=
# SMTP_FROM=portaal@test.lab

```

---

## 4. Database-schema (`portal.db`)

De SQLite-database houdt alle toegewezen NetBird-sleutels, VLAN's, specifieke VM-IP's en vervaldata bij in de tabel `assignments`:

| Kolom | Type | Beschrijving |
| :--- | :--- | :--- |
| `id` | `INTEGER (PK)` | Unieke identificatie van de toewijzing |
| `student_email` | `TEXT` | E-mailadres van de student |
| `vlans` | `TEXT` | Komma-gescheiden lijst van toegewezen VLAN-namen |
| `manual_ips` | `TEXT` | Extra handmatig toegevoegde `/32`-IP's of subnets |
| `vm_ip` | `TEXT` | Uniek toegewezen IP-adres van de eigen Terraform-VM (`/32`) |
| `vm_username` | `TEXT` | Gebruikersnaam voor SSH op de VM (ingevuld via callback) |
| `netbird_key_id` | `TEXT` | NetBird Setup Key ID (gebruikt voor intrekken/opruimen) |
| `expires_at` | `TEXT` | Vervaldatum (`YYYY-MM-DD`) |
| `status` | `TEXT` | Huidige status: `active`, `expired` of `revoked` |
| `created_at` | `TEXT` | Tijdstip van aanmaak (`CURRENT_TIMESTAMP`) |

---

## 5. Kernfunctionaliteiten & API-flows

### A. User- & VLAN-selectie

* **User-filtering:** Realtime zoekbalk op naam/e-mail gecombineerd met een dropdown-filter op Authentik-groep en knoppen voor *Selecteer zichtbare* / *Deselecteer zichtbare*
* **Multi-VLAN & Manuele IP's:** Docenten kunnen meerdere NetBird-groepen (gefilterd op prefix `VLAN_`) selecteren én via een `+ Add`-knop losse IP-adressen toevoegen (automatisch aangevuld met `/32` als er geen subnetmasker is opgegeven)

### B. Tijdgebonden NetBird-toegang & Cleanup

* Bij elke aanvraag wordt een **vervaldatum** gekozen. De backend berekent de resterende geldigheidsduur in seconden (`expires_in`) en stuurt dit mee naar `POST /api/setup-keys` (type: `one-off`, `usage_limit: 1`)
* **Automatisch & handmatig intrekken:** Bij het laden van het dashboard (of via `POST /cleanup-expired`) controleert `cleanup_expired_access()` alle rijen waarvoor `expires_at < vandaag`. De bijbehorende Setup Key wordt verwijderd via `DELETE /api/setup-keys/{id}` en de status wordt op `expired` gezet. Individuele toewijzingen kunnen direct worden ingetrokken via `POST /revoke/<id>`

### C. Terraform IP-allocatie & Webhook-integratie

Wanneer **VM's aanvragen via Terraform** is aangevinkt:

1. De docent specificeert OS/Type (o.a. Debian 12, Ubuntu 24.04, LXC, Proxmox VE, Windows Server), CPU, RAM (stappen van 512 MB), Disk (stappen van 5 GB), een **IP-range** (`Start IP` t/m `Eind IP` via 2×4 octet-velden) en optionele **Exclude IP's**.
2. De functie `allocate_vm_ips()` berekent het eerstvolgende vrije IP per student door zowel de `excluded_ips` als alle reeds actieve `vm_ip`-adressen uit `portal.db` over te slaan.
3. Het portaal stuurt een `POST`-verzoek naar `TERRAFORM_WEBHOOK_URL` met de volgende JSON-structuur:

```json
{
  "requested_by": "docent@student.vives.be",
  "expires_at": "2026-12-10",
  "isolate_per_student": true,
  "ip_range": {
    "start": "10.50.20.100",
    "end": "10.50.20.150",
    "excluded": ["10.50.20.105"]
  },
  "student_vms": [
    {"email": "student1@student.vives.be", "ip": "10.50.20.100"}
  ],
  "vm_specs": {
    "os_template": "debian-12",
    "cores": 2,
    "ram_mb": 2048,
    "disk_gb": 20,
    "vlan_group_ids": ["<NETBIRD_GROUP_ID>"],
    "vlan_names": ["VLAN_20"],
    "manual_ips": ["10.50.21.23/32"]
  },
  "callback_url": "http://10.50.50.10:5000/api/terraform-callback"
}
```

4. **Terraform Callback (`POST /api/terraform-callback`):** Zodra Terraform de VM's heeft uitgerold, stuurt het een lijst met `vms` (`email`, `ip`, `username`, `password`) terug naar het portaal. Het portaal werkt het record in `portal.db` bij en verstuurt een tweede e-mail naar de student met de SSH-inloggegevens.

---

## 6. Beheer & Opstarten

### Verbinding via SSH

Root-login via SSH is ingeschakeld (`PermitRootLogin yes` in `/etc/ssh/sshd_config`).

```bash
ssh root@10.50.50.10
```

### Applicatie & Mailpit starten

```bash
# Mailpit starten op de achtergrond (SMTP :1025, Web UI :8025)
mailpit &

# Eventuele oude Flask-instantie stoppen
pkill -f "python app.py"

# Portaal starten vanuit de virtual environment
cd /opt/portal
source venv/bin/activate
python app.py
```

---

## 7. Veelvoorkomende Fouten & Oplossingen

| Foutmelding | Oorzaak | Oplossing |
| :--- | :--- | :--- |
| `NameResolutionError: authentik.test.lab` | Container 501 kent de lokale domeinnamen niet | Voeg `10.50.0.10 authentik.test.lab` en `10.50.0.11 netbird.test.lab` toe onder `# --- END PVE ---` in `/etc/hosts`. |
| `OAuthError: invalid_client` | Verkeerde `AUTHENTIK_CLIENT_SECRET` of verkeerde auth-methode | Controleer de secret in `.env` tegenover Authentik, herstart `app.py` volledig en zorg dat `token_endpoint_auth_method: client_secret_post` is ingesteld. |
| `Permission denied` in Authentik | Ingelogde gebruiker is geen lid van de `teachers`-groep | Log in met een docentenaccount of voeg de gebruiker in Authentik toe aan de groep `teachers`. |
| `[Errno 111] Connection refused` bij mailen | Mailpit draait niet op poort `1025` | Start Mailpit op container 501 met `mailpit &` en controleer de inbox op `http://10.50.50.10:8025`. |


## 8. Mailbeveiliging: Microsoft Safe Links mitigatie ✅

### 8.1 Probleem
VIVES gebruikt Microsoft Defender for Office 365 (Safe Links/ATP). Dit herschrijft
automatisch elke URL in een binnenkomende e-mail naar een
`eur01.safelinks.protection.outlook.com/?url=...`-redirect — ook wanneer die URL
als platte tekst in een `netbird up`-commando staat (niet enkel bij een klikbare
`<a href>`-link). Hierdoor werd het gekopieerde commando onbruikbaar:

```
netbird up --setup-key ... --management-url https://eur01.safelinks.protection.outlook.com/?url=...
```

### 8.2 Oorzaak
De mails werden verstuurd als platte tekst (`EmailMessage.set_content()`). Safe
Links herschrijft actief elke herkenbare URL in de body, ongeacht opmaak.

### 8.3 Oplossing
`send_email()` in `app.py` (docentenportaal) bouwt nu ook een HTML-variant van de
mail op (`multipart/alternative`), waarbij het commando in een `<pre>`-blok staat
in plaats van als losse tekst:

```python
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
    ...
```

Dit werkt volgens hetzelfde principe als een Discord-codeblok (` ``` `): de inhoud
wordt niet als een klikbare link/embed behandeld, enkel als geformatteerde tekst.

> ⚠️ Dit is een mitigatie, geen garantie. Outlook/Defender-gedrag kan per
> tenant-configuratie verschillen. Als Safe Links ooit toch ook `<pre>`-inhoud
> zou gaan herschrijven, is de enige echt waterdichte oplossing een link naar
> een eigen pagina (bv. het docentenportaal zelf) i.p.v. het commando in de mail.

### 8.4 Bugfix: ontbrekende `https://`
Bij het herschrijven kwam ook aan het licht dat de NetBird-commando's in
`app.py` nog `http://netbird.test.lab` gebruikten (zonder "s"). NetBird's CLI
vereist een schema in `--management-url`; zonder schema of met het verkeerde
schema faalt het commando met `invalid URI for request`. Gefixt naar
`https://netbird.test.lab`.

### 8.5 Testresultaten
| Test | Resultaat |
|---|---|
| Mail ontvangen in Outlook (extern/Gmail-afzender) | ✅ Afgeleverd, met verwachte "externe afzender"-waarschuwing |
| Commando in mail NIET herschreven door Safe Links | ✅ Bevestigd via screenshot — commando staat er letterlijk, geen `safelinks.protection.outlook.com`-redirect |
| Commando uitvoeren vanaf Windows-client | ✅ `Connected` |
| Juiste VLAN-resources zichtbaar in NetBird-client | ✅ VLAN_10, VLAN_20, VLAN_21 — alle 3 actief |

**Conclusie:** volledige flow (portaal → setup-key → mail → NetBird-client →
verbinding met juiste VLAN's) end-to-end geverifieerd zonder manuele tussenstap.
