//! `--ipc`: one long session for a window app, one JSON object per line.
//!
//! The window writes [`Request`]s to stdin and reads [`Event`]s from stdout;
//! logs go to stderr. The window never captures or clicks: this client does.
//!
//! Safety rules, on top of the session's own:
//! - the window must send something (a `ping`) at least every few seconds
//!   while a task runs; a closed or silent window stops everything;
//! - a confirmation waits for the user, and no answer in time is a no;
//! - Drive mode needs a brain the window started (its owner token);
//! - a frame that cannot be captured is an `error`, never silence.
//!
//! With a [`Voice`], `live` turns on continuous voice: the microphone goes to
//! the brain's live session, its voice comes back, and the screen is sent
//! while someone speaks or the agent acts. The rules above hold there too.

use std::collections::HashMap;
use std::io::{BufRead, Write};
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, TryRecvError, channel};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::protocol::{BrainEvent, Mode, SessionCreated};
use crate::session::Client;
use crate::transport::Transport;
use crate::voice::{self, Voice};

#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum Request {
    Task {
        text: String,
    },
    Stop,
    Confirm {
        id: String,
        approved: bool,
    },
    SetMode {
        mode: String,
    },
    /// Turn continuous voice on or off.
    Live {
        on: bool,
    },
    /// Keep the live session but send it no sound.
    Mute {
        on: bool,
    },
    Ping,
    Quit,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum Event {
    Ready {
        mode: String,
        brain: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        provider: Option<String>,
    },
    State {
        state: State,
    },
    /// A command the client ran (or refused). `planned` only in dry-run.
    Command {
        line: String,
        ok: bool,
        #[serde(skip_serializing_if = "Option::is_none")]
        planned: Option<Value>,
        #[serde(skip_serializing_if = "Option::is_none")]
        error: Option<String>,
    },
    Say {
        text: String,
    },
    ConfirmRequest {
        id: String,
        action: String,
        /// Seconds left to answer.
        deadline_s: f64,
    },
    /// The confirmation is over; `approved` is false unless the user said yes.
    ConfirmClosed {
        id: String,
        approved: bool,
    },
    Done {
        status: Status,
    },
    Live {
        on: bool,
        muted: bool,
        #[serde(skip_serializing_if = "Option::is_none")]
        error: Option<String>,
    },
    /// What the live session heard or said so far in one utterance.
    Transcript {
        role: String,
        text: String,
        r#final: bool,
    },
    /// Speech started or ended.
    Activity {
        who: String,
        active: bool,
    },
    Error {
        code: String,
        message: String,
    },
}

/// The window shows these as they are, in Portuguese.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum State {
    Ocioso,
    Pensando,
    Agindo,
    Pausado,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Status {
    Done,
    Stopped,
}

#[derive(Debug, Clone, Copy)]
pub struct Limits {
    /// Longest silence from the window while a task runs.
    pub silence: Duration,
    /// Longest task (the brain's own limit is 120 s).
    pub task: Duration,
    /// How long to wait for the brain to end a stopped task.
    pub settle: Duration,
}

impl Default for Limits {
    fn default() -> Self {
        Limits {
            silence: Duration::from_secs(5),
            task: Duration::from_secs(150),
            settle: Duration::from_secs(3),
        }
    }
}

/// A started session in the given mode, with its own backends and monitor.
pub type Connect<T> = Box<dyn FnMut(Mode) -> Result<(Client<T>, SessionCreated), String>>;

/// How long after speech or an action the screen is still being sent.
const AFTER_SPEECH: Duration = Duration::from_secs(4);
const AFTER_ACTION: Duration = Duration::from_secs(6);
/// The room still echoes after the agent's voice ends.
const ECHO_TAIL: Duration = Duration::from_millis(500);
/// Silence sent after a mute, so the model sees the utterance end.
const MUTE_TAIL_BYTES: usize = 48_000;

struct Live {
    voice: Box<dyn Voice>,
    wanted: bool,
    /// The brain said the session is up.
    on: bool,
    muted: bool,
    /// Start again (after a stop or a new client session) at this time.
    restart_at: Option<Instant>,
    playing_until: Instant,
    /// The user's voice was last heard.
    spoke: Option<Instant>,
    acted: Option<Instant>,
    frame: Option<Instant>,
    mute_tail: usize,
}

struct Task {
    /// The brain's task id, known once it says the task is active.
    id: Option<Value>,
    started: Instant,
    last_frame: Instant,
}

