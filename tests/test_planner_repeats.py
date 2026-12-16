"""Repeat detection also applies to failed completion checks and app sessions (#95)."""

import asyncio

import pytest

from freefall import instant
from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server.session import Session
from freefall.types import Frame
from test_brain import _clicks, _live, _screen_moves_after_each_action


@pytest.mark.parametrize("limit", [3, 6])
def test_a_failed_done_check_does_not_reset_repeated_clicks(limit):
    brain, provider, backend, _ = _live('click 746 519\ndone "opened"\n', max_turns=limit)
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "stuck" and result.turns == 3
    assert _clicks(backend) == 2 and len(provider.calls) == 3
    assert "click 746 519" in result.error
    feedback = provider.calls[2]["messages"][1].content
    # The click changed nothing, so done was refused before the verifier (public #624).
    assert "changed nothing on screen" in feedback and "exactly the same actions" in feedback


def test_a_failed_verifier_check_does_not_reset_repeated_actions():
    """Typing is outside the no-change check: the verifier refuses the done."""
    brain, provider, backend, _ = _live('type "video"\ndone "opened"\n', max_turns=6)
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "stuck" and result.turns == 3 and len(provider.calls) == 3
    feedback = provider.calls[2]["messages"][1].content
    assert "Verifier thinks" in feedback and "exactly the same actions" in feedback


def test_shorter_third_attempt_reports_only_the_skipped_prefix():
    pair = "click 1 1\nclick 20 20\n"
    brain, _, backend, _ = _live([pair, pair, "click 1 1\n"])
    result = asyncio.run(brain.run("select"))
    assert result.status == "stuck" and _clicks(backend) == 4
    assert "third attempt" in result.error and "click 1 1" in result.error and "click 20 20" not in result.error


def test_retries_with_a_changed_screen_can_make_progress():
    brain, _, backend, _ = _live('click 746 519\ndone "finished"\n', max_turns=4)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("finish the setup wizard"))
    assert result.status == "unverified" and _clicks(backend) == 4


def test_a_failed_done_check_does_not_settle_twice():
    brain, _, _, _ = _live('click 746 519\ndone "opened"\n', max_turns=2)
    calls = []

    async def settle():
        calls.append(True)

    brain._settle = settle
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "unverified" and len(calls) == 2


@pytest.mark.parametrize("verb", ["type", "write"])
def test_stuck_error_omits_typed_text(verb):
    # Regression suggested by @5aranx in #274. Keep comparison on the original lines.
    brain, _, _, _ = _live(f'click 1 1\n{verb} "sample message"\n')
    result = asyncio.run(brain.run("fill the box"))
    assert result.status == "stuck" and "click 1 1" in result.error
    assert "type [redacted]" in result.error and "sample message" not in result.error


def test_different_text_after_two_attempts_is_still_a_new_action():
    brain, _, backend, _ = _live(['type "one"\n', 'type "one"\n', 'type "two"\n'], max_turns=3)
    asyncio.run(brain.run("fill the box"))
    assert [e.text for e in backend.posted if e.kind == "unicode"] == ["one", "one", "two"]


@pytest.mark.parametrize("rest", ["", 'click 30 10\ndone "selected"\n'])
def test_app_skips_just_the_repeated_line_and_finishes_the_check(rest):
    async def run():
        s = Session(Config(provider="fake", decider="fake"))
        s.local = False
        s.ring.push(Frame(b"test", 80, 60, 0))
        sent, started, finished = [], [], []

        async def emit(kind, **data):
            if kind == "computer.safety.started":
                started.append(data["cmd_id"])
            if kind == "computer.safety.finished":
                finished.append((data["cmd_id"], data["outcome"]))

        async def request(key, kind, timeout, *, cmds):
            sent.append(cmds[0]["line"])
            return {"ok": True}

        s.emit, s.request = emit, request
        try:
            click = "click 1 1\n"
            brain = s.brain(model=FakeProvider(script=[click, click, click + rest]))
            result = await brain.run("select the button")
            assert result.status == ("done" if rest else "stuck")
            assert sent == ["click 1 1", "click 1 1", *rest.splitlines()]
            assert [cmd_id for cmd_id, _ in finished] == started
            assert finished[2][1] == "block"
            assert not brain.killswitch.stopped
        finally:
            await s.close()

    asyncio.run(run())


def test_dry_run_stops_when_the_plan_starts_over():
    plan = 'press win\ntype "firefox"\npress return\n'
    brain, provider, _, _ = _live([plan, plan, plan], max_turns=6)
    brain.cfg.dry_run = True
    result = asyncio.run(brain.run("open the browser"))
    assert result.status == "done" and len(provider.calls) == 2
    assert sum("repeated" in c or "skipped" in c for c in brain.confirmed) == 2  # only `press win` ran twice


def test_search_in_portuguese_opens_the_results_page():
    youtube = "https://www.youtube.com/results?search_query="
    google = "https://www.google.com/search?q="
    for text, url in (
        ("pesquisar Zé Pagodinho.", youtube + "Z%C3%A9+Pagodinho"),
        ("Pesquise por samba no YouTube, por favor.", youtube + "samba"),
        ("pesquisar no Google receita de bolo", google + "receita+de+bolo"),
        ("abrir o YouTube e pesquisar Zezé Di Camargo e Luciano", youtube + "Zez%C3%A9+Di+Camargo+e+Luciano"),
        ("procure gatos no youtube", youtube + "gatos"),
    ):
        assert instant.match(text, platform="linux") == instant.Intent("open", text=url), text
    for text in (
        "pesquisar samba e tocar o primeiro",
        "pesquisar samba, depois enviar para Ana",
        "procure o botão de enviar",
        "pesquisar o e-mail do banco",
        "pesquisar filmes na Netflix",
        "pesquisar isso na tela",
    ):
        assert instant.match(text, platform="linux") is None, text


def test_open_in_portuguese_runs_without_the_model():
    for text, target in (
        ("abra o youtube", "https://youtube.com"),
        ("Abre o YouTube, por favor.", "https://youtube.com"),
        ("abra a calculadora", "Calculator"),
    ):
        assert instant.match(text, platform="linux") == instant.Intent("open", text=target), text
    for text in ("abra o youtube e veja gatos", "abra o arquivo", "feche o youtube"):
        assert instant.match(text, platform="linux") is None, text


def test_the_same_thing_is_opened_only_once():
    plan = 'open "https://youtube.com"\n'
    again = 'open "https://www.youtube.com/"\n'
    brain, provider, _, _ = _live([plan, again, plan, plan], max_turns=6)
    brain.cfg.dry_run = True
    result = asyncio.run(brain.run("open youtube and nothing else"))
    assert result.status == "done" and len(provider.calls) == 3
    assert sum("skipped" in c for c in brain.confirmed) == 2
