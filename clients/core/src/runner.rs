//! The command line both client binaries share.
//!
//! ```text
//! freefall-linux --fake [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
//!                [--voice [--voice-tool NAME]]
//!                [--mode dry-run|background|drive] [--drive-consent]
//!                [--private NAME] [--seconds N]
//! ```
//!
//! `--voice` is push-to-talk instead of `--text`: the binary supplies a
//! recorder (see [`RunHooks`]) that captures one utterance at the terminal
//! and returns PCM16 24 kHz mono; the brain transcribes it with its
//! configured speech-to-text and starts the task, whose title (the
//! transcript) is printed as `heard: ...`. Voice needs an interactive
//! terminal and changes nothing about consent or confirmations.
//!
//! Dry-run is the default. `--fake` uses the fake backends (fixture frame,
//! scripted accessibility tree, input recorder): nothing on this machine is
//! captured or touched. Without `--fake` the OS backends are used.
//!
//! Drive mode needs a person present, in three steps: the explicit
//! `--drive-consent` flag, a binary that supplies a disclosure (see
//! [`RunHooks`]), and the word `drive` typed at an interactive terminal
//! after reading that disclosure. A piped or scripted stdin is refused even
//! with the flag. Dangerous actions then ask `y/n` at the same terminal and
//! deny on timeout or EOF; a client without a disclosure denies every
//! confirmation, as before.

use std::io::{BufRead, IsTerminal, Write};
use std::sync::mpsc;
use std::time::{Duration, Instant};

use crate::backend::Backends;
use crate::fakes;
use crate::privacy::{CaptureScope, TargetBinding};
use crate::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode};
use crate::safety::ConfirmPolicy;
use crate::session::{Client, ClientConfig, Confirmer, UserMonitor};
use crate::transport::{Transport, WsTransport};

#[derive(Debug, Clone, PartialEq)]
pub struct Args {
    pub brain: String,
    pub text: Option<String>,
    pub mode: Mode,
    pub private: Option<String>,
    pub fake: bool,
    pub seconds: u64,
    /// The person passed `--drive-consent`: necessary for drive mode, never
    /// sufficient. The run still asks them to type `drive` at the terminal
    /// (see [`drive_gate`]) before `ClientConfig.drive_consent` is set.
    pub drive_consent: bool,
    /// Push-to-talk: record one spoken request instead of `--text`.
    pub voice: bool,
    /// Recorder program override for `--voice` (the binary decides which
    /// names it accepts); `None` picks the first available.
    pub voice_tool: Option<String>,
}

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args {
        brain: DEFAULT_BRAIN_URL.into(),
        text: None,
        mode: Mode::DryRun,
        private: None,
        fake: false,
        seconds: 30,
        drive_consent: false,
        voice: false,
        voice_tool: None,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background, guide or drive")?,
            "--private" => a.private = Some(value()?),
            "--seconds" => a.seconds = value()?.parse().map_err(|_| "seconds must be a number")?,
            "--fake" => a.fake = true,
            "--drive-consent" => a.drive_consent = true,
            "--voice" => a.voice = true,
            "--voice-tool" => a.voice_tool = Some(value()?),
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    // Drive is refused here without the explicit flag. With it, the run
    // still needs a disclosure from the binary and a person typing `drive`
    // at an interactive terminal (drive_gate); the session and brain gates
    // (safety::check_mode, validate_mode) then see drive_consent: true.
    // TODO(drive): the #55 review fixes have still not run on a real
    // Windows desktop, so the Windows binary supplies no disclosure and
    // drive stays refused there.
    if a.mode == Mode::Drive && !a.drive_consent {
        return Err("drive mode needs --drive-consent and a person at the terminal to confirm it".into());
    }
    if a.mode != Mode::Drive && a.drive_consent {
        return Err("--drive-consent only makes sense with --mode drive".into());
    }
    if a.text.as_ref().is_some_and(|text| text.trim().is_empty()) {
        return Err("--text needs a non-empty request".into());
    }
    if a.voice && a.text.is_some() {
        return Err("--voice and --text are two ways to give one request; pick one".into());
    }
    if a.voice_tool.is_some() && !a.voice {
        return Err("--voice-tool only makes sense with --voice".into());
    }
    Ok(a)
}

