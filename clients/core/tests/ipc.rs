//! `--ipc` against a fake brain and fake backends: nothing is captured or
//! touched.

use std::cell::RefCell;
use std::rc::Rc;
use std::time::Duration;

use freefall_client_core::fakes::{self, FakeHandles};
use freefall_client_core::ipc::{Event, Ipc, Limits, State, Status};
use freefall_client_core::privacy::{CaptureScope, TargetBinding};
use freefall_client_core::protocol::Mode;
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::transport::{Incoming, MemTransport, Transport, mem_pair};
use freefall_client_core::{Client, ClientConfig};
use serde_json::{Value, json};

const APP: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const WAIT: Duration = Duration::from_millis(5);

struct Brain(MemTransport);

impl Brain {
    fn say(&mut self, kind: &str, data: Value) {
        let env = json!({"type": kind, "id": "evt_b", "session": "s_1", "ts": 1.0, "data": data});
        self.0.send_text(env.to_string()).unwrap();
    }
    /// Every text event the client has sent so far.
    fn received(&mut self) -> Vec<(String, Value)> {
        let mut out = Vec::new();
        while let Ok(Some(m)) = self.0.recv(Duration::from_millis(1)) {
            match m {
                Incoming::Text(t) => {
                    let v: Value = serde_json::from_str(&t).unwrap();
                    out.push((v["type"].as_str().unwrap().to_string(), v["data"].clone()));
                }
                Incoming::Binary(_) => {}
                Incoming::Closed => break,
            }
        }
        out
    }
    fn got(&mut self, kind: &str) -> Vec<Value> {
        self.received()
            .into_iter()
            .filter(|(k, _)| k == kind)
            .map(|(_, d)| d)
            .collect()
    }
    fn task(&mut self, id: u32, state: &str) {
        self.say("task.updated", json!({"task_id": id, "state": state, "title": "t"}));
    }
    fn label(&mut self, label: &str) {
        self.say("computer.label.updated", json!({ "label": label }));
    }
    fn click(&mut self, id: &str, seq: u32) {
        self.say(
            "computer.commands",
            json!({"cmds": [{"cmd_id": id, "line": "click 500 500", "seq": seq}]}),
        );
    }
}

struct Rig {
    ipc: Ipc<MemTransport>,
    brains: Rc<RefCell<Vec<Brain>>>,
    handles: Rc<RefCell<Vec<FakeHandles>>>,
}

impl Rig {
    fn new(limits: Limits, private: bool) -> Rig {
        let brains = Rc::new(RefCell::new(Vec::new()));
        let handles = Rc::new(RefCell::new(Vec::new()));
        let (b, h) = (brains.clone(), handles.clone());
        let connect = Box::new(move |mode: Mode| {
            let (client_end, brain_end) = mem_pair();
            let (backends, fake) = fakes::backends(private.then_some(APP));
            let mut cfg = ClientConfig::new("freefall-test/0.1");
            cfg.mode = mode;
            cfg.confirm = ConfirmPolicy::Ask;
            cfg.drive_consent = mode == Mode::Drive;
            if private {
                cfg.scope = CaptureScope::Private {
                    display: 1,
                    binding: APP,
                    name: "Fixture".into(),
                };
            }
            let mut brain = Brain(brain_end);
            brain.say("session.created", json!({"session": "s_1", "brain": "test"}));
            let mut client = Client::new(cfg, client_end, backends);
            let created = client.start(Duration::from_secs(1))?;
            b.borrow_mut().push(brain);
            h.borrow_mut().push(fake);
            Ok((client, created))
        });
        let ipc = Ipc::new(connect, limits).unwrap();
        Rig { ipc, brains, handles }
    }

    fn brain<R>(&mut self, f: impl FnOnce(&mut Brain) -> R) -> R {
        f(self.brains.borrow_mut().last_mut().unwrap())
    }

    /// Run the loop until the brain's messages are handled.
    fn run(&mut self) -> Vec<Event> {
        for _ in 0..12 {
            self.ipc.tick(WAIT).unwrap();
        }
        self.ipc.drain()
    }

    fn send(&mut self, line: &str) -> Vec<Event> {
        self.ipc.line(line).unwrap();
        self.run()
    }

