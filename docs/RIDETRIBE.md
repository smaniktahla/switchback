# RideTribe

- Author: Claude (Claude Code on AI2)
- Contributors: Codex
- Requested by: Salil (handoff authored by ChatGPT: smaniktahla/design-specs issue #23)
- Created: 2026-11-30
- Last revised by: Claude (Claude Code on AI2)
- Status: working MVP slice on a development instance; not deployed, not publicly exposed.

Group motorcycle rides on top of Switchback's accounts, ranked roads and routing. Open `/static/ridetribe.html`.

## Switches (all off by default; an existing Switchback install is unchanged until you opt in)
| Env var | Effect |
|---|---|
| `RIDETRIBE_ENABLED=1` | Turns RideTribe on: creates its `rt_*` tables and serves `/api/rt/*` and `/static/ridetribe.html`. Off means 404 everywhere and no tables. |
| `RIDETRIBE_OPEN_SIGNUP=1` | Anyone can create an account. Needs RideTribe on. |
| `RIDETRIBE_RIDER_INVITES=1` | Riders, not only admins, can create account-creating buddy invite links. Needs RideTribe on. |

Discovery is opt-in: only riders who have saved a RideTribe profile, and have not turned discovery off, can be found. Existing Switchback users who never open RideTribe are invisible.

## What works
- **Onboarding:** self sign-up (`RIDETRIBE_OPEN_SIGNUP=1`) or a one-time buddy invite link, created by admins or by riders if `RIDETRIBE_RIDER_INVITES=1`. Accepting a link makes you buddies with the inviter.
- **Profile:** display name, ride styles (twisties, touring, scenic, adventure, social), preferred distance range, discoverable on/off, and private home.
- **Bikes:** several per rider. The category is visible on your profile; make and model stay private unless shared.
- **Discovery:** search by name, filter by ride style or bike category. Never shows locations or bike models, even ones you were granted.
- **Buddies:** mutual request and accept, remove, block. Blocking hides each rider from the other everywhere (404).
  Removing a buddy does not remove them from rides.
- **Sharing:** directional, per buddy, per field (`home`, `bike_models`), and revocable. Being buddies grants nothing by itself, and removing a buddy drops all grants both ways.
- **Rides:** a type, date, meetup, stops and destination.
  - **Twisties rides** use Switchback's ranked roads near the meetup. The group route keeps each chosen road's own geometry, with GraphHopper connectors between them.
  - **Other ride types** are routed point to point, and the app says so.
- **Invites and RSVP:** only buddies can be invited, only by the organizer. Riders answer yes, maybe or no.
- **What each rider sees:** the same group itinerary, plus their **own** approach and return legs computed from their own home. Nobody else's home is ever read for this. Exception: every "yes"-RSVP'd attendee's own home-to-meetup travel time is shown to the whole group (minutes only, never the home itself) so riders can see who has the longest ride in.
- **GPX:** a group file, and a personal file that adds only the viewer's own legs.
- **Ride tab (on-ride nav):** on the day of a ride a rider is organizing or has RSVP'd yes/maybe to, a "Ride" tab appears with a mobile-friendly map and a glance-friendly step list. Point-to-point legs (approach, connectors, return) expand into real GraphHopper turn-by-turn maneuvers (turn arrow, street name, distance); a chosen twisty road's own preserved geometry, and an out-and-back's exact-reverse return, stay a single coarse step since GraphHopper never routed them. Shows live GPS position and highlights the nearest step, heading-up map rotation while following (manual pan disengages it; a big "Resume turn-by-turn" button gets it back), off-route detection, and a live distance-to-next-turn countdown; works without location too (static map + steps). Big, high-contrast controls for use on the move; no voice, no live sharing with other riders yet.
- **"Time to go!" departure reminders:** a confirmed ("yes") rider with a home set and a push subscription gets one push notification per ride, timed to their own home-to-meetup travel time plus their own leave-by buffer (Settings, default 10 min), counted back from the ride's departure time -- never twice for the same ride, and recomputed if the ride's timing or their own home changes. Needs `app/static/sw.js` registered and a subscription created from an explicit "Enable ride reminders" tap in Settings (the Notification permission prompt needs a user gesture). **iOS only delivers push to a site added to the Home Screen** (Share → Add to Home Screen) -- a regular Safari tab cannot receive it, permission or not. Uses Web Push (VAPID, RFC 8292) via `pywebpush` -- the one non-stdlib dependency in `app/server.py`, deliberately: hand-rolling payload encryption/JWT signing is not where to save a dependency. The VAPID keypair auto-generates on first run into `data_private/vapid_private.pem`; set `SWITCHBACK_VAPID_CONTACT` (a `mailto:` URI) if you want the push services' own abuse contact to be something other than a placeholder.
- **Enforcement:** every rule is enforced server-side in `app/ridetribe.py` and covered by `tests/test_ridetribe.py` (direct API reads, GPX exports, revocation, blocking, unauthenticated access, CSRF header).

## Not yet
- Fuel stops and timed-route weather.
- Public hosting with a dedicated FQDN and HTTPS. The owner has to decide on exposure, a domain, and any paid services.
- Social login, PWA, persistent groups ("Tribes").
- Live location sharing between riders, group regrouping/amendments (design-specs E08 live-ride-coordination), cross-brand group VoIP (E05 ridetribe-voice) and the Nina/Needle voice assistant (E07 ridetribe-sidecar) — all proposed feasibility designs, not started; see smaniktahla/design-specs `specs/motorcycle-navigation/`.
- Native Android/iOS apps and app-store distribution (design-specs E09 native-mobile-apps) — the first epic after v1.0, Capacitor-based, deliberately deferred until then; see "Pre-v1.0 architectural requirements" in that spec for the guardrails (API-first, no browser-session dependencies, OIDC+PKCE auth) worth keeping in mind in the meantime.

## Coverage
Twisty-road discovery covers selected VA/MD/WV roads within about 110 miles of Washington, DC. Not nationwide.

## Run a dev instance
```
RIDETRIBE_ENABLED=1 RIDETRIBE_OPEN_SIGNUP=1 RIDETRIBE_RIDER_INVITES=1 SWITCHBACK_PORT=8945 SWITCHBACK_DATA=/tmp/rt-dev SWITCHBACK_GH=http://<graphhopper>:8989 python app/server.py
```
Use a separate data directory; never point a dev instance at production data.

### Problem reports

Signed-in riders can open Help to send a note and an optional screenshot. The server re-encodes screenshots to remove embedded metadata before mailing them. Reports include the rider ID, screen, app version, and browser.

Set `RIDETRIBE_REPORT_SMTP_HOST` and `RIDETRIBE_REPORT_FROM` to enable delivery through an SMTP relay on port 587 with STARTTLS. If the relay requires authentication, set `RIDETRIBE_REPORT_SMTP_USER` and `RIDETRIBE_REPORT_SMTP_PASSWORD`. The recipient defaults to `salil@ninjamonkey.dev` and can be overridden with `RIDETRIBE_REPORT_TO`. Set `RIDETRIBE_VERSION` to the deployed revision.

For a local relay or SSH tunnel, use `RIDETRIBE_REPORT_LOCAL_RELAY_PORT` with `RIDETRIBE_REPORT_FROM`. This mode only connects to `127.0.0.1` and relies on the relay or tunnel for transport security.

### Buddy invite email

**Invite a friend** can email the existing one-time buddy link or create a link to share manually. Email invites reuse the report SMTP relay and require `RIDETRIBE_LANDING_HOST` so recipients get the public URL. Set `RIDETRIBE_INVITE_FROM` to an address authorized by that relay to override the default `RIDETRIBE_REPORT_FROM` sender.

### Ride-day group calls

**Talk** lists calls for today's rides the signed-in rider organizes or has confirmed.
The server rechecks eligibility before issuing a five-minute LiveKit join token scoped to the
specific room and microphone publishing. Riders join with the mic off and can switch back to
**Let's Ride** without ending the call.

Set `RIDETRIBE_VOICE_URL` to a trusted WSS signaling URL and configure
`RIDETRIBE_VOICE_API_KEY` and `RIDETRIBE_VOICE_API_SECRET` for that LiveKit server.
Optionally set `RIDETRIBE_VOICE_TIMEZONE` to an IANA zone name for the ride-day boundary
(the server's local zone is the default). Voice requires account authentication. Build the
browser module with `npm ci && npm run build:ride-talk` under `deploy/voice-lab` and install
the generated `app/static/ride-talk.js` on the web server. The Python runtime also needs PyJWT
from `requirements.txt`.

Deploy LiveKit signaling and media for the intended networks before enabling these settings.
A signaling-only HTTP tunnel does not provide media connectivity. This first integration checks
membership at token issuance and does not immediately evict already-connected riders after
an RSVP or block change. The separate Voice Lab documents the stationary headset test.