pub struct Ipc<T: Transport> {
    connect: Connect<T>,
    client: Client<T>,
    mode: Mode,
    limits: Limits,
    task: Option<Task>,
    state: State,
    /// cmd_id to command line, to report what each result was for.
    lines: HashMap<String, String>,
    confirm_shown: Option<String>,
    last_heard: Instant,
    out: Vec<Event>,
    quit: bool,
    live: Option<Live>,
    timing: Option<PathBuf>,
}

impl<T: Transport> Ipc<T> {
    /// Always starts in dry-run.
    pub fn new(mut connect: Connect<T>, limits: Limits) -> Result<Self, String> {
        let (client, created) = connect(Mode::DryRun)?;
        let mut ipc = Ipc {
            connect,
            client,
            mode: Mode::DryRun,
            limits,
            task: None,
            state: State::Ocioso,
            lines: HashMap::new(),
            confirm_shown: None,
            last_heard: Instant::now(),
            out: Vec::new(),
            quit: false,
            live: None,
            timing: None,
        };
        ipc.ready(created);
        ipc.out.push(Event::State { state: State::Ocioso });
        Ok(ipc)
    }

    /// Give the session a microphone and a speaker; `live` needs them.
    pub fn set_voice(&mut self, voice: Box<dyn Voice>) {
        self.live = Some(Live {
            voice,
            wanted: false,
            on: false,
            muted: false,
            restart_at: None,
            playing_until: Instant::now().checked_sub(ECHO_TAIL).unwrap_or_else(Instant::now),
            spoke: None,
            acted: None,
            frame: None,
            mute_tail: 0,
        });
    }

    /// Append the screen capture time to this file at each new utterance.
    pub fn set_timing_log(&mut self, path: PathBuf) {
        self.timing = Some(path);
    }

    pub fn drain(&mut self) -> Vec<Event> {
        std::mem::take(&mut self.out)
    }

    pub fn quit(&self) -> bool {
        self.quit
    }

    fn ready(&mut self, created: SessionCreated) {
        self.out.push(Event::Ready {
            mode: self.mode.as_str().into(),
            brain: created.brain,
            provider: created.provider,
        });
    }

    fn error(&mut self, code: &str, message: impl Into<String>) {
        self.out.push(Event::Error {
            code: code.into(),
            message: message.into(),
        });
    }

    fn set_state(&mut self, state: State) {
        if self.state != state {
            self.state = state;
            self.out.push(Event::State { state });
        }
    }

    /// One line from the window.
    pub fn line(&mut self, line: &str) -> Result<(), String> {
        self.last_heard = Instant::now();
        match serde_json::from_str::<Request>(line) {
            Ok(r) => self.request(r),
            Err(_) => {
                // The line may hold what the user typed: never echoed.
                self.error("bad_request", "unreadable request");
                Ok(())
            }
        }
    }

    /// `Err` is fatal: the brain is gone.
    pub fn request(&mut self, r: Request) -> Result<(), String> {
        self.last_heard = Instant::now();
        match r {
            Request::Ping => {}
            Request::Quit => self.quit = true,
            Request::Task { text } => self.start(text.trim())?,
            Request::Stop => {
                self.client.stop_all()?;
                self.report();
                self.finish(Status::Stopped);
                self.live_halt();
            }
            Request::Live { on: true } => self.live_on()?,
            Request::Live { on: false } => self.live_off(None)?,
            Request::Mute { on } => self.mute(on),
            Request::Confirm { id, approved } => {
                if self.client.answer_confirm(&id, approved)? {
                    self.confirm_shown = None;
                    self.out.push(Event::ConfirmClosed { id, approved });
                } else {
                    self.error("confirm_expired", "that confirmation is no longer open");
                }
            }
            Request::SetMode { mode } => self.set_mode(&mode)?,
        }
        Ok(())
    }

    fn set_mode(&mut self, mode: &str) -> Result<(), String> {
        let Some(mode) = Mode::parse(mode).filter(|m| matches!(m, Mode::DryRun | Mode::Drive)) else {
            self.error("bad_request", "mode is dry-run or drive");
            return Ok(());
        };
        if self.task.is_some() {
            self.error("busy", "stop the task before changing the mode");
            return Ok(());
        }
        match (self.connect)(mode) {
            Ok((client, created)) => {
                self.replace(client);
                self.mode = mode;
                self.confirm_shown = None;
                self.ready(created);
                self.set_state(State::Ocioso);
            }
            Err(e) => self.error("mode", e),
        }
        Ok(())
    }

