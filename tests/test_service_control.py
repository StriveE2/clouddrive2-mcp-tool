"""服务级操作测试：重启 RPC 与就绪轮询。"""

from __future__ import annotations

from typing import Any

from cd2_assistant.core.client_manager import ClientManager
from cd2_assistant.core.service_control import restart_service, wait_until_ready


def test_restart_service_calls_stub(manager: ClientManager, fake_client: Any) -> None:
    restart_service(manager)

    assert fake_client.restarted == 1
    assert "restart_service" in fake_client.calls


def test_wait_until_ready_polls_until_connected(
    manager: ClientManager, fake_client: Any
) -> None:
    state = {"checks": 0, "sleeps": 0}

    def fake_is_connected() -> bool:
        state["checks"] += 1
        return state["checks"] >= 3

    def fake_sleep(_seconds: float) -> None:
        state["sleeps"] += 1

    manager.is_connected = fake_is_connected  # type: ignore[method-assign]

    ready = wait_until_ready(manager, timeout=30, interval=1, sleep=fake_sleep, clock=lambda: 0)

    assert ready is True
    assert state["sleeps"] == 2


def test_wait_until_ready_times_out(manager: ClientManager) -> None:
    ticks = {"now": 0.0}

    def clock() -> float:
        ticks["now"] += 10
        return ticks["now"]

    manager.is_connected = lambda: False  # type: ignore[method-assign]

    assert wait_until_ready(manager, timeout=20, sleep=lambda _s: None, clock=clock) is False
