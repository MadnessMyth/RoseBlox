# Roseblox Dive

Dive is a separately packaged Roseblox integration.

The initial milestone implements and tests the keyboard null-bind state
machine. It has no hardware access, GTK dependency, or integration entry
point yet.

## Development

From the Roseblox repository root:

```bash
PYTHONPATH=integrations/roseblox-dive/src python3 -m pytest -q integrations/roseblox-dive/tests
ruff check --select E,F,I,UP integrations/roseblox-dive
```

The input state machine accepts aggregate Linux EV_KEY transitions.
Physical-device aggregation, focus detection, evdev capture, and uinput
forwarding belong to later backend layers.
