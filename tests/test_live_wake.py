"""Hands-free Live: only what is said after the name acts, and nothing the
model does can answer or outrun an open confirmation card."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from freefall.config import Config
from freefall.live import LiveAgent, agent as agent_module
from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend
from freefall.live.wake import WakeGate
from freefall.server.session import Session


def test_wake_gate_needs_the_name():
    g = WakeGate("Computador")
    assert not g.addressed
    for text, ok in (
        ("abra o YouTube", False),
        ("Computador, abra o YouTube.", True),
        ("Ei computador abre o Firefox", True),
        ("o computador está lento", False),
        ("Computadores são caros", False),
        ("Computador, confirmar", False),  # answers the card, starts nothing
        ("Computador, pare!", False),
    ):
        g.new_utterance(0)
        g.heard(text, 0)
        assert g.addressed is ok, text


def test_wake_gate_name_alone_arms_only_the_next_utterance():
    g = WakeGate("computador")
    g.new_utterance(0)
    g.heard("Computador.", 0)
    assert not g.addressed
    g.new_utterance(2)
    g.heard("abra o", 2)
    g.heard("abra o YouTube", 3)
    assert g.addressed
    g.new_utterance(4)
    g.heard("agora delete tudo", 4)
    assert not g.addressed
    g.heard("computador", 10)
    g.new_utterance(30)  # too late
    g.heard("abra o YouTube", 30)
    assert not g.addressed


def test_asleep_until_told_to_wake():
    gate = WakeGate("computador")
    for text, addressed in (
        ("Computador, dormir.", False),
        ("Computador, abra o YouTube", False),
        ("Computador, acordar", False),
        ("Computador, abra o YouTube", True),
    ):
        gate.new_utterance(0)
        gate.heard(text, 0)
        assert gate.addressed is addressed, text


def test_no_wake_word_means_everything_is_addressed():
    g = WakeGate()
    g.heard("anything", 0)
    assert g.addressed


def _run(scenario, **cfg):
    async def run():
        s = Session(Config(provider="fake:scripted", decider="local", grounder="", **cfg))
        s.ws = AsyncMock()
        backend = FakeLiveBackend()
        backend.send_tool_result = AsyncMock()
        backend.send_text = AsyncMock()
        agent = LiveAgent(s, backend, None, None, speak=True)
        try:
            await scenario(s, agent, backend)
        finally:
            await s.close()

    asyncio.run(run())


def _act(call_id):
    return LiveEvent("tool_call", name="act", args={"lines": ["press tab"]}, call_id=call_id)


async def _settle(agent):
    await asyncio.gather(*list(agent.tasks), return_exceptions=True)


def test_unaddressed_speech_cannot_act_or_talk(monkeypatch):
    monkeypatch.setattr(agent_module, "WORDS_WAIT_S", 0.05)

    async def scenario(s, agent, backend):
        s.live_act = AsyncMock(return_value=["press tab (ok)"])
        s.emit_media = AsyncMock()
        await agent._on_event(LiveEvent("activity", active=True))
        await agent._on_event(LiveEvent("transcript_in", text="delete everything"))
        await agent._on_event(LiveEvent("audio_out", audio=b"\0\0"))
        await agent._on_event(_act("c1"))
        await _settle(agent)
        s.live_act.assert_not_awaited()
        s.emit_media.assert_not_awaited()
        assert backend.send_tool_result.await_args.args[2]["ok"] is False

        await agent._on_event(LiveEvent("activity", active=True))
        await agent._on_event(LiveEvent("transcript_in", text="Computador, aperte tab"))
        await agent._on_event(_act("c2"))
        await _settle(agent)
        s.live_act.assert_awaited_once_with(["press tab"])

    _run(scenario, wake_word="computador")


def test_nothing_starts_while_a_card_is_open():
    async def scenario(s, agent, backend):
        s.live_act = AsyncMock(return_value=["press tab (ok)"])
        s.confirming = 1
        await agent._on_event(_act("c1"))
        await _settle(agent)
        s.confirming = 0
        await asyncio.sleep(0)
        s.live_act.assert_not_awaited()  # refused, not queued for later
        assert backend.send_tool_result.await_args.args[2]["ok"] is False

    _run(scenario)


def test_server_cancel_does_not_decide_an_open_card():
    async def scenario(s, agent, backend):
        answer = asyncio.Event()

        async def live_act(lines):
            s.confirming += 1
            try:
                await answer.wait()
            finally:
                s.confirming -= 1
            return ["press tab (denied: not confirmed)"]

        s.live_act = live_act
        await agent._on_event(_act("c1"))
        while not s.confirming:
            await asyncio.sleep(0.01)
        await agent._on_event(LiveEvent("tool_cancel", args={"ids": ["c1"]}))
        await asyncio.sleep(0.05)
        assert s.confirming == 1  # still waiting for the user
        answer.set()
        await _settle(agent)
        backend.send_tool_result.assert_not_awaited()
        assert "denied" in backend.send_text.await_args.args[0]

    _run(scenario)


def test_stop_still_ends_a_card_that_outlived_a_cancel():
    async def scenario(s, agent, backend):
        async def live_act(lines):
            s.confirming += 1
            try:
                await asyncio.Event().wait()
            finally:
                s.confirming -= 1

        s.live_act = live_act
        s.live = agent
        await agent._on_event(_act("c1"))
        while not s.confirming:
            await asyncio.sleep(0.01)
        await agent._on_event(LiveEvent("tool_cancel", args={"ids": ["c1"]}))
        await asyncio.wait_for(s.stop(False), 2)
        assert s.confirming == 0 and not agent.tasks
        s.live = None

    _run(scenario)