    /// Use a new client session. Dropping the old one releases what it held;
    /// its live session ends with it, so a wanted one starts again.
    fn replace(&mut self, client: Client<T>) {
        self.client = client;
        self.lines.clear();
        if let Some(live) = &mut self.live {
            live.on = false;
            live.restart_at = live.wanted.then(Instant::now);
        }
    }

    fn live_wanted(&self) -> bool {
        self.live.as_ref().is_some_and(|l| l.wanted)
    }

    fn live_event(&mut self, error: Option<String>) {
        if let Some(l) = &self.live {
            self.out.push(Event::Live {
                on: l.on,
                muted: l.muted,
                error,
            });
        }
    }

    fn live_on(&mut self) -> Result<(), String> {
        match &mut self.live {
            None => {
                self.error("voice", "this client has no microphone support");
                Ok(())
            }
            Some(l) if l.wanted => {
                self.live_event(None);
                Ok(())
            }
            Some(l) => {
                l.wanted = true;
                l.restart_at = Some(Instant::now());
                Ok(())
            }
        }
    }

    fn live_off(&mut self, error: Option<String>) -> Result<(), String> {
        let Some(l) = &mut self.live else {
            return Ok(());
        };
        let was = std::mem::replace(&mut l.wanted, false);
        l.on = false;
        l.restart_at = None;
        l.voice.stop();
        if was {
            self.client.live_stop()?;
        }
        self.live_event(error);
        Ok(())
    }

    /// A stop: silence at once. A wanted live session starts afresh shortly,
    /// with no memory of what was stopped.
    fn live_halt(&mut self) {
        let Some(l) = &mut self.live else { return };
        if !l.wanted {
            return;
        }
        l.voice.stop();
        l.on = false;
        l.restart_at = Some(Instant::now() + Duration::from_secs(1));
        self.live_event(None);
    }

    fn mute(&mut self, on: bool) {
        if let Some(l) = &mut self.live {
            l.muted = on;
            l.mute_tail = if on { MUTE_TAIL_BYTES } else { 0 };
            l.spoke = None;
            self.live_event(None);
        }
    }

    /// Open the microphone and ask the brain for a live session.
    fn live_connect(&mut self) -> Result<(), String> {
        if self.client.stopped() {
            match (self.connect)(self.mode) {
                Ok((client, created)) => {
                    self.replace(client);
                    self.ready(created);
                }
                Err(e) => return self.live_off(Some(e)),
            }
        }
        let Some(l) = &mut self.live else { return Ok(()) };
        l.restart_at = None;
        if let Err(e) = l.voice.start() {
            return self.live_off(Some(e));
        }
        match self.client.capture_once() {
            Ok(true) => self.client.live_start(),
            Ok(false) => self.live_off(Some("cannot capture the screen".into())),
            Err(e) => self.live_off(Some(format!("cannot capture the screen: {e}"))),
        }
    }