pub const USAGE: &str = "usage: --fake [--brain URL] [--text TEXT | --voice [--voice-tool NAME]] [--mode dry-run|background|guide|drive] [--drive-consent] [--private NAME] [--seconds N]";

/// How a run may enter drive mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DriveGate {
    /// Not drive mode: no consent needed.
    NotDrive,
    /// `--fake`: nothing real is captured or touched, so no person is asked.
    Fake,
    /// Show the disclosure and require the word `drive` typed by a person.
    AskHuman,
}

/// The drive consent decision, pure so it is tested without a terminal.
/// `has_disclosure` is the binary opting in via [`RunHooks`]; without it
/// (Windows today, headless callers) drive stays refused even with the flag.
pub fn drive_gate(a: &Args, has_disclosure: bool, stdin_is_terminal: bool) -> Result<DriveGate, String> {
    if a.mode != Mode::Drive {
        return Ok(DriveGate::NotDrive);
    }
    if !a.drive_consent {
        return Err("drive mode needs --drive-consent and a person at the terminal to confirm it".into());
    }
    if a.fake {
        return Ok(DriveGate::Fake);
    }
    if !has_disclosure {
        return Err("drive mode is not enabled in this client yet (no consent flow)".into());
    }
    if !stdin_is_terminal {
        return Err("drive consent needs a person at an interactive terminal; piped or scripted stdin is refused".into());
    }
    Ok(DriveGate::AskHuman)
}

/// The typed consent: exactly the word `drive`, nothing vaguer.
pub fn consent_typed(line: &str) -> bool {
    line.trim() == "drive"
}

/// A confirmation answer: only an explicit yes approves.
pub fn confirm_answer(line: &str) -> bool {
    matches!(line.trim().to_ascii_lowercase().as_str(), "y" | "yes")
}

/// Show the disclosure and require the word `drive` typed at the terminal.
/// EOF, a read error or any other answer refuses the run.
fn ask_drive_consent(disclosure: &str) -> Result<(), String> {
    let mut err = std::io::stderr().lock();
    writeln!(err, "{disclosure}").map_err(|e| format!("consent prompt: {e}"))?;
    writeln!(
        err,
        "Drive mode lets the agent move your pointer and type on this machine. \
         Dangerous actions will ask here first. Press Esc twice to stop everything."
    )
    .map_err(|e| format!("consent prompt: {e}"))?;
    write!(err, "Type drive and press Enter to consent, anything else to cancel: ")
        .map_err(|e| format!("consent prompt: {e}"))?;
    err.flush().map_err(|e| format!("consent prompt: {e}"))?;
    drop(err);
    let mut line = String::new();
    let read = std::io::stdin().lock().read_line(&mut line);
    match read {
        Ok(0) | Err(_) => Err("drive consent cancelled (no answer)".into()),
        Ok(_) if consent_typed(&line) => Ok(()),
        Ok(_) => Err("drive consent cancelled".into()),
    }
}

