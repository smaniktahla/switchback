# RideTribe

- Author: Claude (Claude Code on AI2)
- Requested by: Salil (handoff authored by ChatGPT: smaniktahla/design-specs issue #23)
- Status: working MVP slice on a development instance; not deployed, not publicly exposed.

Group motorcycle rides on top of Switchback's accounts, ranked roads and routing. Open `/static/ridetribe.html`.

## What works
- **Onboarding:** self sign-up (`RIDETRIBE_OPEN_SIGNUP=1`, off by default) or a one-time invite link that any rider can create. Accepting a link makes you buddies with the inviter.
- **Profile:** display name, ride styles (twisties, touring, scenic, adventure, social), preferred distance range, discoverable on/off, and private home.
- **Bikes:** several per rider. The category is visible on your profile; make and model stay private unless shared.
- **Discovery:** search by name, filter by ride style or bike category. Never shows locations or bike models, even ones you were granted.
- **Buddies:** mutual request and accept, remove, block. Blocking hides each rider from the other everywhere (404).
- **Sharing:** directional, per buddy, per field (`home`, `bike_models`), and revocable. Being buddies grants nothing by itself, and removing a buddy drops all grants both ways.
- **Rides:** a type, date, meetup, stops and destination.
  - **Twisties rides** use Switchback's ranked roads near the meetup. The group route keeps each chosen road's own geometry, with GraphHopper connectors between them.
  - **Other ride types** are routed point to point, and the app says so.
- **Invites and RSVP:** only buddies can be invited, only by the organizer. Riders answer yes, maybe or no.
- **What each rider sees:** the same group itinerary, plus their **own** approach and return legs computed from their own home. Nobody else's home is ever read for this.
- **GPX:** a group file, and a personal file that adds only the viewer's own legs.
- **Enforcement:** every rule is enforced server-side in `app/ridetribe.py` and covered by `tests/test_ridetribe.py` (direct API reads, GPX exports, revocation, blocking, unauthenticated access, CSRF header).

## Not yet
- Fuel stops and timed-route weather.
- Public hosting with a dedicated FQDN and HTTPS. The owner has to decide on exposure, a domain, and any paid services.
- Social login, PWA, persistent groups ("Tribes"), live tracking and messaging.

## Coverage
Twisty-road discovery covers selected VA/MD/WV roads within about 110 miles of Washington, DC. Not nationwide.

## Run a dev instance
```
SWITCHBACK_PORT=8945 SWITCHBACK_DATA=/tmp/rt-dev RIDETRIBE_OPEN_SIGNUP=1 SWITCHBACK_GH=http://<graphhopper>:8989 python app/server.py
```
Use a separate data directory; never point a dev instance at production data.
