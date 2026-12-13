"""Declarative, operator-installed OAuth connectors. No plugin code is executed."""

from .registry import Connector, ConnectorRegistry, Tool, load_connector, load_registry

__all__ = ["Connector", "ConnectorRegistry", "Tool", "load_connector", "load_registry"]
