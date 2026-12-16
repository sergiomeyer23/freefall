//! `open "..."`: start a web site or an installed app with no keyboard or
//! pointer, so it does not matter which window has the focus. Only bare
//! `http(s)://host` addresses (no path or query, so nothing can be smuggled
//! out in one), the Google and YouTube results pages, and apps listed in the
//! desktop's menu. No shell is involved.

use std::fs;
use std::path::PathBuf;
use std::process::{Command, Stdio};

#[derive(Debug, PartialEq)]
pub enum Target {
    Site(String),
    /// Desktop entry id (file name without `.desktop`) and its menu name.
    App(String, String),
}

fn bare_site(url: &str) -> Option<&str> {
    let host = url.strip_prefix("https://").or_else(|| url.strip_prefix("http://"))?;
    let host = host.strip_suffix('/').unwrap_or(host);
    let ok = !host.is_empty()
        && host.len() <= 80
        && host.contains('.')
        && host.chars().all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '-')
        && !host.starts_with(['.', '-']);
    ok.then_some(url)
}

/// The only addresses that may carry a query: a search, already URL-encoded.
fn search_page(url: &str) -> Option<&str> {
    let query = url
        .strip_prefix("https://www.youtube.com/results?search_query=")
        .or_else(|| url.strip_prefix("https://www.google.com/search?q="))?;
    let ok = !query.is_empty()
        && query.len() <= 600
        && query.chars().all(|c| c.is_ascii_alphanumeric() || "+%._~-".contains(c));
    ok.then_some(url)
}

/// The desktop's menu folders, the user's first. XDG_DATA_DIRS is where
/// Snap and Flatpak add theirs.
fn app_dirs() -> Vec<PathBuf> {
    let home = std::env::var_os("XDG_DATA_HOME")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/share")));
    let system = std::env::var_os("XDG_DATA_DIRS")
        .filter(|d| !d.is_empty())
        .unwrap_or_else(|| "/usr/local/share:/usr/share".into());
    home.into_iter()
        .chain(std::env::split_paths(&system))
        .map(|d| d.join("applications"))
        .collect()
}

/// The names one menu entry answers to, and the one to report. `None` for an
/// entry the menu does not show or that needs a terminal.
fn entry_names(id: &str, file: &str) -> Option<(Vec<String>, String)> {
    let mut names = vec![id.to_string()];
    names.extend(id.rsplit('.').next().map(String::from));
    let mut shown = id.to_string();
    let mut inside = false;
    for line in file.lines() {
        if line.starts_with('[') {
            inside = line.trim() == "[Desktop Entry]";
            continue;
        }
        let Some((key, value)) = line.split_once('=').filter(|_| inside) else {
            continue;
        };
        match (key.trim(), value.trim()) {
            ("NoDisplay" | "Hidden" | "Terminal", "true") => return None,
            ("Name", v) => {
                shown = v.to_string();
                names.push(v.to_string());
            }
            ("Name[pt_BR]" | "Name[pt]", v) => names.push(v.to_string()),
            _ => {}
        }
    }
    Some((names, shown))
}

pub fn resolve(name: &str, dirs: &[PathBuf]) -> Result<Target, String> {
    let name = name.trim();
    if name.contains("://") || name.starts_with("mailto:") {
        return bare_site(name)
            .or_else(|| search_page(name))
            .map(|u| Target::Site(u.to_string()))
            .ok_or_else(|| "bad_command: open takes only a site address like https://example.com".into());
    }
    let wanted = name.to_lowercase();
    // Sorted, and the user's folder first, so the same name always opens the
    // same app.
    for dir in dirs {
        let mut files: Vec<PathBuf> = fs::read_dir(dir)
            .map(|d| d.flatten().map(|e| e.path()).collect())
            .unwrap_or_default();
        files.sort();
        for path in files {
            let Some(id) = path
                .file_name()
                .and_then(|f| f.to_str())
                .and_then(|f| f.strip_suffix(".desktop"))
            else {
                continue;
            };
            let Ok(file) = fs::read_to_string(&path) else { continue };
            if let Some((names, shown)) = entry_names(id, &file)
                && names.iter().any(|n| n.to_lowercase() == wanted)
            {
                return Ok(Target::App(id.to_string(), shown));
            }
        }
    }
    Err("open_not_found".into())
}

/// Open `name` and return what was opened.
pub fn open(name: &str) -> Result<String, String> {
    let (mut cmd, shown) = match resolve(name, &app_dirs())? {
        Target::Site(url) => {
            let mut c = Command::new("xdg-open");
            c.arg(&url);
            (c, url)
        }
        Target::App(id, shown) => {
            let mut c = Command::new("gtk-launch");
            c.arg(id);
            (c, shown)
        }
    };
    // The started app must not inherit the drive token or any model key, nor
    // the pipe the window reads.
    for (key, _) in std::env::vars_os() {
        if key
            .to_str()
            .is_some_and(|k| k == "FREEFALL_OWNER_TOKEN" || k.ends_with("_API_KEY"))
        {
            cmd.env_remove(key);
        }
    }
    let mut child = cmd
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("bad_command: could not open: {e}"))?;
    // xdg-open can live as long as the browser it starts: reap it aside.
    std::thread::spawn(move || child.wait());
    Ok(shown)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn search_pages_take_an_encoded_query_only() {
        for url in [
            "https://www.youtube.com/results?search_query=Z%C3%A9+Pagodinho",
            "https://www.google.com/search?q=receita+de+bolo",
        ] {
            assert_eq!(resolve(url, &[]), Ok(Target::Site(url.into())), "{url}");
        }
        for url in [
            "https://www.google.com/search?q=",
            "https://www.google.com/search?q=a&url=x",
            "https://www.google.com/url?q=a",
            "https://www.google.com.evil.com/search?q=a",
        ] {
            assert!(resolve(url, &[]).is_err(), "{url}");
        }
    }

    #[test]
    fn only_bare_sites() {
        let none: [PathBuf; 0] = [];
        assert_eq!(
            resolve("https://youtube.com", &none),
            Ok(Target::Site("https://youtube.com".into()))
        );
        assert!(resolve("https://www.google.com/", &none).is_ok());
        for bad in [
            "https://x.com/a",
            "https://x.com?d=1",
            "https://x.com#d",
            "https://u@example.com",
            "file:///etc/passwd",
            "mailto:a@example.com",
            "https://-x.com",
        ] {
            assert!(resolve(bad, &none).is_err(), "{bad}");
        }
    }

    #[test]
    fn apps_from_the_menu() {
        let dir = std::env::temp_dir().join(format!("freefall-launcher-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join("org.gnome.Calculator.desktop"),
            "[Desktop Entry]\nName=Calculator\nName[pt_BR]=Calculadora\n",
        )
        .unwrap();
        fs::write(
            dir.join("hidden.desktop"),
            "[Desktop Entry]\nName=Hidden\nNoDisplay=true\n",
        )
        .unwrap();
        let dirs = [dir.clone()];
        let calc = Target::App("org.gnome.Calculator".into(), "Calculator".into());
        for name in ["Calculator", "calculadora", "org.gnome.calculator"] {
            assert_eq!(resolve(name, &dirs).as_ref(), Ok(&calc), "{name}");
        }
        for name in ["hidden", "nothing", "calculator --help"] {
            assert_eq!(resolve(name, &dirs), Err("open_not_found".into()), "{name}");
        }
        fs::remove_dir_all(dir).unwrap();
    }
}
