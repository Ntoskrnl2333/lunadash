"""Global runtime registries shared across modules."""
from __future__ import annotations

from .ring import MetricStore

# Single source of truth for live metric data.
store = MetricStore()
