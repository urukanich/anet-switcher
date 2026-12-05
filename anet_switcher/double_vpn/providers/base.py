"""Протокол-агностичный контракт провайдера Double VPN."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class DoubleVpnProvider(ABC):
    name: str = "base"

    @abstractmethod
    def status(self, cfg: dict) -> dict[str, Any]:
        """Состояние интерфейса и краткий summary."""

    @abstractmethod
    def start(self, cfg: dict) -> dict[str, Any]:
        """Поднять iface, применить peers, routing."""

    @abstractmethod
    def stop(self, cfg: dict) -> dict[str, Any]:
        """Опустить iface / снять routing."""

    @abstractmethod
    def sync_peers(self, cfg: dict) -> dict[str, Any]:
        """Применить peers из store к живому iface (если up)."""

    @abstractmethod
    def create_peer(self, cfg: dict, name: str, address: str | None = None) -> dict[str, Any]:
        """Создать peer + ключи; вернуть запись (с private_key one-shot)."""

    @abstractmethod
    def delete_peer(self, cfg: dict, peer_id: int) -> dict[str, Any]:
        """Revoke peer."""

    @abstractmethod
    def render_client_config(self, cfg: dict, peer_id: int, endpoint_profile: str = "lan") -> str:
        """Текст клиентского конфига. endpoint_profile: lan | public."""
