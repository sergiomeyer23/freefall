//! The microphone and speaker behind `--ipc` live voice. Audio is PCM16LE,
//! 24 kHz mono, both ways (the protocol's media kinds 2 and 3).

use std::time::Duration;

/// 100 ms of audio.
pub const CHUNK_BYTES: usize = 4800;
const BYTES_PER_SECOND: f64 = 48_000.0;

pub trait Voice {
    /// Open the microphone. Also called again after [`Voice::stop`].
    fn start(&mut self) -> Result<(), String>;
    /// Close the microphone and drop voice not yet played.
    fn stop(&mut self);
    /// Microphone audio since the last call. `Err`: the recorder died.
    fn read(&mut self) -> Result<Vec<u8>, String>;
    /// Queue agent voice; never blocks.
    fn play(&mut self, pcm: &[u8]);
    /// Drop voice not yet played.
    fn flush(&mut self);
}

/// How long `bytes` of audio play.
pub fn duration(bytes: usize) -> Duration {
    Duration::from_secs_f64(bytes as f64 / BYTES_PER_SECOND)
}

/// Someone speaking, not room noise (RMS over 1% of full scale).
pub fn loud(pcm: &[u8]) -> bool {
    let samples = pcm.len() / 2;
    if samples == 0 {
        return false;
    }
    let sum: f64 = pcm
        .chunks_exact(2)
        .map(|b| f64::from(i16::from_le_bytes([b[0], b[1]])).powi(2))
        .sum();
    (sum / samples as f64).sqrt() > 0.01 * 32768.0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn length_and_loudness() {
        assert_eq!(duration(48_000), Duration::from_secs(1));
        assert!(!loud(&[]) && !loud(&[0; 200]));
        assert!(loud(&[0x00, 0x10].repeat(100)));
    }
}
