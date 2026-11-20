from typing import Protocol, Callable


class Transport(Protocol):
    """Protocol for transport layer communication between nodes."""

    def broadcast(self, event: dict) -> None:
        """Broadcast an event to other nodes."""
        ...

    def fetch_snapshot(self, peer: dict) -> dict | None:
        """Fetch a snapshot from another node."""
        ...


class InMemoryTransport:
    """Transport implementation for in-memory communication between virtual nodes."""

    def __init__(self, node_id: str, hub: "InMemoryHub"):
        self.node_id = node_id
        self.hub = hub

    def broadcast(self, event: dict) -> None:
        """Broadcast an event to all other nodes."""
        self.hub._broadcast(self.node_id, event)

    def fetch_snapshot(self, peer: dict) -> dict | None:
        """Fetch a snapshot from another node."""
        peer_id = peer.get("node_id")
        return self.hub._fetch_snapshot(self.node_id, peer_id)


class InMemoryHub:
    """In-memory hub for virtual node communication and testing."""

    def __init__(self):
        self._nodes: dict[str, dict] = {}
        self._offline: set[str] = set()

    def register(
        self,
        node_id: str,
        on_event: Callable[[dict], None],
        get_snapshot: Callable[[], dict]
    ) -> InMemoryTransport:
        """Register a virtual node with the hub.

        Args:
            node_id: Unique identifier for the node
            on_event: Callback to receive events from other nodes
            get_snapshot: Callback to provide node state

        Returns:
            Transport object for this node to use
        """
        self._nodes[node_id] = {
            "on_event": on_event,
            "get_snapshot": get_snapshot,
        }
        return InMemoryTransport(node_id, self)

    def partition(self, node_id: str, offline: bool) -> None:
        """Toggle a node's offline state (partition simulation).

        Offline nodes neither receive broadcasts nor serve snapshots.
        """
        if offline:
            self._offline.add(node_id)
        else:
            self._offline.discard(node_id)

    def _broadcast(self, sender_id: str, event: dict) -> None:
        """Internal: deliver event to all other online nodes.

        Offline nodes cannot send broadcasts (partition cuts both directions).
        """
        # Skip if sender is offline
        if sender_id in self._offline:
            return
        for node_id, node_info in self._nodes.items():
            # Skip the sender and offline nodes
            if node_id == sender_id or node_id in self._offline:
                continue
            node_info["on_event"](event)

    def _fetch_snapshot(self, requester_id: str, target_id: str | None) -> dict | None:
        """Internal: fetch snapshot from a node if both requester and target are online.

        Offline nodes cannot fetch snapshots (partition cuts both directions).
        """
        # Requester must be online
        if requester_id in self._offline:
            return None
        # Target must exist and be online
        if target_id is None or target_id not in self._nodes or target_id in self._offline:
            return None
        node_info = self._nodes[target_id]
        return node_info["get_snapshot"]()