/// The terminal prompt behind `ConfirmPolicy::Prompt`. One reader thread,
/// started on the first question, feeds lines over a channel so each
/// question can time out: no answer within the budget, EOF, or a closed
/// stdin all deny. Lines typed while no question was open are drained
/// before asking, so a stale `y` never approves a later action.
pub fn terminal_confirmer() -> Confirmer {
    let mut lines: Option<mpsc::Receiver<String>> = None;
    Box::new(move |summary: &str, budget: Duration| {
        let rx = lines.get_or_insert_with(|| {
            let (tx, rx) = mpsc::channel();
            std::thread::Builder::new()
                .name("freefall-confirm".into())
                .spawn(move || {
                    let stdin = std::io::stdin();
                    let mut lock = stdin.lock();
                    loop {
                        let mut line = String::new();
                        match lock.read_line(&mut line) {
                            Ok(0) | Err(_) => return, // EOF: drop the sender, prompts deny
                            Ok(_) => {
                                if tx.send(line).is_err() {
                                    return;
                                }
                            }
                        }
                    }
                })
                .ok();
            rx
        });
        while rx.try_recv().is_ok() {} // drain stale answers
        let mut err = std::io::stderr().lock();
        let asked = writeln!(err, "Freefall wants to: {summary}")
            .and_then(|()| {
                write!(
                    err,
                    "Allow it? Type y and press Enter within {}s; anything else denies: ",
                    budget.as_secs()
                )
            })
            .and_then(|()| err.flush());
        drop(err);
        if asked.is_err() {
            return false;
        }
        match rx.recv_timeout(budget) {
            Ok(line) => confirm_answer(&line),
            Err(mpsc::RecvTimeoutError::Timeout) => {
                eprintln!("No answer in time: denied.");
                false
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => false, // stdin closed: deny
        }
    })
}

/// The fake app instance `--private` binds to in fake runs.
pub const FAKE_TARGET: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const TASK_TIMEOUT: &str = "timed out before the task ended";

/// The binaries' exit code for a run: 0 when the task finished (or there was
/// no task, only a connection check), 1 with the reason on stderr otherwise.
/// Lines already went to stdout, so a failed task still shows its results.
pub fn exit_code(result: Result<(), String>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("error: {e}");
            1
        }
    }
}

pub fn main(client_name: &str, real: fn() -> Result<Backends, String>) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let a = match parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let backends = if a.fake {
        fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0
    } else {
        match real() {
            Ok(b) => b,
            Err(e) => {
                eprintln!("{e}");
                return 2;
            }
        }
    };
    exit_code(run_with_output(client_name, &a, backends, RunHooks::fake(), |line| {
        println!("{line}")
    }))
}

/// Records one push-to-talk utterance at the terminal and returns PCM16
/// 24 kHz mono. An error (cancelled, no microphone tool, too short) sends
/// nothing: the run ends before any audio reaches the brain.
pub type VoiceRecorder = Box<dyn FnMut() -> Result<Vec<u8>, String>>;

/// What an OS binary adds to [`run`]: the real Private-mode target, the
/// user-input monitor (low-level hooks on Windows) and, when the binary
/// enables it, the drive-consent disclosure.
pub struct RunHooks {
    /// The app instance `--private NAME` binds to.
    pub target: TargetBinding,
    /// User input from the OS monitor. The session owns it and polls it
    /// between brain messages and before every command (Esc twice stops
    /// everything, other input takes over).
    pub user_events: UserMonitor,
    /// What is shared, with whom, and how to stop, shown before drive
    /// consent is asked. `Some` enables the terminal consent flow and the
    /// `y/n` confirmation prompt for acting modes; `None` keeps drive
    /// refused and every confirmation denied (headless, Windows today).
    pub disclosure: Option<String>,
    /// The push-to-talk recorder for `--voice`; `None` refuses `--voice`
    /// (headless, Windows today, `--fake`).
    pub voice: Option<VoiceRecorder>,
}

impl RunHooks {
    /// The hooks of a `--fake` run: the fake target and no user input.
    pub fn fake() -> Self {
        RunHooks {
            target: FAKE_TARGET,
            user_events: Box::new(Vec::new),
            disclosure: None,
            voice: None,
        }
    }
}

/// Connect, send one request, answer the brain until the task ends or time is up.
/// A timeout or a task the brain stopped is an error; its lines are dropped
/// (the binaries use [`run_with_output`], which prints them first).
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(client_name, a, backends, RunHooks::fake())
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut lines = Vec::new();
    run_with_output(client_name, a, backends, hooks, |line| lines.push(line))?;
    Ok(lines)
}

