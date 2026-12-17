"""Without an element table (the Linux and Windows clients) the gate sees a
pixel click as two numbers, so "Send" was clicked without asking. The gate now
gets what is there: from Live's own target, or read from the frame."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from freefall.live.agent import LiveAgent
from freefall.live.resolve import Found, ProviderGrounder
from freefall.providers.fake import FakeProvider

from brain_host import as_brain_host
from test_elements import client
from test_server import send


def run(monkeypatch, script, screen="", aim=None, read_on=True):
    """Run `script` as a typed task (or, with `aim`, as one Live line) on a
    screen where the grounder reads `screen`. Every confirmation is refused.
    Returns (lines run, confirmations, grounder calls)."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", json.dumps({"risk": 0.4, "step_done": 1.0}))
    as_brain_host(monkeypatch, "linux")
    calls, ran, asked = [], [], []

    async def answer(self, prompt, frame):
        calls.append((frame.width, frame.height))
        if screen is None:
            raise RuntimeError("429")
        return f'say "{screen}"'

    monkeypatch.setattr(ProviderGrounder, "__init__", lambda self, *a: None)
    monkeypatch.setattr(ProviderGrounder, "_ask", answer)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: FakeProvider(script=[script]))

    async def main():
        async with client(decider="fake", platform="linux") as (ws, s):
            s.cfg.read_click_targets = read_on
            await asyncio.sleep(0.05)
            job = None
            if aim is None:
                await send(ws, "input.text.append", text="Tidy up.")
            else:
                s.live_aim = aim
                job = asyncio.create_task(s.live_act([script]))
            async with asyncio.timeout(8):
                while True:
                    if job is not None and job.done():
                        return
                    try:
                        event = json.loads(await asyncio.wait_for(ws.recv(), 0.1))
                    except TimeoutError:
                        continue
                    kind, data = event["type"], event["data"]
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            ran.append(c["line"])
                            await send(
                                ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)]
                            )
                    elif kind == "confirm.request":
                        asked.append(data["summary"])
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=False)
                    elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                        return

    asyncio.run(main())
    return ran, asked, calls


@pytest.mark.parametrize("screen", ["Enviar", "Excluir", "Comprar agora", "Pagar", "", None])
def test_a_typed_click_on_a_risky_or_unreadable_target_asks(monkeypatch, screen):
    ran, asked, calls = run(monkeypatch, "click 20 20", screen)
    assert asked and not ran and calls


def test_a_typed_click_on_a_plain_button_runs(monkeypatch):
    ran, asked, calls = run(monkeypatch, "click 20 20", "Atualizar")
    assert ran == ["click 20 20"] and not asked and calls


def test_hold_and_release_on_send_asks(monkeypatch):
    ran, asked, _ = run(monkeypatch, "move 20 20\nhold mouse\nrelease mouse", "Enviar")
    assert asked and "release mouse" not in ran


def test_without_the_option_nothing_is_read(monkeypatch):
    ran, asked, calls = run(monkeypatch, "click 20 20", "Enviar", read_on=False)
    assert ran and not asked and not calls


def test_a_live_click_is_judged_by_its_target_without_a_second_read(monkeypatch):
    ran, asked, calls = run(monkeypatch, "click 20 20", "Atualizar", aim="Enviar button")
    assert asked and not ran and not calls


def test_the_live_aim_comes_from_the_ref_under_the_point():
    def aim(found, line, last=""):
        return LiveAgent._aim(SimpleNamespace(refs={"t1": found}, _last_aim=last), line)

    read = Found(100, 50, "blue button", "grounder:x", 1.0, seen="Enviar")
    assert aim(read, "click 100 50") == "Enviar / blue button"
    assert aim(read, "release mouse", "Enviar / blue button") == "Enviar / blue button"
    # Nothing read and a harmless description: the gate reads the point itself.
    assert aim(Found(100, 50, "blue button", "grounder:x", 1.0), "click 100 50") == ""
    assert aim(Found(100, 50, "Send button", "grounder:x", 1.0), "click 100 50") == "Send button"
