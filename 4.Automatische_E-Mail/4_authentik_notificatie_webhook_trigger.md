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
* Productie-webhook-URL + bearer-token via **Webhook Header Mapping**
  (`return {"Authorization": "Bearer <token>"}`).
* JSON-contract afstemmen met het Terraform-team voor VM-aanvragen
  (het docentenportaal heeft hiervoor al een eigen contract uitgewerkt,
  zie `3_docenten_portaal.md` §5.C — nog te bepalen of de orchestrator
  dit hergebruikt of dat beide systemen apart blijven).
* `ufw`-regel beperken tot het Docker-bridge-subnet i.p.v. "Anywhere"
  (zie Valkuil #3).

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

### Geteste resultaten (incl. mailverzending, 26/12)
```
LID VERWIJDERD uit netbird-klas2CO: pk=17 username=testgebruiker-H
NIEUW LID in netbird-klas2CO: pk=17 username=testgebruiker-H
  email=hengda.lin+testgebruiker@student.vives.be
```
```
NIEUW LID in netbird-klas2CO: pk=18 username=testgmail email=hengda.lin+testgmail@student.vives.be
Mail verzonden naar hengda.lin+testgmail@student.vives.be
POST /webhook HTTP/1.1" 200 —
```

```
Mail bevestigd toegekomen in de echte VIVES-inbox. Daarnaast bevestigd
robuust onder een niet-groep-event (`model_updated` op de user zelf,
`group_pk` gelijk aan de user-pk): correct genegeerd met `200`, geen crash.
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

## 8. E-mailverzending (bevestigd werkend end-to-end ✅)

### Gekozen aanpak
Een **Gmail-testaccount** met een **App Password**, via `python-dotenv`
(`.env`, genegeerd door git) ingeladen in zowel `test_smtp.py` als
`webhook_listener.py`.

### Integratie in `webhook_listener.py`
De `send_mail()`-functie wordt nu aangeroepen in de `add_user`-flow,
meteen na het ophalen van de nieuwe student z'n gegevens. Bevestigd
werkend: zie §7, "Geteste resultaten".

### Scope-verduidelijking (ongewijzigd)
De **docent** verstuurt de effectieve mails naar studenten zelf via
het docentenportaal (zie `3_docenten_portaal.md`). Deze orchestrator
blijft een apart PoC/demo-pad, niet het productiekanaal.

---

## 9. Gemockte Terraform-koppeling & tweede mail (VM-inloggegevens) ⏳

### Doel
Zonder dat het Terraform-team al een echt endpoint heeft opgeleverd, toont de
orchestrator toch de volledige verwachte flow: na de NetBird-toegangsmail volgt
ook automatisch een **tweede mail** met (voorlopig fictieve) VM-inloggegevens,
zodat het eindresultaat van de automatisatie zichtbaar is.

### Werking
`build_terraform_payload()` stelt een JSON-payload op volgens hetzelfde
contract als het docentenportaal (zie `3_docenten_portaal.md` §5.C):
`requested_by`, `isolate_per_student`, `student_vms`, `vm_specs`, `callback_url`.

`send_to_terraform()`:
* stuurt dit door naar `TERRAFORM_WEBHOOK_URL` **als** die is ingevuld in `.env`;
* valt anders (of bij een netwerkfout) terug op een **GEMOCKT antwoord**:
  een willekeurig IP in `10.50.20.x`, gebruikersnaam `student`, wachtwoord
  `ChangeMe123!`.

De tweede mail ("Jouw VM-inloggegevens") wordt op basis van dat antwoord
verstuurd, met expliciet **"(Demo: deze gegevens zijn GEMOCKT...)"** in de
mailtekst zelf, zodat er geen onduidelijkheid is dat dit nog geen echte
Terraform-uitrol is.

> ⏳ **Nog te doen:** zodra het Terraform-team een echt endpoint oplevert,
> `TERRAFORM_WEBHOOK_URL` invullen in `.env` — de code valt dan vanzelf terug
> van mock naar een echte `requests.post()`-aanroep, zonder verdere
> codewijziging. Of dit praktisch al mogelijk is hangt af van de
> netwerkbereikbaarheid tussen je prive-laptop en het schoolnetwerk — zie de
> kanttekening hieronder.

### Verwacht antwoordformaat & hoe aan te passen indien anders

De code verwacht op dit moment dat Terraform exact dit teruggeeft (ofwel
rechtstreeks als response op de `POST`, ofwel via de callback):

```json
{
  "vms": [
    {
      "email": "student1@student.vives.be",
      "ip": "10.50.20.134",
      "username": "student",
      "password": "ChangeMe123!"
    }
  ]
}
```

Dit wordt in `send_to_terraform()` zo verwerkt:
```python
for vm in terraform_response.get("vms", []):
    vm["email"]      # moet overeenkomen met een email uit student_vms in de payload
    vm["ip"]
    vm["username"]
    vm["password"]
```

**Als het Terraform-team een ander formaat teruggeeft**, pas je enkel dit
stukje aan — de rest van de flow (mail opstellen en versturen) blijft gelijk.
Twee veelvoorkomende varianten:

* **Andere key-namen** (bv. `ip_address` i.p.v. `ip`, `user` i.p.v. `username`):
  ```python
  for vm in terraform_response.get("vms", []):
      ip = vm.get("ip") or vm.get("ip_address")
      username = vm.get("username") or vm.get("user")
  ```

* **Geneste structuur** (bv. `{"result": {"instances": [...]}}` i.p.v. een
  platte `vms`-lijst op het hoogste niveau):
  ```python
  vms = terraform_response.get("result", {}).get("instances", [])
  ```

⏳ *Dit is nog hypothetisch — zodra het Terraform-team hun echte contract
doorgeeft, hier het effectieve formaat + de aangepaste parsing-code invullen.*

> ⚠️ **Netwerkkanttekening (nog niet getest):** deze PoC draait momenteel op
> je eigen laptop, **thuis, buiten het schoolnetwerk** — niet op het
> Proxmox-lab op school. Een echte Terraform-koppeling zou moeten draaien op
> een VM **binnen** het schoolnetwerk. Of `send_to_terraform()` in de praktijk
> een echte `TERRAFORM_WEBHOOK_URL` kan bereiken hangt dus af van hoe die twee
> netwerken (thuis-PoC vs. school-VM) met elkaar verbonden zijn (VPN, firewall,
> routing) — dit is **nog niet uitgetest** en een mogelijke bron van dezelfde
> soort firewall-/bereikbaarheidsproblemen als Valkuil #3 in §7.

