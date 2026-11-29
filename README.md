# Eneco Data

A [Home Assistant](https://www.home-assistant.io/) custom integration that
pulls your own Eneco daily district-heating usage and imports it into HA's long-term statistics, so it's selectable as a gas/heat
source on the Energy Dashboard.

Installable via [HACS](https://hacs.xyz/) as a custom repository.

## How it works

- **`custom_components/eneco_data/api.py`** — gets an idToken from the
  Mijn Eneco (NextAuth) session and fetches one month of daily usage per
  request from the usages API, from `FIRST_MONTH` up to the current month.
  When the session has expired it logs in again by itself (see below).
- **`custom_components/eneco_data/parser.py`** — pure parsing logic
  (usages JSON → daily GJ → running total). No network, no HA dependency.
- **`custom_components/eneco_data/coordinator.py`** — runs the fetch +
  parse steps once every 12 hours and pushes the running total of daily
  heat usage (GJ) into HA's recorder as an *external statistic*
  (`eneco_data:heat_gj_daily`). There's no separate entity to create by
  hand — the Energy Dashboard's gas/heat source picker lists external
  statistics directly.
- **`custom_components/eneco_data/config_flow.py`** — the UI setup flow
  (Settings → Devices & Services → Add Integration) and the reauth flow
  that fires when the integration can't log in any more.

The one entity the integration owns is a diagnostic "Last successful
import" timestamp sensor, so you can see at a glance whether the daily
run is actually working.

## Installing via HACS

1. In HACS, add this repository as a **custom repository** (category:
   Integration).
2. Install "Eneco Data" and restart Home Assistant.
3. Go to **Settings → Devices & Services → Add Integration**, search for
   "Eneco Data", and fill in the setup form (see below for where each
   value comes from).

## Getting the setup values

Eneco's idToken lives for an hour and its server-side refresh fails
(`/api/auth/session` then returns `error: "RefreshAccessTokenError"` with
the old token), so a pasted session cookie stops working within hours.
The integration therefore logs in to Mijn Eneco itself whenever the
session has expired: NextAuth sign-in → Okta authorize → Okta IDX
(e-mail + password) → callback. While Eneco's Okta session is still
alive this step is silent and no password is sent. If Eneco rejects the
password, the integration stops after one attempt (so your account isn't
locked) and asks you to re-authenticate.

You can still use a session token instead of e-mail and password, but you
will then have to re-authenticate every time it expires.

- **Customer ID** — your Mijn Eneco customer number.
- **Account number** — usually `1`. It's the number after `/accounts/` in
  the usages request Mijn Eneco makes
  (`…/customers/<customer ID>/accounts/<account number>/usages`); Eneco can
  move you to a new account after a contract change. If it changes later,
  update it under the integration's **Configure** options.
- **API key** — the static `apikey` header value used by mijn-eneco.
- **Mijn Eneco e-mail and password** (recommended) — used only for the
  automatic login described above. They are stored in Home Assistant's
  config entry (`.storage/core.config_entries`), so anyone with access to
  your Home Assistant config or its backups can read them.
- **Session token** (alternative) — log in to eneco.nl by hand, open
  DevTools → Application/Storage → Cookies, and copy the value of
  `__Secure-next-auth.session-token`.

## Adding it to the Energy Dashboard

Settings → Energy → **Add gas source** (or heating, depending on your HA
version's wording) → pick "Eneco heat_gj_daily" from the
statistic picker.

### Costs

External statistics can't use the Energy Dashboard's fixed-price or
price-entity options, so the integration can import a cost statistic
itself: set **Price per GJ** (your variable heat tariff incl. VAT) under
the integration's **Configure** options. It then imports
`eneco_data:heat_cost` (running total of GJ × price), which you pick as
"Use an entity tracking the total costs" on the gas/heat source. The whole
series is rewritten on every run, so a new price applies to all history.
Leave it at 0 to skip costs.

If the integration can't log in, or Eneco rejects the apikey, Home
Assistant asks you to re-authenticate; the reauth form takes your e-mail
and password (or a fresh token) and, if it changed, the new apikey.

## Testing

```sh
nix develop
pytest
```

`tests/test_parser.py` covers the usages parsing and running total with
synthetic payloads. `tests/test_api_login.py` covers the automatic login
against faked Okta responses. `tests/test_config_flow.py` and `tests/test_coordinator.py` use
`pytest-homeassistant-custom-component` with a mocked API client.
