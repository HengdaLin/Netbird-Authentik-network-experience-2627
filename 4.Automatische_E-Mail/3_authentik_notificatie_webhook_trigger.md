# Technische Documentatie: Authentik Notification Webhook als Trigger

## 1. Doel en Overzicht
Dit document beschrijft hoe **Authentik** een HTTP-webhook kan afvuren zodra een
groepslidmaatschap wijzigt (student toegevoegd/verwijderd uit een groep), zodat
een extern orchestratiesysteem (vb. n8n) hierop kan reageren. Dit is de trigger
die de automatisatie van NetBird-toegang en VM-aanmaak in gang zet.

Getest met een tijdelijke **webhook.site**-URL; in productie wordt deze
vervangen door het echte orchestrator-endpoint, beveiligd met een bearer-token
(zie §5).

---

## 2. Notification Transport aanmaken
**Events → Notification Transports → Create**

* **Name:** `test-webhook-netbird` *(productie: eigen naam, bv. `orchestrator-webhook`)*
* **Mode:** `Webhook (generic)`
* **Webhook URL:** `https://webhook.site/<eigen-uuid>` ⏳ *(tijdelijk; vervangen door productie-endpoint)*
* **Webhook Certificate Authority:** leeg (standaard CA-bundel)
* **Webhook Body Mapping:** zie §4 hieronder

---

## 3. Notification Rule aanmaken
**Events → Notification Rules → Create**

* **Name:** `test-groepswijziging`
* **Transports:** `test-webhook-netbird`
* **Severity:** `Notice`
* **Group:** leeg
* **Send notification to event user:** **Aan**

> **Valkuil #1:** als *Group* leeg blijft **en** "Send notification to event
> user" uit staat, toont Authentik de rule zelf als **Enabled: No** — ze vuurt
> dan nooit. Minstens één van beide moet aan staan.

### 3.1 Policy Binding (verplicht!)
Een Notification Rule vuurt **niet** zonder gekoppelde policy, ook niet als
hij op "Enabled: Yes" staat. Onder het uitklapbare rij-item staat
**"Policy / Group / User Bindings"**.

**Create or bind... → Create Policy → Event Matcher Policy**

