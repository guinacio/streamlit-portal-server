# Streamlit Portal

A Streamlit portal that puts a login in front of any local web app: Streamlit, Gradio, Marimo or anything else on a port.

![The launcher with eight app cards](docs/screenshots/apps.png)

You run one command. The portal finds the web apps on your machine, and you choose who may open each one. The apps need no changes.

- Users, groups and a page that shows each person only their apps.
- HTTP and WebSocket traffic goes through the portal. Access is checked on every request and connection.
- A warning when an app can be reached around the login, with the exact command that fixes it.
- Health for every app, with the last 24 hours.
- An activity log of sign-ins, failed sign-ins, app opens and admin changes.

It is made for one person or a small team with several apps on one machine. It needs Python and nothing else: no Docker, no domain, no separate proxy.

## Start

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```
git clone https://github.com/guinacio/streamlit-portal-server
cd streamlit-portal-server
uv run streamlit-portal
```

1. The terminal prints an address and a setup code. Open the address on the same computer.
2. Enter the code and create the first administrator. There is no default account.
3. The portal then opens on the network at port 8500. Your system may ask whether to allow this.
4. Under **Manage apps**, add the apps it found, and choose who may open them.

People open the portal at `http://<your address>:8500`. The terminal shows the address.

## Close the way around the login

A login only helps if it is the only way in. Start your apps so that they listen on this machine only:

| App | How |
|---|---|
| Streamlit | `streamlit run app.py --server.address 127.0.0.1` |
| Gradio | `demo.launch(server_name="127.0.0.1")` |
| Marimo | `marimo run notebook.py --host 127.0.0.1 --no-token` |

If an app listens on the whole network, the portal marks it and shows the fix. It cannot close another program's port for you.

![Manage apps, with health rows and a warning about an exposed app](docs/screenshots/manage.png)

## How it works

```
Browser
  |
Gate (FastAPI), the only part that listens on the network
  |-- setup, sign-in, password and sign-out pages
  |-- checks the session and access, then passes HTTP and WebSocket on
  |
  |--> Portal pages (Streamlit)   127.0.0.1, private port
  |--> Your apps                  127.0.0.1:8501, 127.0.0.1:7860, ...
```

Each app gets its own public port, from 9101 to 9120. Open these and 8500 in your firewall. An app keeps its port, and `/app/<name>` on the portal always leads to it.

With a domain, you can use names instead of ports. Set `base_domain = "portal.example"` and point `portal.example` and `*.portal.example` at the machine. Apps are then at `<name>.portal.example`, all on one port.

## Settings

Session length, the limit for "slow" and how long activity is kept are on the Settings page. The rest is in `portal.toml` in the data folder. The Settings page shows where that is.

| Name | Default | Meaning |
|---|---|---|
| `port` | `8500` | Port of the portal |
| `listen` | `0.0.0.0` | Address to listen on |
| `first_app_port`, `app_port_count` | `9101`, `20` | Ports for apps |
| `base_domain` | empty | Use names instead of ports |
| `hostnames` | empty | Extra names for this machine, separated by commas |
| `tls_cert`, `tls_key` | empty | Certificate and key files, for HTTPS |
| `scan_ports` | `2000-9999` | Where to look for apps |

Each one also works as an environment variable, such as `STREAMLIT_PORTAL_PORT`. The data folder is set with `--data-dir`.

Lost the administrator password? Run `uv run streamlit-portal reset-password <username>` on the machine.

## Security

What the portal protects: your apps, from people on the network who have not signed in, and from people who are signed in but not in the right group.

- Passwords are stored with Argon2id. Session tokens are random and only their hash is stored.
- The session cookie is HttpOnly and never reaches an app.
- Requests from another web address are refused, including from one app to another.
- Headers that claim who the visitor is are removed and written again by the gate.
- Administrators enter a port, never an address. The gate only connects to this machine.
- Wrong passwords lead to growing delays. Nobody is locked out for good.
- When someone loses access, their open apps close within a few seconds.
- If the database cannot be read, every request is refused.

What it does not protect:

- **Without HTTPS, passwords cross the network unencrypted.** Set a certificate if you do not trust the network.
- Anyone who can run programs on the machine can reach the apps directly.
- With ports, all apps share one host name, so cookies that an app's own scripts can read are visible to the other apps. Use `base_domain` if your apps do not trust each other.
- There is no second factor and no single sign-on.

The code has tests for each of these defences. It has not been audited by anyone.

## When to use something else

- [Authentik](https://goauthentik.io/) or [Authelia](https://www.authelia.com/), if you need single sign-on or a second factor.
- [OpenRun](https://github.com/openrundev/openrun), if you want to deploy apps from git.
- [Posit Connect](https://posit.co/products/enterprise/connect/), if you want a commercial product that hosts the apps.

The gate is written in Python. It suits a small team, not heavy traffic.
<!-- overhead -->

## Work on it

```
uv sync --group frameworks
uv run pytest                 # everything, needs Edge, Chrome or Playwright's Chromium
uv run pytest -m "not e2e"    # without a browser
uv run mypy
uv run ruff check
uv run python tests/demo.py demo-data    # the portal with sample people and apps
```

The code is in `src/streamlit_portal`: `core` holds the rules and storage, `gate` the proxy, `watch` the background checks and `ui` the pages. The last three use `core` and never each other.

The screenshots come from `tests/demo.py`. The people, apps and history in it are made up, and the network warning is simulated.

Version 1 worked differently and its data cannot be imported.

## Licence

MIT. The bundled font is [Selawik](https://github.com/microsoft/Selawik), under the SIL Open Font License.
