<p align="center">
  <img src="app/web/static/img/favicon.svg" alt="" width="88">
</p>

<h1 align="center">ucc: UniFi Control Center</h1>

<p align="center">
  <b>Know which UniFi updates are safe before you install them.</b><br>
  Every console, application and device firmware in one place, each pending update marked GO or STOP.
</p>

<p align="center">
  <a href="https://github.com/sparkycz1/ucc/releases/latest"><img src="https://img.shields.io/github/v/release/sparkycz1/ucc?color=006fff" alt="Latest release"></a>
  <a href="https://github.com/sparkycz1/ucc/actions/workflows/ci.yml"><img src="https://github.com/sparkycz1/ucc/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/sparkycz1/ucc/actions/workflows/codeql.yml"><img src="https://github.com/sparkycz1/ucc/actions/workflows/codeql.yml/badge.svg" alt="CodeQL"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/sparkycz1/ucc"><img src="https://api.securityscorecards.dev/projects/github.com/sparkycz1/ucc/badge" alt="OpenSSF Scorecard"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-PolyForm%20Noncommercial-blue" alt="License"></a>
</p>

<p align="center">
  <a href="#quick-start"><b>Quick start</b></a> ·
  <a href="https://github.com/sparkycz1/ucc/wiki"><b>Documentation</b></a> ·
  <a href="https://github.com/sparkycz1/ucc/releases"><b>Releases</b></a>
</p>

![Dashboard: updates that can be installed, and those better left for later](docs/screenshots/dashboard.png)

## What it does

- **All your consoles together.** Add a UniFi Site Manager API key (a
  *Fabric*) and see UniFi OS, applications, sites and device firmware, with
  the version each can update to.
- **Releases rated by AI.** ucc reads the release notes, community.ui.com,
  Reddit and the web, and rates each version 1 (stable) to 5 (broken), with
  the problems found and links to the posts.
- **GO or STOP.** You choose the risk you accept. A bug counts only against
  consoles it can affect: a doorbell problem does not stop a console without
  doorbells.
- **Warnings.** A version you already run turns bad, or UniFi's own
  auto-update is about to install a risky one: you get an email or a webhook.
- **For a team.** Roles, access per Fabric, LDAP, OIDC, TOTP and passkeys,
  and a tamper-evident audit log. English and Czech.

ucc recommends, it never updates: Site Manager has no API for that. It talks
only to UniFi's cloud, so there is nothing to open or install on your sites.

| | |
|---|---|
| ![A Fabric's consoles and devices](docs/screenshots/fabric.png) | ![A rated release](docs/screenshots/release.png) |
| **Fabric**: every version and its verdict | **Release**: the rating, the problems, the sources |

## Quick start

You need Linux with Docker and Compose 2.23.1 or newer.

```bash
git clone https://github.com/sparkycz1/ucc.git
cd ucc
python3 scripts/setup.py
```

The script asks a few questions, creates the secrets and the first
administrator, and starts everything. Open `http://<host>:8080`, go to
**Fabrics → Add Fabric** and paste an API key from unifi.ui.com.

> [!WARNING]
> The app speaks plain HTTP. Put TLS in front of it: the bundled
> [Caddy](https://github.com/sparkycz1/ucc/wiki/Reverse-Proxy-Caddy), or your own
> [nginx](https://github.com/sparkycz1/ucc/wiki/Reverse-Proxy-Nginx) or
> [Traefik](https://github.com/sparkycz1/ucc/wiki/Reverse-Proxy-Traefik).

The defaults suit about 50 UniFi devices. For more, see
[Host Requirements](https://github.com/sparkycz1/ucc/wiki/Host-Requirements).
Update later with `./scripts/upgrade.sh`.

## Documentation

- [Installation](https://github.com/sparkycz1/ucc/wiki/Installation): setup by hand, every setting, backups, updating
- [UniFi Integration](https://github.com/sparkycz1/ucc/wiki/UniFi-Integration): sync, ratings, GO and STOP
- [Everything else](https://github.com/sparkycz1/ucc/wiki), including architecture and development

## Security, contributing, license

Report a vulnerability privately, see [SECURITY.md](.github/SECURITY.md).
Issues and pull requests are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md).
ucc is a fork of [debcontrol](https://github.com/sparkycz1/debcontrol), and
much of it was written with AI assistance.

[PolyForm Noncommercial 1.0.0](LICENSE): free for noncommercial use.
Commercial use needs a separate agreement.
