//! Push-to-talk voice input for the Linux client.
//!
//! The brain already speaks push-to-talk: PCM16 24 kHz mono audio frames
//! plus `input.audio.end`, transcribed by its configured speech-to-text
//! (a cloud provider, or whisper-local where the voice never leaves the
//! machine). This module only has to capture one utterance from the
//! microphone and hand the PCM to the core runner.
//!
//! Capture uses a recorder already on a Mint system, first found wins:
//! `pw-record` (PipeWire), `parecord` (PulseAudio utils) or `arecord`
//! (ALSA utils), all writing raw PCM16 24 kHz mono to stdout. No new Rust
//! dependency, no audio file on disk: samples live in memory and are
//! dropped after the brain has them.
//!
//! Terminal UX is Enter to start, Enter to stop and send. Ctrl+C kills
//! the run before anything is sent; Ctrl+D at either prompt cancels the
//! same way. Recording stops by itself at [`MAX_SECONDS`].

/// PCM16 24 kHz mono: the brain's push-to-talk format.
pub const BYTES_PER_SECOND: usize = 24_000 * 2;
/// One utterance cap, well under the brain's own 120 s transcription cap.
pub const MAX_SECONDS: u64 = 60;
pub const MAX_BYTES: usize = BYTES_PER_SECOND * MAX_SECONDS as usize;
/// Shorter than this is a tap, not a request: nothing is sent.
pub const MIN_BYTES: usize = BYTES_PER_SECOND / 2;

/// A system recorder that writes raw PCM16 24 kHz mono to stdout.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Tool {
    pub name: &'static str,
    pub args: &'static [&'static str],
    /// The Mint package that provides it, for the not-found error.
    pub package: &'static str,
}

/// In preference order: PipeWire is Mint's sound server, PulseAudio utils
/// talk to it too, ALSA is the fallback.
pub const TOOLS: [Tool; 3] = [
    Tool {
        name: "pw-record",
        args: &["--rate", "24000", "--channels", "1", "--format", "s16", "-"],
        package: "pipewire",
    },
    Tool {
        name: "parecord",
        args: &["--format=s16le", "--rate=24000", "--channels=1", "--raw"],
        package: "pulseaudio-utils",
    },
    Tool {
        name: "arecord",
        // -d is a backstop a little past our own cap; we kill it first.
        args: &["-q", "-f", "S16_LE", "-r", "24000", "-c", "1", "-t", "raw", "-d", "65"],
        package: "alsa-utils",
    },
];

/// The recorder to use: the `--voice-tool` override when given (it must
/// be a known tool and present), else the first known tool present.
pub fn pick_tool(wanted: Option<&str>, exists: impl Fn(&str) -> bool) -> Result<&'static Tool, String> {
    if let Some(name) = wanted {
        let tool = TOOLS
            .iter()
            .find(|t| t.name == name)
            .ok_or_else(|| format!("--voice-tool must be one of: {}", names()))?;
        if !exists(tool.name) {
            return Err(format!(
                "{} is not installed (sudo apt install {}), or drop --voice-tool to use another recorder",
                tool.name, tool.package
            ));
        }
        return Ok(tool);
    }
    TOOLS.iter().find(|t| exists(t.name)).ok_or_else(|| {
        format!(
            "no microphone recorder found (looked for {}); install one, e.g. sudo apt install pipewire",
            names()
        )
    })
}

fn names() -> String {
    TOOLS.iter().map(|t| t.name).collect::<Vec<_>>().join(", ")
}

/// The finished utterance: whole PCM16 samples only, long enough to be
/// speech, never past the cap.
pub fn finish(mut pcm: Vec<u8>) -> Result<Vec<u8>, String> {
    pcm.truncate(MAX_BYTES);
    if pcm.len() % 2 != 0 {
        pcm.pop();
    }
    if pcm.len() < MIN_BYTES {
        return Err("recording too short: nothing was sent".into());
    }
    Ok(pcm)
}

