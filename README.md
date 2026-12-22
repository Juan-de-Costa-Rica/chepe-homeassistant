# Chepe for Home Assistant

Lets your Chepe box set door codes on the locks you choose in Home Assistant (HA), and read the devices you choose,
such as an AC or lights, without changing them. HA dials out to the box. You open nothing on your router and need no
VPN. You need a Chepe box and its Desk.

## Add it

You need Home Assistant 2026.11 or newer, which has the Marketplace built in.

1. Open this link in your HA:
   [Add Chepe to Home Assistant](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Juan-de-Costa-Rica&repository=chepe-homeassistant&category=integration).
   In the Marketplace, press Download. HA may ask you to sign in to GitHub once, with a code you approve on GitHub.
2. Restart HA when it asks.
3. On your Chepe Desk, open Settings, then Home Assistant, press **Link Home Assistant** and copy the pairing code. It starts with `chepe1:`, works once
   and lasts 15 minutes.
4. In HA: Settings, Devices and services, Add integration, **Chepe**. Paste the code. Tick the locks the box may use.
   If you like, pick the devices the box may read, not change: an AC, a light, a TV. Each device shows once.
5. HA says what Chepe reads, on the last screen and in a notification. The Desk lists those locks as online.

To change the locks or the devices: Settings, Devices and services, Chepe, Configure. After you save, a notification
says what Chepe reads. To cut the box off: delete the integration.
If the box stops knowing this HA, HA shows Reconfigure: press Link on the Desk again and paste the new code.

Updates come through the Marketplace. An update needs one HA restart.

## What the box can do on your house

The integration holds no HA token and exposes no HA API. It answers nine fixed requests and refuses the rest, in
code (`custom_components/chepe/allow.py`):

- Read your time zone.
- List the locks you ticked.
- Read a ticked lock's device id, its state and its battery.
- Read the codes on a ticked lock.
- Add a code to a ticked lock, with a start and an end time.
- Delete a code from a ticked lock.
- List the devices you picked to be read, with their names and rooms, and read the state of each one (its picture and
  stream tokens left out).

When a ticked lock or a device you picked to be read changes, the integration sends its new state to the box at once,
the same answer as the read above, so the box need not ask every few seconds. Nothing else is sent.

Only locks you ticked and devices you picked. Anything else is refused. Of a device you picked, the box reads one part:
the first it has of a lock, an AC or thermostat, a water heater, a fan, a cover, a media player, a light, a switch.
A device picked to be read is never changed: no request calls a service on it. A code request runs only in the lock's own integration (for example `schlage`) and only a
service whose name contains `code`. So `lock.unlock` and every other device are out of reach.

## Tests

From the repo root, with no HA installed: `python3 -m unittest`. They run the link against a fake box over TLS, the
allow list against a fake HA, and the device pick. `tests/test_ha.py` runs the setup and Configure screens, the move of
an older entry and the names against Home Assistant's own code; it runs only where `homeassistant` is installed (its
docstring says how) and skips elsewhere.

## Licence

MIT. See `LICENSE`.
