//! Finds the Python factory and runs its commands.

use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Duration;

use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, BufReader};
use tokio::process::{Child, Command};

#[derive(Clone)]
pub struct Factory {
    pub root: PathBuf,
    python: PathBuf,
    /// Tests put a script in front of the real modules to film without a GPU.
    stand_in: Option<PathBuf>,
}

fn python(root: &Path) -> PathBuf {
    let executable = if cfg!(windows) { "Scripts/python.exe" } else { "bin/python" };
    let local = root.join(".venv").join(executable);
    match std::env::var_os("VIRTUAL_ENV") {
        Some(env) if !local.is_file() => PathBuf::from(env).join(executable),
        _ => local,
    }
}

impl Factory {
    /// The nearest folder with the project, seen from the program or the shell.
    pub fn find(root: Option<PathBuf>) -> Result<Self, String> {
        let starts = [std::env::current_dir().ok(), std::env::current_exe().ok()];
        let root = root
            .or_else(|| {
                starts.into_iter().flatten().find_map(|start| {
                    let mut above = start.ancestors();
                    above
                        .find(|p| p.join("schemas/direction.v1.schema.json").is_file())
                        .map(Path::to_path_buf)
                })
            })
            .ok_or("Не нашёл папку video-factory. Запустите программу из неё или укажите --root")?;
        let root = plain(&root)?;
        let python =
            std::env::var_os("FACTORY_PYTHON").map_or_else(|| python(&root), PathBuf::from);
        let stand_in = std::env::var_os("FACTORY_STAND_IN").map(PathBuf::from);
        Ok(Self { root, python, stand_in })
    }

    pub fn command(&self, module: &str, args: &[String]) -> Command {
        let mut command = Command::new(&self.python);
        match &self.stand_in {
            Some(script) => command.arg(script).arg(module),
            None => command.args(["-m", module]),
        };
        // An installed copy may belong to another checkout.
        let source = self.root.join("src");
        if source.is_dir() {
            command.env("PYTHONPATH", source);
        }
        command
            .args(args)
            .current_dir(&self.root)
            .env("PYTHONUTF8", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(windows)]
        command.creation_flags(0x0800_0000);
        #[cfg(unix)]
        command.process_group(0);
        command
    }

    pub async fn lint(&self, file: &Path) -> Result<Value, String> {
        let args = ["direct".into(), file.display().to_string(), "--until".into(), "lint".into()];
        let run = self.run("video_factory", &args);
        match tokio::time::timeout(Duration::from_secs(60), run).await {
            Ok(result) => result,
            Err(_) => Err("Проверка не ответила за минуту".into()),
        }
    }

    pub async fn run(&self, module: &str, args: &[String]) -> Result<Value, String> {
        let mut child = self.spawn(module, args)?;
        finish(&mut child, |_| {}).await
    }

    pub fn spawn(&self, module: &str, args: &[String]) -> Result<Child, String> {
        let mut command = self.command(module, args);
        command
            .kill_on_drop(true)
            .spawn()
            .map_err(|e| format!("Не удалось запустить {}: {e}", self.python.display()))
    }
}

/// An absolute path without the \\?\ prefix, which Python and FFmpeg dislike.
pub fn plain(path: &Path) -> Result<PathBuf, String> {
    let full = path.canonicalize().map_err(|e| format!("{}: {e}", path.display()))?;
    let text = full.to_string_lossy();
    Ok(match text.strip_prefix(r"\\?\") {
        Some(rest) if !rest.starts_with("UNC") => PathBuf::from(rest),
        _ => full,
    })
}

/// Read a command to its end. Progress comes on stderr, the answer on stdout.
pub async fn finish(child: &mut Child, mut log: impl FnMut(String)) -> Result<Value, String> {
    let mut stdout = child.stdout.take().ok_or("Нет вывода программы")?;
    let stderr = child.stderr.take().ok_or("Нет вывода программы")?;
    let answer = tokio::spawn(async move {
        let mut bytes = Vec::new();
        let _ = stdout.read_to_end(&mut bytes).await;
        String::from_utf8_lossy(&bytes).into_owned()
    });
    let mut last = String::new();
    let mut lines = BufReader::new(stderr);
    let mut bytes = Vec::new();
    while matches!(lines.read_until(b'\n', &mut bytes).await, Ok(n) if n > 0) {
        let line = String::from_utf8_lossy(&bytes).trim_end().to_owned();
        bytes.clear();
        if !line.trim().is_empty() {
            last.clone_from(&line);
            log(line);
        }
    }
    let answer = answer.await.unwrap_or_default();
    let status = child.wait().await.map_err(|e| e.to_string())?;
    // 2 is a finished film with shots that failed their checks.
    if status.success() || status.code() == Some(2) || answer.trim_start().starts_with('{') {
        return serde_json::from_str(&answer)
            .map_err(|e| format!("Непонятный ответ фабрики: {e}. {last}"));
    }
    Err(if last.is_empty() { "Остановлено".into() } else { explain(&last) })
}

/// Unpack the JSON error line of video-factory. Other text is shown as is.
pub fn explain(line: &str) -> String {
    let parsed: Option<Value> = serde_json::from_str(line).ok();
    match parsed.as_ref().and_then(|v| v["errors"].as_array()) {
        Some(errors) => errors
            .iter()
            .map(|e| match e.as_str() {
                // The checker of the schema adds the whole rule and the whole entry.
                Some(text) if text.contains("Failed validating") => {
                    text.lines().next().unwrap_or(text).to_owned()
                }
                Some(text) => text.to_owned(),
                None => e.to_string(),
            })
            .collect::<Vec<_>>()
            .join("\n"),
        None => line.trim_start_matches("Error: ").to_owned(),
    }
}

/// End a command with everything it started, the video server included.
pub async fn kill(pid: u32) {
    let mut command = if cfg!(windows) {
        let mut c = Command::new("taskkill");
        c.args(["/PID", &pid.to_string(), "/T", "/F"]);
        c
    } else {
        let mut c = Command::new("kill");
        // The minus names the whole group of the command.
        c.args(["-TERM", "--", &format!("-{pid}")]);
        c
    };
    #[cfg(windows)]
    command.creation_flags(0x0800_0000);
    let _ = command.stdout(Stdio::null()).stderr(Stdio::null()).status().await;
}

#[cfg(test)]
mod tests {
    use super::explain;

    #[test]
    fn reasons_are_readable() {
        assert_eq!(explain(r#"{"errors": ["a", "b"]}"#), "a\nb");
        assert_eq!(explain(r#"{"errors": ["$.a: wrong\n\nFailed validating 'x'"]}"#), "$.a: wrong");
        assert_eq!(explain("Error: нет модели"), "нет модели");
    }
}
