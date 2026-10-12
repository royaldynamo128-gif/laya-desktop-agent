"""Laya AI - a voice-controlled computer-use agent for Linux (KDE Plasma / Wayland).

Laya listens for a spoken goal, plans structured actions, executes them on the
real desktop through an observe-act-verify loop, and reports the verified
outcome. Design principles:

- accessibility-first (AT-SPI2), with browser automation, OCR and vision as
  progressively heavier fallbacks - never blind coordinate clicking when a
  labelled control can be addressed directly;
- deterministic fast paths for simple intents (no model call needed);
- strictly validated, typed actions - the decision model can never emit
  arbitrary executable code or bypass the safety policy;
- honest capabilities: every integration reports whether it is actually
  available at runtime, and nothing is claimed to work without a test run.
"""

__version__ = "0.1.0"
