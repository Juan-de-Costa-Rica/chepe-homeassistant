"""Names the Chepe integration's glue files share. Holds no logic and imports nothing."""

#: The integration's domain, the folder name under `custom_components`.
DOMAIN = "chepe"

#: This build's version; keep equal to `manifest.json`. Sent in `hello`, so the box
#: knows what an integration that stays installed for months can do.
VERSION = "0.5.0"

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
#: Config entry options: the entity ids shared to be read, never changed. From 0.5.0 the
#: integration fills it from `CONF_DEVICES` (`share.resolve`); 0.4.0 took it from the client.
CONF_READS = "reads"
#: Config entry options, 0.5.0 on: the device ids the client picked to be read.
CONF_DEVICES = "devices"
#: The most shared devices the box reads (the box's own cap, `house/backend.go` maxReadable);
#: the words after Submit say so when the client picks more.
MAX_READS = 64
#: Config flow field: the pairing code the client pastes.
CONF_CODE = "code"
