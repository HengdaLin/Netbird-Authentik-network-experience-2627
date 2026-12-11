# Self-hosted NetBird with Authentik SSO

A lab build of a **self-hosted [NetBird](https://netbird.io) VPN** that uses
**[Authentik](https://goauthentik.io)** for single sign-on. Users log in to NetBird
with their Authentik account, and their **Authentik groups flow into NetBird
automatically**, where they drive the network access rules.

Everything runs on two Debian 13 VMs with Docker Compose. There is no public DNS
and no Let's Encrypt: every name is private (`*.test.lab`) and both services use
their own private certificate authorities.

> **Status (December 2026):** SSO login works end to end (dashboard and `netbird`
> client). JWT group sync works: Authentik groups `teachers`, `students` and
> `admins` show up in NetBird automatically. See
> [Open items](9.Troubleshooting/2.Operations_and_Open_Items.md#open-items) for what is not finished yet.

**Two ways to use this repo:**

| You want to... | Start here |
|---|---|
| Build the whole lab from zero (Proxmox host, two empty VMs) | [Lab overview](0.Overview/1.Lab_Overview.md), then follow the folders in order |
| Add Authentik SSO / group sync to a NetBird and Authentik you **already run** | [8. Bestaande setup](8.Bestaande_Setup/0.Start_Here.md): short checklists, no reinstall |

---

## Architecture

```mermaid
flowchart LR
    subgraph clients["Client machines"]
        C1["netbird client<br/>(laptop, vm1, ...)"]
        B["Browser"]
    end

    subgraph akvm["Authentik VM · 10.50.0.10 · authentik.test.lab"]
        AC["Caddy :443<br/>tls internal (Caddy CA)"]
        AS["authentik server<br/>127.0.0.1:9000"]
        AW["authentik worker"]
        PG[("PostgreSQL 16")]
        AC --> AS
        AS --- PG
        AW --- PG
    end

    subgraph nbvm["NetBird VM · 10.50.0.11 · netbird.test.lab"]
        NC["Caddy :80/:443<br/>NetBird Lab CA cert"]
        NS["netbird-server<br/>mgmt + signal + relay<br/>STUN udp/3478"]
        ND["netbird-dashboard"]
        NC -->|"/api /oauth2 /relay gRPC"| NS
        NC -->|"everything else"| ND
    end

    B -->|HTTPS| NC
    B -->|"HTTPS (login page)"| AC
    C1 -->|"HTTPS / gRPC"| NC
    C1 -.->|"STUN udp/3478"| NS
    NS -->|"OIDC discovery, token, JWKS<br/>(must trust Caddy CA)"| AC
```

| | Authentik VM | NetBird VM |
|---|---|---|
| IP / FQDN | `10.50.0.10` / `authentik.test.lab` | `10.50.0.11` / `netbird.test.lab` |
| OS | Debian 13 (trixie) | Debian 13 (trixie) |
| Software | authentik **2026.8.5**, PostgreSQL 16, Caddy 2 | `netbirdio/netbird-server` + `netbirdio/dashboard` (latest), Caddy 2 |
| TLS | Caddy's built-in CA (`tls internal`) | Self-made "NetBird Lab CA" |
| Exposed | 22, 443 (ufw) | 80, 443, 3478/udp |
| Install dir | `/opt/authentik` | `/opt/netbird` |

## How a login works

```mermaid
sequenceDiagram
    autonumber
    participant U as User (browser / netbird client)
    participant N as NetBird server
    participant A as Authentik

    U->>N: Open dashboard or run "netbird up"
    N->>U: Redirect to Authentik (/application/o/authorize/)
    U->>A: Log in with Authentik username + password
    A->>U: Redirect to https://netbird.test.lab/oauth2/callback?code=...
    U->>N: Callback with authorization code
    N->>A: Exchange code for tokens (client_id + secret)
    A->>N: ID token incl. "groups": ["teachers"]
    N->>A: Fetch JWKS, verify token signature
    N->>N: Create/find user, sync JWT groups into auto_groups
    N->>U: Logged in; access policies apply per group
```

## Contents

Pages in Dutch were written during the build; the SSO / group-sync / offboarding
pages are in English.

| Folder | Page | What's in it |
|---|---|---|
| **0. Overview** | [Lab overview & prerequisites](0.Overview/1.Lab_Overview.md) | Hosts, names, certificates, ports, design decisions |
| **1. Proxmox & Tailscale** | [Install Proxmox](1.Proxmox&Tailscale_Install/1.Install_Proxmox.md) · [WiFi](1.Proxmox&Tailscale_Install/2.Proxmox_WIFI.md) · [Lid switch](1.Proxmox&Tailscale_Install/3.Proxmox_Lid_Switch.md) · [Tailscale](1.Proxmox&Tailscale_Install/4.Install_Tailscale.md) · [User access](1.Proxmox&Tailscale_Install/5_Proxmox_Gebruiker_Toegang.md) · [NAT network](1.Proxmox&Tailscale_Install/6.Proxmox_NAT_Netwerk.md) · [Root SSH](1.Proxmox&Tailscale_Install/7.Root_ssh_Toegang.md) | The host the lab VMs run on |
| **2. Authentik** | [VM aanmaken](2.Authentik/1.Authentik_VM_Aanmaken.md) · [**Installation**](2.Authentik/2.Authentik_Installeren.md) | Docker, Authentik, Caddy + internal CA, firewall, groups/users |
| **3. NetBird** | [VM aanmaken](3.Netbird/1.Netbird_VM_Aanmaken.md) · [**Installation**](3.Netbird/2.Netbird_Installeren.md) | Quickstart script, own CA, Caddy, making the server trust Authentik |
| **4. Automatische e-mail** | [Authentik config](4.Automatische_E-Mail/1_authentik_configuratie_voor_automatisatie.md) · [NetBird VLAN routing](4.Automatische_E-Mail/2_netbird_configuratie_voor_vlan_routing_en_automatisatie.md) | Groups, VLAN networks and automation prep |
| **5. SSO koppeling** | [OIDC SSO setup](5.SSO_Koppeling/1.OIDC_SSO_Setup.md) · [Enrolling clients](5.SSO_Koppeling/2.Clients_Enrollen.md) | Authentik provider + NetBird "Generic OIDC"; trusting the CA, `netbird up`, approval |
| **6. Groepen sync** | [JWT group sync](6.Groepen_Sync/1.JWT_Group_Sync.md) · [Roles & access policies](6.Groepen_Sync/2.Roles_and_Access_Policies.md) | Authentik groups → NetBird groups automatically; roles vs groups, policies, owner handover |
| **7. Offboarding** | [Offboarding a user](7.Offboarding/1.Offboarding.md) | Cutting someone's access on both sides, by hand or with a script |
| **8. Bestaande setup** | [Start here](8.Bestaande_Setup/0.Start_Here.md) · [Connect SSO](8.Bestaande_Setup/1.Connect_SSO.md) · [Enable group sync](8.Bestaande_Setup/2.Enable_Group_Sync.md) · [Verify & roll back](8.Bestaande_Setup/3.Verify_and_Rollback.md) | Same result on systems you already run |
| **9. Troubleshooting** | [Troubleshooting](9.Troubleshooting/1.Troubleshooting.md) · [Operations & open items](9.Troubleshooting/2.Operations_and_Open_Items.md) | Every error we hit; health checks, secret/CA rotation, timeline, to-do |

Config files used in the lab (secrets removed) are in [`config/`](config/), and
helper scripts are in [`scripts/`](scripts/).

## The most important lessons

If you only read one section, read this one. Each of these cost us real debugging time.

1. **Containers do not read the host's `/etc/hosts`.** Without a DNS server, the
   `netbird-server` container needs `extra_hosts: ["authentik.test.lab:10.50.0.10"]`,
   or it cannot reach the issuer even though the host can.
2. **Trust the Authentik CA *inside* the `netbird-server` container**, not only on
   the host. The image's `update-ca-certificates` does nothing, so we append the CA
   to the bundle in the entrypoint. Ship the **full chain** (root + intermediate).
3. **Use "Generic OIDC" in NetBird, not the Auth0 preset.** Auth0 mode fails with
   *"Client credentials requested"*.
4. **Authentik providers created through the API have empty `grant_types`**, so
   `/authorize` fails with `invalid_request`. Set `authorization_code` explicitly.
5. **NetBird's redirect URIs are `/oauth2/callback` and `/oauth2/logout/callback`**
   on the NetBird domain, not `/nb-auth` (that one belongs to NetBird's own
   embedded login).
6. **Group sync needs three things, and two of them fail silently:** a `groups` claim
   in the ID token, NetBird requesting the scope that releases it, and JWT group
   sync turned on with the same claim name.
7. **Groups sync at login only.** Testing always needs a full logout and login, and
   removing someone from a group takes effect at their *next* login. For
   offboarding that is too slow, so block the user in NetBird too
   ([offboarding](7.Offboarding/1.Offboarding.md)).
8. **An Authentik admin is a plain user in NetBird.** Roles never come from the token.
   Transfer NetBird ownership *before* you delete the original owner account.

## Repository layout

```
.
├── README.md                     ← you are here
├── 0.Overview/                   ← lab design and prerequisites
├── 1.Proxmox&Tailscale_Install/  ← host setup
├── 2.Authentik/  3.Netbird/      ← VM creation + installation
├── 4.Automatische_E-Mail/        ← automation prep (groups, VLAN routing)
├── 5.SSO_Koppeling/              ← OIDC SSO + client enrollment
├── 6.Groepen_Sync/               ← JWT group sync, roles and policies
├── 7.Offboarding/                ← removing a user's access
├── 8.Bestaande_Setup/            ← add SSO + group sync to systems you already run
├── 9.Troubleshooting/            ← errors, operations, open items
├── config/
│   ├── authentik/                ← compose override, Caddyfile, .env example, groups scope mapping
│   └── netbird/                  ← docker-compose.yml, Caddyfile, config/env examples
└── scripts/
    ├── make-netbird-ca.sh        ← private CA + server cert for netbird.test.lab
    ├── check-lab.sh              ← read-only health check for both VMs
    └── offboard-user.sh          ← disable a user in Authentik + block them in NetBird
```

## Secret policy

No secret values are in this repository. In the lab:

- Authentik secrets live in `/opt/authentik/.env` and `/opt/authentik/.credentials` (mode `600`).
- The NetBird OIDC client secret was typed by hand into the NetBird dashboard and
  is stored only in NetBird's encrypted database.
- Files ending in `.example` show the variable names only.
- Personal names and emails have been replaced by lab placeholders (`admin.test`,
  `teacher`, `student.test`, `owner@test.lab`).

## Credits

Built as a school network lab (2026–27) by a human operator working with two AI
agents (one per VM). Each agent kept its own change log, and they reviewed and
corrected each other's notes. This repository combines and reconciles both logs.
