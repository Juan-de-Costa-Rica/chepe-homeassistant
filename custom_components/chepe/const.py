"""Names the Chepe integration's glue files share. Holds no logic and imports nothing."""

#: The integration's domain, the folder name under `custom_components`.
DOMAIN = "chepe"

#: This build's version; keep equal to `manifest.json`. Sent in `hello`, so the box
#: knows what an integration that stays installed for months can do.
VERSION = "0.3.0"

#: Config entry data: the link's https address, from the pairing code.
CONF_ADDRESS = "address"
#: Config entry data: the one-time pairing secret, kept until the box hands out a key.
CONF_SECRET = "secret"
#: Config entry data: the house key the box gave at pairing; "" until then.
CONF_KEY = "key"
#: Config entry data: the box's name for this house, informational.
CONF_HOUSE = "house"
#: Config entry options: the lock entity ids the client ticked.
CONF_LOCKS = "locks"
#: Config entry options: the entity ids of any kind the client ticked to be read, never changed.
CONF_READS = "reads"
#: Config flow field: the pairing code the client pastes.
CONF_CODE = "code"