    /// Voice out, microphone in, and the screen while something happens.
    fn live_tick(&mut self) -> Result<(), String> {
        let voice_out = std::mem::take(&mut self.client.voice_out);
        if self.client.stopped() && self.live.as_ref().is_some_and(|l| l.wanted && l.restart_at.is_none()) {
            self.live_halt(); // Esc twice
        }
        let card = self.client.pending_confirm().is_some();
        let Some(l) = &mut self.live else { return Ok(()) };
        if !l.wanted {
            return Ok(());
        }
        if l.restart_at.is_some_and(|at| Instant::now() >= at) && self.task.is_none() {
            return self.live_connect();
        }
        let now = Instant::now();
        // While a card is up the agent is silent, so it cannot answer itself.
        if card {
            if l.playing_until > now {
                l.voice.flush();
                l.playing_until = now;
            }
        } else if l.on {
            for pcm in voice_out {
                l.voice.play(&pcm);
                l.playing_until = l.playing_until.max(now) + voice::duration(pcm.len());
            }
        }
        let mic = match l.voice.read() {
            Ok(mic) => mic,
            Err(e) => return self.live_off(Some(e)),
        };
        if !l.on {
            return Ok(());
        }
        let mut onset = false;
        for chunk in mic.chunks(voice::CHUNK_BYTES) {
            if l.muted {
                if l.mute_tail == 0 {
                    continue;
                }
                l.mute_tail = l.mute_tail.saturating_sub(chunk.len());
                self.client.send_audio(&vec![0; chunk.len()])?;
            } else if now < l.playing_until + ECHO_TAIL {
                // Half duplex: the model never hears itself.
                self.client.send_audio(&vec![0; chunk.len()])?;
            } else {
                if voice::loud(chunk) {
                    onset |= l.spoke.is_none_or(|t| now - t > Duration::from_secs(1));
                    l.spoke = Some(now);
                }
                self.client.send_audio(chunk)?;
            }
        }
        let recent = |t: Option<Instant>, within| t.is_some_and(|t| now - t < within);
        let active = recent(l.spoke, AFTER_SPEECH) || recent(l.acted, AFTER_ACTION);
        let every = Duration::from_millis(if onset { 300 } else { 1000 });
        let due = l.frame.is_none_or(|t| now - t >= every);
        // A running task captures its own frames.
        if self.task.is_none() && due && (active || l.frame.is_none()) {
            l.frame = Some(now);
            match self.client.capture_once() {
                Ok(true) => {
                    if onset {
                        self.log_timing("print", now.elapsed());
                    }
                }
                Ok(false) => return self.live_off(Some("nothing to capture".into())),
                Err(e) => return self.live_off(Some(format!("cannot capture the screen: {e}"))),
            }
        }
        Ok(())
    }