    fn start_task(&mut self, id: u32) -> Vec<Event> {
        self.ipc.line(r#"{"type":"task","text":"abra a calculadora"}"#).unwrap();
        self.brain(|b| {
            b.task(id, "active");
            b.label("Thinking");
        });
        self.run()
    }
}

fn done(status: Status) -> Event {
    Event::Done { status }
}

fn errors(events: &[Event]) -> Vec<&str> {
    events
        .iter()
        .filter_map(|e| match e {
            Event::Error { code, .. } => Some(code.as_str()),
            _ => None,
        })
        .collect()
}

#[test]
fn three_tasks_in_one_session() {
    let mut r = Rig::new(Limits::default(), false);
    let ready = r.ipc.drain();
    assert!(matches!(&ready[0], Event::Ready { mode, .. } if mode == "dry-run"));
    for id in 1..=3 {
        let events = r.start_task(id);
        assert!(events.contains(&Event::State { state: State::Pensando }), "{events:?}");
        assert_eq!(r.brain(|b| b.got("input.text.append")).len(), 1);
        r.brain(|b| {
            b.click("c_1", 1);
            b.say("say", json!({"text": "pronto"}));
            b.task(id, "done");
            b.label("Listening");
        });
        let events = r.run();
        assert!(
            events.iter().any(|e| matches!(
                e,
                Event::Command { line, ok: true, planned: Some(_), .. } if line == "click 500 500"
            )),
            "{events:?}"
        );
        assert!(events.contains(&Event::Say { text: "pronto".into() }));
        assert!(events.contains(&done(Status::Done)), "{events:?}");
    }
    assert_eq!(r.brains.borrow().len(), 1, "the session stays open");
    assert!(r.handles.borrow()[0].posted.borrow().is_empty());
}

#[test]
fn a_second_request_while_busy_is_refused() {
    let mut r = Rig::new(Limits::default(), false);
    r.start_task(1);
    r.brain(|b| b.received());
    let events = r.send(r#"{"type":"task","text":"outra"}"#);
    assert_eq!(errors(&events), ["busy"]);
    assert!(r.brain(|b| b.got("input.text.append")).is_empty());
    let events = r.send(r#"{"type":"set_mode","mode":"drive"}"#);
    assert_eq!(errors(&events), ["busy"]);
}

#[test]
fn stop_releases_and_the_next_task_runs() {
    let mut r = Rig::new(Limits::default(), false);
    r.start_task(1);
    r.brain(|b| b.received());
    let events = r.send(r#"{"type":"stop"}"#);
    assert!(events.contains(&done(Status::Stopped)), "{events:?}");
    let nack = r.brain(|b| b.got("computer.input.nack"));
    assert_eq!(nack[0]["scope"], "escape");
    // A command the brain sent before it saw the stop never runs.
    r.brain(|b| b.click("c_late", 1));
    let events = r.run();
    assert!(
        events.iter().any(|e| matches!(e, Event::Command { ok: false, .. })),
        "{events:?}"
    );
    r.brain(|b| b.label("Paused"));
    r.start_task(2);
    r.brain(|b| {
        b.click("c_2", 2);
        b.task(2, "done");
    });
    let events = r.run();
    assert!(
        events.iter().any(|e| matches!(e, Event::Command { ok: true, .. })),
        "{events:?}"
    );
    assert!(events.contains(&done(Status::Done)));
    assert_eq!(r.brains.borrow().len(), 1);
}

#[test]
fn a_brain_that_never_ends_a_stopped_task_gets_a_new_session() {
    let limits = Limits {
        settle: Duration::from_millis(50),
        ..Limits::default()
    };
    let mut r = Rig::new(limits, false);
    r.start_task(1);
    r.send(r#"{"type":"stop"}"#);
    r.ipc.line(r#"{"type":"task","text":"de novo"}"#).unwrap();
    assert_eq!(r.brains.borrow().len(), 2);
    assert_eq!(r.brain(|b| b.got("input.text.append")).len(), 1);
}

#[test]
fn a_confirmation_waits_for_the_user_and_blocks_the_agent() {
    let mut r = Rig::new(Limits::default(), false);
    r.start_task(1);
    r.brain(|b| {
        b.received();
        b.say(
            "confirm.request",
            json!({"confirm_id": "k1", "summary": "delete the file", "countdown_s": 60}),
        );
    });
    let events = r.run();
    assert!(
        events.iter().any(|e| matches!(
            e,
            Event::ConfirmRequest { id, action, deadline_s }
                if id == "k1" && action == "delete the file" && *deadline_s <= 55.0
        )),
        "{events:?}"
    );
    assert!(
        r.brain(|b| b.got("confirm.reply")).is_empty(),
        "not answered for the user"
    );
    r.brain(|b| b.click("c_self", 1));
    let events = r.run();
    assert!(
        events.iter().any(|e| matches!(
            e,
            Event::Command { ok: false, error: Some(why), .. } if why.contains("confirmation")
        )),
        "{events:?}"
    );
    let events = r.send(r#"{"type":"confirm","id":"k1","approved":true}"#);
    assert!(events.contains(&Event::ConfirmClosed {
        id: "k1".into(),
        approved: true
    }));
    let reply = r.brain(|b| b.got("confirm.reply"));
    assert_eq!(reply, [json!({"confirm_id": "k1", "approved": true})]);
    let events = r.send(r#"{"type":"confirm","id":"k1","approved":true}"#);
    assert_eq!(errors(&events), ["confirm_expired"]);
}

#[test]
fn an_ignored_confirmation_is_a_no() {
    let mut r = Rig::new(Limits::default(), false);
    r.start_task(1);
    r.brain(|b| {
        b.received();
        b.say(
            "confirm.request",
            json!({"confirm_id": "k1", "summary": "delete", "countdown_s": 0.2}),
        );
    });
    r.run();
    std::thread::sleep(Duration::from_millis(220));
    let events = r.run();
    assert!(
        events.contains(&Event::ConfirmClosed {
            id: "k1".into(),
            approved: false
        }),
        "{events:?}"
    );
    assert_eq!(
        r.brain(|b| b.got("confirm.reply")),
        [json!({"confirm_id": "k1", "approved": false})]
    );
    let events = r.send(r#"{"type":"confirm","id":"k1","approved":true}"#);
    assert_eq!(errors(&events), ["confirm_expired"]);
}

#[test]
fn stop_answers_an_open_confirmation_with_no() {
    let mut r = Rig::new(Limits::default(), false);
    r.start_task(1);
    r.brain(|b| {
        b.received();
        b.say(
            "confirm.request",
            json!({"confirm_id": "k1", "summary": "delete", "countdown_s": 60}),
        );
    });
    r.run();
    let events = r.send(r#"{"type":"stop"}"#);
    assert!(
        events.contains(&Event::ConfirmClosed {
            id: "k1".into(),
            approved: false
        }),
        "{events:?}"
    );
    assert_eq!(
        r.brain(|b| b.got("confirm.reply")),
        [json!({"confirm_id": "k1", "approved": false})]
    );
}

#[test]
fn a_silent_window_stops_the_task() {
    let limits = Limits {
        silence: Duration::from_millis(150),
        ..Limits::default()
    };
    let mut r = Rig::new(limits, false);
    r.start_task(1);
    r.brain(|b| b.received());
    std::thread::sleep(Duration::from_millis(170));
    let events = r.run();
    assert_eq!(errors(&events), ["window_silent"]);
    assert!(events.contains(&done(Status::Stopped)));
    assert_eq!(r.brain(|b| b.got("computer.input.nack")).len(), 1);
}

#[test]
fn a_screen_that_cannot_be_captured_is_an_error() {
    let mut r = Rig::new(Limits::default(), true);
    r.handles.borrow()[0].alive.borrow_mut().clear(); // the target app is gone
    r.brain(|b| b.received());
    let events = r.send(r#"{"type":"task","text":"abra"}"#);
    assert_eq!(errors(&events), ["capture"]);
    assert!(r.brain(|b| b.got("input.text.append")).is_empty());
}

#[test]
fn a_slow_model_can_still_name_an_old_frame() {
    let (client_end, brain_end) = mem_pair();
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "test"}));
    let mut client = Client::new(ClientConfig::new("test"), client_end, fakes::backends(None).0);
    client.start(Duration::from_secs(1)).unwrap();
    // 40 more frames follow the one the model answers about.
    for _ in 0..41 {
        assert!(client.capture_once().unwrap());
    }
    brain.click("c_1", 1);
    client.pump(WAIT).unwrap();
    assert!(client.results[0].ok, "{:?}", client.results[0].error);
}

#[test]
fn drive_is_a_new_session_and_bad_lines_are_not_echoed() {
    let mut r = Rig::new(Limits::default(), false);
    r.ipc.drain();
    let events = r.send(r#"{"type":"set_mode","mode":"drive"}"#);
    assert!(
        matches!(&events[0], Event::Ready { mode, .. } if mode == "drive"),
        "{events:?}"
    );
    assert_eq!(r.brains.borrow().len(), 2);
    let events = r.send(r#"{"type":"set_mode","mode":"background"}"#);
    assert_eq!(errors(&events), ["bad_request"]);
    let events = r.send(r#"{"type":"task","text":"segredo","extra":1}"#);
    assert_eq!(errors(&events), ["bad_request"]);
    assert!(!serde_json::to_string(&events).unwrap().contains("segredo"));
    r.ipc.line(r#"{"type":"quit"}"#).unwrap();
    assert!(r.ipc.quit());
}