/// [`run_with`] that hands each line to `output` as it comes, so command
/// results and replies stay visible even when the task fails.
pub fn run_with_output(
    client_name: &str,
    a: &Args,
    backends: Backends,
    mut hooks: RunHooks,
    mut output: impl FnMut(String),
) -> Result<(), String> {
    // Don't submit a task the client would abandon at once.
    if (a.text.is_some() || a.voice) && a.seconds == 0 {
        return Err(TASK_TIMEOUT.into());
    }
    // Voice is a person at the terminal, like drive consent: fail before
    // asking for consent or connecting when it cannot work here.
    if a.voice {
        if hooks.voice.is_none() {
            return Err("--voice is not enabled in this client yet (no microphone recorder)".into());
        }
        if !std::io::stdin().is_terminal() {
            return Err("--voice needs a person at an interactive terminal; piped or scripted stdin is refused".into());
        }
    }
    // Consent before connecting: no session, no frame, no input until the
    // person at the terminal has agreed to drive mode.
    let gate = drive_gate(a, hooks.disclosure.is_some(), std::io::stdin().is_terminal())?;
    if gate == DriveGate::AskHuman {
        ask_drive_consent(hooks.disclosure.as_deref().unwrap_or_default())?;
    }
    let mut cfg = ClientConfig::new(client_name);
    cfg.mode = a.mode;
    cfg.drive_consent = gate == DriveGate::AskHuman || gate == DriveGate::Fake;
    // A person at the terminal answers confirmations for acting modes;
    // without a disclosure there is nobody to ask, so they stay denied.
    let prompt = hooks.disclosure.is_some() && !a.mode.posts_nothing();
    if prompt {
        cfg.confirm = ConfirmPolicy::Prompt;
    }
    if let Some(name) = &a.private {
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: hooks.target,
            name: name.clone(),
        };
    }
    let t = WsTransport::connect(&a.brain, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, t, backends);
    c.set_user_monitor(hooks.user_events);
    if prompt {
        c.set_confirmer(terminal_confirmer());
    }
    let created = c.start(Duration::from_secs(5))?;
    output(format!("session {} with {}", created.session, created.brain));
    c.capture_once()?;
    let outcome = if a.voice {
        // Say where the voice goes before the microphone opens, from what
        // the brain itself reported about its speech-to-text.
        output(
            if created.voice_local == Some(true) {
                "voice: speech-to-text runs on this machine; your voice does not leave it".into()
            } else {
                "voice: your recording goes to the brain's configured speech-to-text provider for transcription".into()
            },
        );
        // A cancelled or failed recording sends nothing at all.
        let record = hooks.voice.as_mut().expect("checked above");
        match record().and_then(|pcm| c.send_voice(&pcm)) {
            Ok(()) => {
                let start = Instant::now();
                wait_for_task(&mut c, Duration::from_secs(a.seconds), || start.elapsed(), true, &mut output)
            }
            Err(e) => Err(e),
        }
    } else {
        match &a.text {
            None => Ok(()), // a connection check
            Some(text) => {
                c.send_text(text)?;
                let start = Instant::now();
                wait_for_task(&mut c, Duration::from_secs(a.seconds), || start.elapsed(), false, &mut output)
            }
        }
    };
    // Exit: let go of anything the agent still holds (the Drop does it too,
    // for error paths; this one reports what was released).
    let released = c.release_input();
    for r in &c.results {
        output(format!(
            "{} ok={} {}",
            r.cmd_id,
            r.ok,
            r.error.as_deref().unwrap_or_default()
        ));
    }
    for s in &c.said {
        output(format!("say: {s}"));
    }
    if c.stopped() {
        output("stopped: Esc pressed twice".into());
    }
    if !released.is_empty() {
        output(format!("released: {}", released.join(", ")));
    }
    outcome
}