    fn log_timing(&self, stage: &str, took: Duration) {
        let Some(path) = &self.timing else { return };
        let at = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0, |d| d.as_secs());
        let file = std::fs::OpenOptions::new().create(true).append(true).open(path);
        if let Ok(mut f) = file {
            let _ = writeln!(f, "cliente {at} · {stage} {} ms", took.as_millis());
        }
    }

    fn start(&mut self, text: &str) -> Result<(), String> {
        if text.is_empty() {
            self.error("bad_request", "the request is empty");
            return Ok(());
        }
        if self.task.is_some() {
            self.error("busy", "a task is already running");
            return Ok(());
        }
        // Handle what is already waiting (old stops, Esc pressed while idle).
        self.client.poll_user()?;
        while self.client.pump(Duration::from_millis(1))?.is_some() {}
        if self.client.stopped() && !self.settle()? {
            return Ok(());
        }
        self.report();
        match self.client.capture_once() {
            Ok(true) => {}
            Ok(false) => {
                self.capture_failed("nothing to capture");
                return Ok(());
            }
            Err(e) => {
                self.capture_failed(&e);
                return Ok(());
            }
        }
        self.client.send_text(text)?;
        let now = Instant::now();
        self.task = Some(Task {
            id: None,
            started: now,
            last_frame: now,
        });
        self.set_state(State::Pensando);
        Ok(())
    }

    /// After a stop, get a session that accepts commands again: the same one
    /// once the brain has ended the task, else a new one.
    fn settle(&mut self) -> Result<bool, String> {
        let until = Instant::now() + self.limits.settle;
        while !self.client.stop_seen() && Instant::now() < until {
            self.client.pump(Duration::from_millis(20))?;
        }
        if self.client.rearm() {
            return Ok(true);
        }
        match (self.connect)(self.mode) {
            Ok((client, created)) => {
                self.replace(client);
                self.ready(created);
                Ok(true)
            }
            Err(e) => {
                self.error("brain", e);
                Ok(false)
            }
        }
    }

    fn capture_failed(&mut self, why: &str) {
        self.error("capture", format!("cannot capture the screen: {why}"));
    }

    /// Stop everything and end the running task.
    fn abort(&mut self, code: &str, message: &str) -> Result<(), String> {
        self.error(code, message);
        self.client.stop_all()?;
        self.report();
        self.finish(Status::Stopped);
        self.live_halt();
        Ok(())
    }

    /// The window is gone or quitting.
    pub fn close(&mut self) {
        let listening = self.live_wanted();
        if let Some(l) = &mut self.live {
            l.wanted = false;
            l.voice.stop();
        }
        if self.task.take().is_some() || self.client.pending_confirm().is_some() || listening {
            let _ = self.client.stop_all();
        }
        let _ = self.client.release_input();
    }

    fn finish(&mut self, status: Status) {
        self.close_confirm();
        if self.task.take().is_some() {
            self.out.push(Event::Done { status });
        }
        self.set_state(State::Ocioso);
    }

    fn close_confirm(&mut self) {
        if self.client.pending_confirm().is_none()
            && let Some(id) = self.confirm_shown.take()
        {
            self.out.push(Event::ConfirmClosed { id, approved: false });
        }
    }

    /// Turn what the session collected into events.
    fn report(&mut self) {
        if !self.client.results.is_empty()
            && let Some(l) = &mut self.live
        {
            l.acted = Some(Instant::now());
            l.frame = None; // the next action waits for a frame taken after this one
        }
        for r in std::mem::take(&mut self.client.results) {
            let line = self.lines.remove(&r.cmd_id).unwrap_or_default();
            self.out.push(Event::Command {
                line,
                ok: r.ok,
                planned: r.observed.and_then(|o| o.get("planned").cloned()),
                error: r.error,
            });
        }
        for text in std::mem::take(&mut self.client.said) {
            self.out.push(Event::Say { text });
        }
        self.client.labels.clear();
        for note in std::mem::take(&mut self.client.log) {
            eprintln!("{note}");
        }
    }

    /// Handle at most one brain message and everything that is due.
    /// `Err` is fatal: the brain is gone.
    pub fn tick(&mut self, wait: Duration) -> Result<(), String> {
        // Checked here, right after the input was read: a command that takes
        // long to post is not the window being silent.
        if (self.task.is_some() || self.live_wanted()) && self.last_heard.elapsed() > self.limits.silence {
            self.live_off(None)?; // nobody is there to see or stop it
            return self.abort("window_silent", "the window stopped answering");
        }
        self.client.poll_user()?;
        let event = self.client.pump(wait)?;
        let mut ended = None;
        match event {
            Some(BrainEvent::Commands(c)) => {
                self.lines.extend(c.cmds.into_iter().map(|c| (c.cmd_id, c.line)));
            }
            Some(BrainEvent::Error(e)) => {
                self.error(&e.code, e.message);
                // Refused before it became a task: nothing else will end it.
                if self.task.as_ref().is_some_and(|t| t.id.is_none()) {
                    ended = Some(Status::Stopped);
                }
            }
            Some(BrainEvent::TaskUpdated(u)) => {
                if let Some(t) = &mut self.task {
                    if t.id.is_none() && u.state == "active" {
                        t.id = Some(u.task_id);
                    } else if t.id.as_ref() == Some(&u.task_id) {
                        match u.state.as_str() {
                            "done" => ended = Some(Status::Done),
                            "stopped" => ended = Some(Status::Stopped),
                            _ => {}
                        }
                    }
                }
            }
            Some(BrainEvent::Label(l)) => match (l.label.as_str(), &self.task) {
                ("Thinking", Some(_)) => self.set_state(State::Pensando),
                ("Working", Some(_)) => self.set_state(State::Agindo),
                ("Waiting for you", Some(_)) => self.set_state(State::Pausado),
                // The brain ended the task without saying how.
                ("Listening" | "Paused", Some(t)) if t.id.is_some() => ended = Some(Status::Stopped),
                // A live action has no task; show what the brain is doing.
                ("Thinking", None) if self.live_wanted() => self.set_state(State::Pensando),
                ("Working", None) if self.live_wanted() => self.set_state(State::Agindo),
                ("Waiting for you", None) if self.live_wanted() => self.set_state(State::Pausado),
                ("Listening" | "Paused", None) if self.live_wanted() => self.set_state(State::Ocioso),
                _ => {}
            },
            Some(BrainEvent::LiveState(s)) => {
                // A restart is pending: this is the old session ending.
                if self.live.as_ref().is_some_and(|l| l.wanted && l.restart_at.is_none()) {
                    if s.on {
                        if let Some(l) = &mut self.live {
                            l.on = true;
                        }
                        self.live_event(None);
                    } else {
                        self.live_off(Some(s.error.unwrap_or_else(|| "the voice session ended".into())))?;
                    }
                }
            }
            Some(BrainEvent::LiveTranscript(t)) if self.live_wanted() => self.out.push(Event::Transcript {
                role: t.role,
                text: t.text,
                r#final: t.is_final,
            }),
            Some(BrainEvent::LiveActivity(a)) if self.live_wanted() => self.out.push(Event::Activity {
                who: a.who,
                active: a.active,
            }),
            _ => {}
        }
        self.report();
        if self.client.stopped() && self.task.is_some() {
            ended = Some(Status::Stopped); // Esc twice
        }
        if let Some(status) = ended {
            self.finish(status);
            return Ok(());
        }

        self.client.expire_confirm()?;
        self.close_confirm();
        self.live_tick()?;
        if let Some(p) = self.client.pending_confirm()
            && self.confirm_shown.as_ref() != Some(&p.id)
        {
            self.confirm_shown = Some(p.id.clone());
            self.out.push(Event::ConfirmRequest {
                id: p.id.clone(),
                action: p.summary.clone(),
                deadline_s: p.deadline.saturating_duration_since(Instant::now()).as_secs_f64(),
            });
        }

        let Some(task) = &self.task else {
            return Ok(());
        };
        if task.started.elapsed() > self.limits.task {
            return self.abort("timeout", "the task took too long");
        }
        if task.last_frame.elapsed() >= Duration::from_secs(1) {
            let failed = match self.client.capture_once() {
                Ok(true) => None,
                Ok(false) => Some("nothing to capture".to_string()),
                Err(e) => Some(e),
            };
            if let Some(why) = failed {
                return self.abort("capture", &format!("cannot capture the screen: {why}"));
            }
            if let Some(task) = &mut self.task {
                task.last_frame = Instant::now();
            }
        }
        Ok(())
    }
}