* **Name:** `match-alles-test`
* **Query/Action/Client IP/App:** allemaal **leeg laten** → matcht op elk
  event-type (bevestigd door Authentik's eigen hint-tekst: *"When left empty,
  all action types will be matched"*)
* Binding-instellingen: standaardwaarden (Enabled aan, Negate Result uit,
  Order 0, Timeout 30, Failure Result "Don't Pass")

> **Valkuil #2:** zonder deze binding vuurt de rule nooit, ongeacht de
> Enabled-status. Beide valkuils moeten tegelijk opgelost zijn.

### Verificatie
Een gebruiker toevoegen/verwijderen uit een groep (Directory → Users →
*gebruiker* → Groups) genereert nu een POST-request op de webhook-URL,
bevestigd op webhook.site.

---

## 4. Webhook Body Mapping (payload verrijken)
De standaard webhook-body van Authentik bevat enkel een ruwe Python-dict-string
en de gegevens van de **persoon die de actie uitvoerde** (de docent/admin) —
niet de student die aan de groep werd toegevoegd. Een custom mapping maakt de
payload bruikbaar.

**Customization → Property Mappings → New Property Mapping → Webhook Mapping**

* **Mapping Name:** `netbird-vm-webhook-enriched`
* **Expression:**
```python
event = notification.event
return {
    "severity": notification.severity,
    "action": event.action,
    "group_name": event.context.get("model", {}).get("name"),
    "group_pk": event.context.get("model", {}).get("pk"),
    "http_path": event.context.get("http_request", {}).get("path"),
    "performed_by": event.user.get("username") if event.user else None,
}
```

Koppel deze mapping aan de transport bij **Webhook Body Mapping** en sla op.

### Voorbeeld van resulterende payload
```json
{
  "severity": "notice",
  "action": "model_updated",
  "group_name": "netbird-klas2CO",
  "group_pk": "b7d84d3b-73e7-46a9-a2e1-a8c9a92acf25",
  "http_path": "/api/v3/core/groups/b7d84d3b-.../add_user/",
  "performed_by": "adminHengda"
}
```
Op basis van `http_path` (eindigend op `/add_user/` of `/remove_user/`) is te
onderscheiden of een student toegevoegd of verwijderd werd.

---

## 5. Student-gegevens ophalen via de Authentik API (bevestigd werkend ✅)
De webhook zelf bevat niet welke student gewijzigd werd (zie beperking
hierboven in de eerdere versie van dit document). Dit wordt opgelost met twee
opeenvolgende API-calls, bij ontvangst van de webhook:

**Stap 1 — ledenlijst van de groep ophalen:**
```bash
curl -H "Authorization: Bearer <API_TOKEN>" \
  "https://authentik.test.lab/api/v3/core/groups/<group_pk>/?include_users=true"
```
Geeft `users_obj` (pk + username per lid) en de groep-`attributes`
(netbird/vm-instellingen, IP-range, VLAN, enz.).

**Stap 2 — details + e-mailadres van de nieuwe/verwijderde student ophalen:**
```bash
curl -H "Authorization: Bearer <API_TOKEN>" \
  "https://authentik.test.lab/api/v3/core/users/<user_pk>/"
```
Geeft o.a. `email`, `username`, en `groups_obj` (met attributen).

**Geteste respons (user pk 17, testgebruiker-H):**
```json
{
  "pk": 17,
  "username": "testgebruiker-H",
  "email": "hengda.lin+testgebruiker@student.vives.be",
  "groups_obj": [
    {"pk": "b7d84d3b-...", "name": "netbird-klas2CO", "attributes": {"netbird": {...}}}
  ]
}
```

De orchestrator combineert dit met de vorige bekende ledenlijst (stap 1) om te
bepalen wie nieuw is, en gebruikt dan stap 2 om de mail te personaliseren.

> **Opmerking (Windows/PowerShell):** gebruik
> `(Invoke-WebRequest ...).Content | ConvertFrom-Json | ConvertTo-Json`
> om de volledige, nette JSON-respons te zien in plaats van de afgekapte
> standaardweergave van `Invoke-WebRequest`.

---

## 6. Volgende stappen ⏳
* Orchestrator moet voor elke nieuwe/verwijderde pk uit stap 1 een losse
  `/users/<pk>/`-call doen voor het e-mailadres (zie §5, stap 2) —
  bevestigd werkend, geen serializer-aanpassing nodig.
* Serializer/API-call uitbreiden zodat `users_obj` ook het e-mailadres bevat
  (momenteel enkel `pk` + `username`), nodig om de mail te kunnen versturen.
* Productie-webhook-URL + bearer-token via **Webhook Header Mapping**
  (`return {"Authorization": "Bearer <token>"}`).
* JSON-contract afstemmen met het Terraform-team voor VM-aanvragen.

---

## 7. Orchestrator-prototype (bevestigd werkend end-to-end ✅)
Een minimale Flask-ontvanger (`orchestrator/webhook_listener.py`) draait
rechtstreeks op de Authentik-VM en combineert alle bovenstaande stappen.

### Setup op de Authentik-VM
```bash
apt install python3.13-venv   # indien nog niet aanwezig
mkdir -p ~/orchestrator && cd ~/orchestrator
python3 -m venv venv && source venv/bin/activate
pip install flask requests
export AUTHENTIK_API_TOKEN="<token>"
export AUTHENTIK_URL="http://localhost:9000"   # zie Valkuil #4
python webhook_listener.py
```

### Valkuil #3 — firewall blokkeert de interne webhook-poort
`ufw` op de Authentik-VM liet enkel 22/443 door. De Authentik-container kon
daardoor `http://10.50.0.10:5000/webhook` (het testscript op de VM-host) niet
bereiken, ook al draaien beide op dezelfde machine. Opgelost met:
```bash
ufw allow 5000/tcp
```
⏳ *Voor productie: beperken tot het Docker-bridge-subnet i.p.v. "Anywhere".*

### Valkuil #4 — TLS-certificaatfout bij API-calls vanuit het script
Het script liep tegen `SSLCertVerificationError` aan bij het aanspreken van
`https://authentik.test.lab` (de interne Caddy-CA wordt niet vertrouwd door
het systeem). Opgelost door, omdat het script op dezelfde VM draait, de
**interne HTTP-poort van Authentik zelf** te gebruiken in plaats van de
publieke HTTPS-naam:
```
AUTHENTIK_URL=http://localhost:9000
```

### Geteste resultaten
```
LID VERWIJDERD uit netbird-klas2CO: pk=17 username=testgebruiker-H
NIEUW LID in netbird-klas2CO: pk=17 username=testgebruiker-H
  email=hengda.lin+testgebruiker@student.vives.be
```




### Robuustheid (opgelost ✅)
`get_group_members()` geeft nu `None` terug bij een 404 (groep bestaat niet —
bv. omdat het event over iets anders ging dan een groep, zoals een
config-wijziging of een `secret_view`-event). De `webhook()`-functie negeert
zulke events netjes met een `200`-response in plaats van te crashen op een
`500`. Geteste, foutloze afhandeling van alle drie de gevallen:
* een niet-groep-event (bv. `secret_view`, transport-configwijziging) → genegeerd
* `remove_user` → `LID VERWIJDERD` gelogd
* `add_user` → `NIEUW LID` + e-mailadres gelogd




---

## 8. E-mailverzending (in uitvoering ⏳)

### Scope-verduidelijking
De **docent** verstuurt de effectieve mails naar studenten zelf via een
mailmerge-achtig systeem (niet door deze orchestrator). Mailverzending vanuit
dit prototype dient dus enkel om de **orchestrator-logica te demonstreren/
testen** (PoC), niet als het uiteindelijke productiekanaal.

### Mailserver-keuze
* **VIVES/Microsoft 365-account:** geprobeerd, maar **geblokkeerd** — het
  account heeft MFA (Microsoft Authenticator) actief staan, en VIVES laat
  geen basis-SMTP-authenticatie (enkel wachtwoord) toe op zulke accounts.
  Een app-wachtwoord instellen is als student niet mogelijk (vereist
  IT-tenant-instelling). ❌ *Niet bruikbaar voor dit prototype.*
* **Gekozen aanpak:** een **Gmail-testaccount** met een **App Password**
  (via 2FA + `myaccount.google.com/apppasswords`), enkel voor demo-doeleinden.
  ⏳ *Nog op te zetten/testen.*

### Testscript (`test_smtp.py`) ⏳
```python
import smtplib
import ssl
from email.message import EmailMessage

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = "<test-account>@gmail.com"
SMTP_PASSWORD = "xxxx xxxx xxxx xxxx"   # Gmail App Password

msg = EmailMessage()
msg["Subject"] = "Testmail orchestrator"
msg["From"] = SMTP_USER
msg["To"] = "hengda.lin+testgebruiker@student.vives.be"
msg.set_content("Dit is een testmail vanuit het orchestrator-prototype.")

context = ssl.create_default_context()
with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
    server.starttls(context=context)
    server.login(SMTP_USER, SMTP_PASSWORD)
    server.send_message(msg)

print("Verzonden!")
```

### Geplande mail-inhoud (eerste iteratie) ⏳
Voor nu enkel een **melding met dummy-tekst** (geen echte NetBird setup-key)
om de verzending zelf te testen, los van de NetBird API-integratie. Een
latere iteratie voegt de echte, unieke NetBird setup-key + groep-attributen
(IP-range/VLAN) toe aan de mailinhoud.

### Volgende stappen ⏳
1. Gmail-testaccount + App Password aanmaken
2. `test_smtp.py` draaien, bevestigen dat mail aankomt
3. Mail-logica integreren in `webhook_listener.py` (bij `NIEUW LID`-events)
4. Pas daarna: echte NetBird setup-key-generatie via de NetBird API toevoegen