/// Answer the brain until the task ends. `Ok` when it is done or the user
/// pressed Esc twice (their own stop, reported as a line); an error when the
/// brain stopped it or `budget` ran out. Polls take the remaining budget, so a
/// huge `--seconds` never overflows an `Instant`. With `heard`, the first
/// task title is printed as the transcript the brain heard, and brain
/// errors (no speech, missing speech-to-text key) reach `output` instead
/// of only the session log.
fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
    heard: bool,
    output: &mut dyn FnMut(String),
) -> Result<(), String> {
    let mut last_frame = Duration::ZERO;
    let mut heard_printed = false;
    let mut log_seen = c.log.len();
    loop {
        let remaining = budget.saturating_sub(elapsed());
        if remaining.is_zero() {
            break;
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let event = c.pump(remaining.min(Duration::from_millis(100)))?;
        if c.stopped() {
            return Ok(()); // Esc twice while a batch ran
        }
        if heard {
            for line in &c.log[log_seen..] {
                output(line.clone());
            }
            log_seen = c.log.len();
        }
        match event {
            // No speech, still transcribing, no speech-to-text key: no
            // task will start, so do not wait out the whole budget.
            Some(BrainEvent::Error(e)) if heard && e.code.starts_with("audio") => {
                return Err(e.message);
            }
            Some(BrainEvent::TaskUpdated(t)) => {
                if heard && !heard_printed && !t.title.trim().is_empty() {
                    output(format!("heard: {}", t.title));
                    heard_printed = true;
                }
                match t.state.as_str() {
                    "done" => return Ok(()),
                    "stopped" => return Err("task stopped".into()),
                    _ => {}
                }
            }
            _ => {}
        }
        // A read can cross both the refresh interval and the task timeout.
        let now = elapsed();
        if now >= budget {
            break;
        }
        if now.saturating_sub(last_frame) >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = elapsed();
        }
    }
    Err(TASK_TIMEOUT.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn refresh_only_while_the_task_is_pending() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let check = |states: &[&str], seconds, expected, frames| {
            let (transport, mut brain) = mem_pair();
            let (backends, h) = fakes::backends(Some(FAKE_TARGET));
            let mut cfg = ClientConfig::new("test");
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding: FAKE_TARGET,
                name: "Fixture".into(),
            };
            let mut c = Client::new(cfg, transport, backends);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            c.capture_once().unwrap();
            for (i, state) in states.iter().enumerate() {
                let task = json!({"task_id": 1, "state": state, "title": "test"});
                brain
                    .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, i as u64 + 2, &task))
                    .unwrap();
            }
            // The first read reaches the one-second refresh boundary.
            let budget = Duration::from_secs(seconds);
            let mut clock = [0, 1, 1, 1].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget), false, &mut |_| {});
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&["done"], u64::MAX, Ok(()), 1);
        check(&["stopped"], 2, Err("task stopped".into()), 1);
        check(&["active"], 1, Err(TASK_TIMEOUT.into()), 1);
        check(&["active", "done"], 2, Ok(()), 2);
    }

    #[test]
    fn dry_run_is_the_default_and_drive_is_refused() {
        let a = parse_args(&s(&["--fake", "--text", "hi"])).unwrap();
        assert_eq!(
            (a.mode, a.fake, a.brain.as_str()),
            (Mode::DryRun, true, DEFAULT_BRAIN_URL)
        );
        assert!(parse_args(&s(&["--text", "  "])).is_err());
        assert!(parse_args(&s(&["--mode", "drive"])).is_err());
        assert!(parse_args(&s(&["--mode"])).is_err());
        assert!(parse_args(&s(&["--bogus"])).is_err());
        assert_eq!(
            parse_args(&s(&["--mode", "background", "--private", "FixtureApp"]))
                .unwrap()
                .private
                .as_deref(),
            Some("FixtureApp")
        );
    }

    #[test]
    fn drive_needs_the_flag_a_disclosure_and_a_person() {
        // The flag alone only gets past parsing.
        let a = parse_args(&s(&["--mode", "drive", "--drive-consent"])).unwrap();
        assert!(a.drive_consent);
        assert!(parse_args(&s(&["--drive-consent"])).is_err(), "flag without drive");
        assert!(parse_args(&s(&["--mode", "background", "--drive-consent"])).is_err());
        // No disclosure from the binary (Windows, headless): still refused.
        assert!(drive_gate(&a, false, true).is_err());
        // Piped or scripted stdin: refused even with flag and disclosure.
        assert!(drive_gate(&a, true, false).is_err());
        // Flag, disclosure and a terminal: ask the person.
        assert_eq!(drive_gate(&a, true, true), Ok(DriveGate::AskHuman));
        // Fake drive touches nothing real, so nobody is asked.
        let fake = parse_args(&s(&["--fake", "--mode", "drive", "--drive-consent"])).unwrap();
        assert_eq!(drive_gate(&fake, false, false), Ok(DriveGate::Fake));
        // Other modes never need consent.
        let dry = parse_args(&s(&[])).unwrap();
        assert_eq!(drive_gate(&dry, false, false), Ok(DriveGate::NotDrive));
    }

    #[test]
    fn only_the_word_drive_consents_and_only_yes_approves() {
        assert!(consent_typed("drive\n"));
        assert!(consent_typed("  drive  "));
        for no in ["", "y", "yes", "Drive", "drive please", "drives"] {
            assert!(!consent_typed(no), "{no:?} must not consent");
        }
        for yes in ["y", "Y", "yes", " YES \n"] {
            assert!(confirm_answer(yes), "{yes:?} approves");
        }
        for no in ["", "n", "no", "yeah", "y please"] {
            assert!(!confirm_answer(no), "{no:?} must deny");
        }
    }

    #[test]
    fn voice_is_one_request_and_needs_its_own_flag() {
        let a = parse_args(&s(&["--voice"])).unwrap();
        assert!(a.voice && a.text.is_none() && a.voice_tool.is_none());
        let a = parse_args(&s(&["--voice", "--voice-tool", "arecord"])).unwrap();
        assert_eq!(a.voice_tool.as_deref(), Some("arecord"));
        assert!(parse_args(&s(&["--voice", "--text", "hi"])).is_err(), "two requests");
        assert!(parse_args(&s(&["--voice-tool", "arecord"])).is_err(), "tool without voice");
        // Voice does not weaken drive consent.
        assert!(parse_args(&s(&["--voice", "--mode", "drive"])).is_err());
        let a = parse_args(&s(&["--voice", "--mode", "drive", "--drive-consent"])).unwrap();
        assert_eq!(drive_gate(&a, true, true), Ok(DriveGate::AskHuman));
        assert!(drive_gate(&a, true, false).is_err(), "piped stdin still refused");
    }

    #[test]
    fn voice_sends_pcm_chunks_then_audio_end() {
        use crate::media::{MediaKind, decode};
        use crate::protocol::ev;
        use crate::session::{Client, ClientConfig};
        use crate::transport::{Incoming, mem_pair};

        let (transport, mut brain) = mem_pair();
        let (backends, _h) = fakes::backends(None);
        let mut c = Client::new(ClientConfig::new("test"), transport, backends);
        // 100 ms of PCM16 24 kHz: three 40 ms chunks (last one short).
        let pcm = vec![7u8; 24000 * 2 / 10];
        c.send_voice(&pcm).unwrap();
        let mut payload = Vec::new();
        let mut seqs = Vec::new();
        for _ in 0..3 {
            match brain.recv(Duration::from_secs(1)).unwrap() {
                Some(Incoming::Binary(frame)) => {
                    let (kind, _ts, seq, bytes) = decode(&frame).unwrap();
                    assert_eq!(kind, MediaKind::AudioIn);
                    seqs.push(seq);
                    payload.extend_from_slice(bytes);
                }
                other => panic!("expected audio frame, got {other:?}"),
            }
        }
        assert_eq!(payload, pcm, "every sample, in order");
        assert_eq!(seqs, [1, 2, 3]);
        match brain.recv(Duration::from_secs(1)).unwrap() {
            Some(Incoming::Text(text)) => {
                assert!(text.contains(ev::INPUT_AUDIO_END), "{text}");
            }
            other => panic!("expected input.audio.end, got {other:?}"),
        }
        // Empty or odd audio sends nothing.
        assert!(c.send_voice(&[]).is_err());
        assert!(c.send_voice(&[1]).is_err());
        assert_eq!(brain.recv(Duration::from_millis(10)).unwrap(), None);
    }
}