/// Lines of `input`, read on their own thread; the channel closes at EOF.
fn read_lines(input: impl BufRead + Send + 'static) -> Receiver<String> {
    let (tx, rx) = channel();
    std::thread::spawn(move || {
        for line in input.lines() {
            let Ok(line) = line else { break };
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    rx
}

/// Run until `quit`, end of input, a closed output or a lost brain. Returns
/// the exit code. Output has its own thread, so a window that stops reading
/// never blocks the stop keys.
pub fn serve<T: Transport>(
    connect: Connect<T>,
    input: impl BufRead + Send + 'static,
    output: impl Write + Send + 'static,
) -> i32 {
    serve_with_voice(connect, None, None, input, output)
}

/// [`serve`] with a microphone and speaker for `live`, and a timing log.
pub fn serve_with_voice<T: Transport>(
    connect: Connect<T>,
    voice: Option<Box<dyn Voice>>,
    timing: Option<PathBuf>,
    input: impl BufRead + Send + 'static,
    mut output: impl Write + Send + 'static,
) -> i32 {
    let (out_tx, out_rx) = channel::<String>();
    let (written_tx, written) = channel::<()>();
    std::thread::spawn(move || {
        for line in out_rx {
            if writeln!(output, "{line}").and_then(|()| output.flush()).is_err() {
                break;
            }
        }
        drop(written_tx);
    });
    let send = |events: Vec<Event>| {
        events
            .iter()
            .filter_map(|e| serde_json::to_string(e).ok())
            .all(|line| out_tx.send(line).is_ok())
    };

    let code = match Ipc::new(connect, Limits::default()) {
        Ok(mut ipc) => {
            if let Some(voice) = voice {
                ipc.set_voice(voice);
            }
            if let Some(path) = timing {
                ipc.set_timing_log(path);
            }
            let input = read_lines(input);
            let fatal = loop {
                let step = loop {
                    match input.try_recv() {
                        Ok(line) => {
                            if let Err(e) = ipc.line(&line) {
                                break Err(e);
                            }
                        }
                        Err(TryRecvError::Empty) => break Ok(true),
                        Err(TryRecvError::Disconnected) => break Ok(false),
                    }
                    if ipc.quit() {
                        break Ok(false);
                    }
                };
                match step.and_then(|open| {
                    if open {
                        ipc.tick(Duration::from_millis(50))?;
                    }
                    Ok(open)
                }) {
                    Ok(open) => {
                        if !send(ipc.drain()) || !open {
                            break None;
                        }
                    }
                    Err(e) => break Some(e),
                }
            };
            ipc.close();
            let code = i32::from(fatal.is_some());
            let mut last = ipc.drain();
            if let Some(message) = fatal {
                last.push(Event::Error {
                    code: "brain".into(),
                    message,
                });
            }
            send(last);
            code
        }
        Err(message) => {
            send(vec![Event::Error {
                code: "brain".into(),
                message,
            }]);
            1
        }
    };
    drop(out_tx);
    // Give the writer a moment to finish; a window that no longer reads must
    // not keep this process alive.
    let _ = written.recv_timeout(Duration::from_secs(1));
    code
}
