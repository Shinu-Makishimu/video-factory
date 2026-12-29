//! Runs the Python tools in the background and reports their progress.

use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex};
use std::thread;

use serde_json::Value;

pub enum Event {
    Log(String),
    Done(Result<Value, String>),
}

pub struct Job {
    pub events: Receiver<Event>,
    child: Arc<Mutex<Child>>,
}

impl Job {
    pub fn stop(&self) {
        let _ = self.child.lock().unwrap().kill();
    }
}

impl Drop for Job {
    fn drop(&mut self) {
        self.stop();
    }
}

/// The project folder: the nearest parent that holds the prepared environment.
pub fn find_root() -> Option<PathBuf> {
    let starts = [std::env::current_exe().ok(), std::env::current_dir().ok()];
    starts.into_iter().flatten().find_map(|start| {
        start
            .ancestors()
            .find(|p| p.join("pyproject.toml").is_file() && python(p).is_file())
            .map(Path::to_path_buf)
    })
}

pub fn python(root: &Path) -> PathBuf {
    let executable = if cfg!(windows) {
        "Scripts/python.exe"
    } else {
        "bin/python"
    };
    let local = root.join(".venv").join(executable);
    if !local.is_file()
        && let Some(env) = std::env::var_os("VIRTUAL_ENV")
    {
        return PathBuf::from(env).join(executable);
    }
    local
}

fn quiet(command: &mut Command) -> &mut Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
}

/// Whether video-factory is rendering, so the model would fight it for the GPU.
pub fn rendering() -> bool {
    if !cfg!(windows) {
        return false;
    }
    quiet(Command::new("tasklist").args(["/NH", "/FI", "IMAGENAME eq video-factory.exe"]))
        .output()
        .is_ok_and(|o| String::from_utf8_lossy(&o.stdout).contains("video-factory.exe"))
}

/// Start `python ARGS` in the project. `wake` is called after every event.
pub fn start(
    root: &Path,
    program: &Path,
    args: &[String],
    wake: impl Fn() + Send + Clone + 'static,
) -> Result<Job, String> {
    let mut command = Command::new(program);
    // A shared venv may have another worktree installed in editable mode.
    if program == python(root) && !program.starts_with(root) {
        command.env("PYTHONPATH", root.join("src"));
    }
    command
        .args(args)
        .current_dir(root)
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = quiet(&mut command)
        .spawn()
        .map_err(|e| format!("Не удалось запустить {}: {e}", program.display()))?;
    let stdout = child.stdout.take().unwrap();
    let stderr = child.stderr.take().unwrap();
    let child = Arc::new(Mutex::new(child));
    let (send, events) = channel();
    let shared = child.clone();
    thread::spawn(move || watch(stdout, stderr, &shared, &send, &wake));
    Ok(Job { events, child })
}

fn watch(
    mut stdout: impl Read + Send + 'static,
    stderr: impl Read,
    child: &Mutex<Child>,
    send: &Sender<Event>,
    wake: &(impl Fn() + Clone),
) {
    let output = thread::spawn(move || {
        let mut bytes = Vec::new();
        let _ = stdout.read_to_end(&mut bytes);
        String::from_utf8_lossy(&bytes).into_owned()
    });
    let mut last = String::new();
    let mut lines = BufReader::new(stderr);
    let mut bytes = Vec::new();
    while matches!(lines.read_until(b'\n', &mut bytes), Ok(n) if n > 0) {
        let line = String::from_utf8_lossy(&bytes).trim_end().to_owned();
        bytes.clear();
        if !line.trim().is_empty() {
            last.clone_from(&line);
            let _ = send.send(Event::Log(line));
            wake();
        }
    }
    let output = output.join().unwrap_or_default();
    // Both pipes are closed, so the process is exiting and the wait is short.
    let status = child.lock().unwrap().wait();
    let result = match status {
        Ok(s) if s.success() => {
            serde_json::from_str(&output).map_err(|e| format!("Непонятный ответ: {e}"))
        }
        Ok(_) if last.is_empty() => Err("Остановлено".into()),
        Ok(_) => Err(explain(&last)),
        Err(e) => Err(e.to_string()),
    };
    let _ = send.send(Event::Done(result));
    wake();
}

/// Unpack the JSON error line of video-factory. Other text is shown as is.
fn explain(line: &str) -> String {
    let parsed: Option<Value> = serde_json::from_str(line).ok();
    match parsed.as_ref().and_then(|v| v["errors"].as_array()) {
        Some(errors) => errors
            .iter()
            .map(|e| e.as_str().map_or_else(|| e.to_string(), str::to_owned))
            .collect::<Vec<_>>()
            .join("\n"),
        None => line.trim_start_matches("Error: ").to_owned(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};

    fn run(code: &str) -> Job {
        let root = find_root().expect("project environment");
        let args = ["-c".to_owned(), code.to_owned()];
        start(&root, &python(&root), &args, || {}).unwrap()
    }

    fn finish(job: &Job) -> (Vec<String>, Result<Value, String>) {
        let mut log = Vec::new();
        loop {
            match job.events.recv_timeout(Duration::from_secs(20)).unwrap() {
                Event::Log(line) => log.push(line),
                Event::Done(result) => return (log, result),
            }
        }
    }

    #[test]
    fn reports_progress_and_result() {
        let job = run("import sys; print('Сцена 1', file=sys.stderr); print('{\"a\": 1}')");
        let (log, result) = finish(&job);
        assert_eq!(log, ["Сцена 1"]);
        assert_eq!(result.unwrap()["a"], 1);
    }

    #[test]
    fn reports_the_reason_of_a_failure() {
        let (_, result) = finish(&run("import sys; sys.exit('Error: нет модели')"));
        assert_eq!(result.unwrap_err(), "нет модели");
        assert_eq!(explain(r#"{"errors": ["a", "b"]}"#), "a\nb");
    }

    #[test]
    fn stop_ends_the_python_process_too() {
        let file = std::env::temp_dir().join(format!("writer-ui-{}", std::process::id()));
        let code = format!(
            "import time\nwhile 1:\n open({:?}, 'a').write('x'); time.sleep(0.05)",
            file.to_string_lossy()
        );
        let job = run(&code);
        let size = || std::fs::metadata(&file).map_or(0, |m| m.len());
        let begun = Instant::now();
        while size() == 0 && begun.elapsed() < Duration::from_secs(10) {
            thread::sleep(Duration::from_millis(20));
        }
        assert!(size() > 0);
        job.stop();
        assert!(finish(&job).1.is_err());
        let stopped = size();
        thread::sleep(Duration::from_millis(400));
        assert_eq!(size(), stopped);
        std::fs::remove_file(&file).unwrap();
    }
}