/// Record one utterance: Enter starts, Enter stops and sends.
/// Linux only; other OSes build the pure parts for their tests.
#[cfg(target_os = "linux")]
pub fn push_to_talk(wanted: Option<String>) -> Result<Vec<u8>, String> {
    use std::io::{BufRead, Read, Write};
    use std::process::{Command, Stdio};
    use std::sync::{Arc, Mutex, mpsc};
    use std::time::Duration;

    let tool = pick_tool(wanted.as_deref(), on_path)?;
    prompt(&format!(
        "Push to talk with {}: press Enter, speak, press Enter again to send (Ctrl+C cancels, nothing is sent): ",
        tool.name
    ))?;
    read_line()?;

    let mut child = Command::new(tool.name)
        .args(tool.args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("cannot start {}: {e}", tool.name))?;
    let mut stdout = child.stdout.take().expect("stdout piped");
    let mut stderr = child.stderr.take().expect("stderr piped");

    // Samples in memory only, capped: past MAX_SECONDS they are dropped
    // while the recorder is killed below.
    let samples = Arc::new(Mutex::new(Vec::new()));
    let sink = Arc::clone(&samples);
    let reader = std::thread::Builder::new()
        .name("freefall-voice".into())
        .spawn(move || {
            let mut buf = [0u8; 8192];
            loop {
                match stdout.read(&mut buf) {
                    Ok(0) | Err(_) => return,
                    Ok(n) => {
                        let mut held = sink.lock().expect("samples lock");
                        let room = MAX_BYTES.saturating_sub(held.len());
                        held.extend_from_slice(&buf[..n.min(room)]);
                    }
                }
            }
        })
        .map_err(|e| format!("cannot start the recording thread: {e}"))?;
    // The recorder's own words, kept small, for a useful failure message.
    let complaints = Arc::new(Mutex::new(String::new()));
    let sink = Arc::clone(&complaints);
    let complainer = std::thread::spawn(move || {
        let mut text = String::new();
        let _ = stderr.read_to_string(&mut text);
        text.truncate(4096);
        *sink.lock().expect("complaints lock") = text;
    });

    eprintln!("Recording (up to {MAX_SECONDS}s)... press Enter to stop and send.");
    // One line, then this thread is done: it must not compete with the
    // confirmation prompt for stdin later in the run.
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        let mut line = String::new();
        let eof = matches!(std::io::stdin().lock().read_line(&mut line), Ok(0) | Err(_));
        let _ = tx.send(eof);
    });
    let cancelled = match rx.recv_timeout(Duration::from_secs(MAX_SECONDS)) {
        Ok(eof) => eof, // Ctrl+D cancels: send nothing
        Err(mpsc::RecvTimeoutError::Timeout) => {
            // The cap stops the microphone even if the person walked
            // away; the Enter below only releases the stdin thread.
            let _ = child.kill();
            prompt(&format!(
                "{MAX_SECONDS}s limit reached, recording stopped. Press Enter to send it: "
            ))
            .ok();
            let _ = rx.recv();
            false
        }
        Err(mpsc::RecvTimeoutError::Disconnected) => true,
    };
    let _ = child.kill();
    let _ = child.wait();
    let _ = reader.join();
    let _ = complainer.join();
    if cancelled {
        return Err("voice cancelled: nothing was sent".into());
    }
    let pcm = Arc::try_unwrap(samples)
        .map(|m| m.into_inner().expect("samples lock"))
        .unwrap_or_default();
    let pcm = finish(pcm).map_err(|e| {
        let why = complaints.lock().expect("complaints lock");
        let why = why.trim();
        if why.is_empty() {
            format!("{e} (is a microphone connected and unmuted?)")
        } else {
            format!("{e}: {} said: {why}", tool.name)
        }
    })?;
    eprintln!(
        "Recorded {:.1}s. Transcribing...",
        pcm.len() as f64 / BYTES_PER_SECOND as f64
    );
    Ok(pcm)
}

#[cfg(not(target_os = "linux"))]
pub fn push_to_talk(_wanted: Option<String>) -> Result<Vec<u8>, String> {
    Err("voice recording runs on Linux only; use --text here".into())
}

#[cfg(target_os = "linux")]
fn prompt(text: &str) -> Result<(), String> {
    let mut err = std::io::stderr().lock();
    write!(err, "{text}").and_then(|()| err.flush()).map_err(|e| format!("voice prompt: {e}"))
}

/// One line from the terminal; EOF or a read error cancels.
#[cfg(target_os = "linux")]
fn read_line() -> Result<(), String> {
    use std::io::BufRead;
    let mut line = String::new();
    match std::io::stdin().lock().read_line(&mut line) {
        Ok(0) | Err(_) => Err("voice cancelled: nothing was sent".into()),
        Ok(_) => Ok(()),
    }
}

/// Is `name` an executable on PATH?
#[cfg(target_os = "linux")]
fn on_path(name: &str) -> bool {
    use std::os::unix::fs::PermissionsExt;
    let Some(path) = std::env::var_os("PATH") else {
        return false;
    };
    std::env::split_paths(&path).any(|dir| {
        let candidate = dir.join(name);
        candidate
            .metadata()
            .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_present_tool_wins_and_the_override_is_checked() {
        let only_alsa = |name: &str| name == "arecord";
        assert_eq!(pick_tool(None, only_alsa).unwrap().name, "arecord");
        assert_eq!(pick_tool(None, |_| true).unwrap().name, "pw-record");
        assert_eq!(pick_tool(Some("parecord"), |_| true).unwrap().name, "parecord");
        // Unknown override, missing override and nothing installed all
        // fail with the package to install, never a silent fallback.
        assert!(pick_tool(Some("sox"), |_| true).unwrap_err().contains("pw-record"));
        assert!(
            pick_tool(Some("pw-record"), only_alsa)
                .unwrap_err()
                .contains("apt install pipewire")
        );
        assert!(pick_tool(None, |_| false).unwrap_err().contains("no microphone recorder"));
    }

    #[test]
    fn every_tool_records_pcm16_24khz_mono_to_stdout() {
        for tool in TOOLS {
            let args = tool.args.join(" ");
            assert!(args.contains("24000"), "{}: {args}", tool.name);
            assert!(
                args.contains("s16") || args.contains("S16_LE"),
                "{}: {args}",
                tool.name
            );
        }
    }

    #[test]
    fn finish_keeps_whole_samples_within_the_cap() {
        assert!(finish(vec![0; MIN_BYTES - 2]).is_err(), "a tap sends nothing");
        assert!(finish(Vec::new()).is_err());
        let odd = finish(vec![0; MIN_BYTES + 1]).unwrap();
        assert_eq!(odd.len(), MIN_BYTES, "the half sample is dropped");
        let long = finish(vec![0; MAX_BYTES + 48000]).unwrap();
        assert_eq!(long.len(), MAX_BYTES, "past the cap is dropped");
    }
}
