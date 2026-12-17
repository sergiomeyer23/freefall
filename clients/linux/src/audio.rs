//! Microphone and speaker for live voice, through PulseAudio's `pacat`
//! (part of `pulseaudio-utils`, also served by PipeWire).

use std::io::{Read, Write};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{Receiver, Sender, TryRecvError, channel};

use freefall_client_core::voice::Voice;

const FORMAT: [&str; 4] = ["--raw", "--format=s16le", "--rate=24000", "--channels=1"];

#[derive(Default)]
pub struct PulseVoice {
    mic: Option<(Child, Receiver<Vec<u8>>)>,
    speaker: Option<(Child, Sender<Vec<u8>>)>,
}

fn pacat(args: [&str; 2], stdin: Stdio, stdout: Stdio) -> Result<Child, String> {
    Command::new("pacat")
        .args(args)
        .args(FORMAT)
        .stdin(stdin)
        .stdout(stdout)
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("cannot run pacat (install pulseaudio-utils): {e}"))
}

fn end(mut child: Child) {
    let _ = child.kill();
    let _ = child.wait();
}

impl Voice for PulseVoice {
    fn start(&mut self) -> Result<(), String> {
        self.stop();
        let mut child = pacat(["--record", "--latency-msec=30"], Stdio::null(), Stdio::piped())?;
        let mut out = child.stdout.take().ok_or("no microphone pipe")?;
        let (tx, rx) = channel();
        std::thread::spawn(move || {
            let mut buf = [0; 960]; // 20 ms
            while out.read_exact(&mut buf).is_ok() && tx.send(buf.to_vec()).is_ok() {}
        });
        self.mic = Some((child, rx));
        Ok(())
    }

    fn stop(&mut self) {
        if let Some((child, _)) = self.mic.take() {
            end(child);
        }
        self.flush();
    }

    fn read(&mut self) -> Result<Vec<u8>, String> {
        let mut pcm = Vec::new();
        let Some((_, rx)) = &self.mic else { return Ok(pcm) };
        loop {
            match rx.try_recv() {
                Ok(chunk) => pcm.extend(chunk),
                Err(TryRecvError::Empty) => return Ok(pcm),
                Err(TryRecvError::Disconnected) => return Err("the microphone stopped".into()),
            }
        }
    }

    fn play(&mut self, pcm: &[u8]) {
        if self.speaker.is_none() {
            // Without a speaker the reply is still on screen.
            let Ok(mut child) = pacat(["--playback", "--latency-msec=50"], Stdio::piped(), Stdio::null()) else {
                return;
            };
            let Some(mut input) = child.stdin.take() else {
                return end(child);
            };
            let (tx, rx) = channel::<Vec<u8>>();
            // Its own thread: a full pipe must never delay the stop keys.
            std::thread::spawn(move || {
                for chunk in rx {
                    if input.write_all(&chunk).is_err() {
                        break;
                    }
                }
            });
            self.speaker = Some((child, tx));
        }
        if let Some((_, tx)) = &self.speaker
            && tx.send(pcm.to_vec()).is_err()
        {
            self.flush();
        }
    }

    fn flush(&mut self) {
        if let Some((child, _)) = self.speaker.take() {
            end(child);
        }
    }
}

impl Drop for PulseVoice {
    fn drop(&mut self) {
        self.stop();
    }
}
