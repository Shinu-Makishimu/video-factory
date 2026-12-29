//! Addresses of the window. It listens on this computer only.

use std::collections::HashMap;
use std::convert::Infallible;
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime};

use axum::body::Body;
use axum::extract::{DefaultBodyLimit, Multipart, Path as Address, Request, State};
use axum::http::{HeaderMap, StatusCode, header};
use axum::middleware::{self, Next};
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use maud::{Markup, html};
use serde_json::{Value, json};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio_stream::StreamExt;
use tokio_stream::wrappers::BroadcastStream;
use tower_http::services::ServeFile;

use crate::factory::{Factory, plain};
use crate::jobs::{Job, Jobs, Kind};
use crate::project::{self, Project};
use crate::view;

const MEDIA: [&str; 12] =
    ["png", "jpg", "jpeg", "webp", "mp4", "mov", "mkv", "wav", "mp3", "flac", "ogg", "m4a"];
const PICTURES: [&str; 4] = ["png", "jpg", "jpeg", "webp"];
const FILMING: [Kind; 1] = [Kind::Film];

/// Turns paths from the reports of the factory into addresses.
pub struct Media {
    root: PathBuf,
    runs: PathBuf,
}

impl Media {
    pub fn url(&self, path: &str) -> Option<String> {
        let path = Path::new(path);
        let (base, rest) = path
            .strip_prefix(&self.runs)
            .map(|r| ("runs", r))
            .or_else(|_| path.strip_prefix(&self.root).map(|r| ("file", r)))
            .ok()?;
        path.is_file().then(|| format!("/{base}/{}", view::url(&rest.to_string_lossy())))
    }
}

struct Checked {
    changed: Option<SystemTime>,
    at: Instant,
    answer: Result<Value, String>,
}

pub struct App {
    factory: Factory,
    jobs: Arc<Jobs>,
    media: Media,
    /// Answers of the checker. The file decides when to ask again.
    checked: Mutex<HashMap<PathBuf, Checked>>,
    edits: tokio::sync::Mutex<()>,
    gpu: Mutex<Option<(Instant, String)>>,
    port: u16,
}

type Shared = State<Arc<App>>;

struct Failure(StatusCode, String);

impl From<String> for Failure {
    fn from(text: String) -> Self {
        Self(StatusCode::BAD_REQUEST, text)
    }
}

impl From<&str> for Failure {
    fn from(text: &str) -> Self {
        text.to_owned().into()
    }
}

impl IntoResponse for Failure {
    fn into_response(self) -> Response {
        (self.0, self.1).into_response()
    }
}

type Answer<T> = Result<T, Failure>;

/// Other sites open in the same browser must not reach the factory.
async fn guard(State(app): Shared, request: Request, next: Next) -> Response {
    if !from_here(request.headers(), app.port) {
        return (StatusCode::FORBIDDEN, "Только для этого компьютера").into_response();
    }
    next.run(request).await
}

fn from_here(headers: &HeaderMap, port: u16) -> bool {
    let local =
        |text: &str| ["127.0.0.1", "localhost"].iter().any(|h| text == format!("{h}:{port}"));
    let host = headers.get(header::HOST).and_then(|v| v.to_str().ok()).is_some_and(local);
    let origin = match headers.get(header::ORIGIN) {
        None => true,
        Some(value) => {
            value.to_str().ok().and_then(|o| o.strip_prefix("http://")).is_some_and(local)
        }
    };
    host && origin
}

async fn ask_ollama() -> Result<Vec<String>, String> {
    let address = std::env::var("FACTORY_OLLAMA").unwrap_or_else(|_| "127.0.0.1:11434".into());
    let talk = async {
        let mut stream = TcpStream::connect(&address).await?;
        // HTTP/1.0 gives a plain body that ends with the connection.
        stream
            .write_all(format!("GET /api/tags HTTP/1.0\r\nHost: {address}\r\n\r\n").as_bytes())
            .await?;
        let mut text = String::new();
        stream.read_to_string(&mut text).await?;
        Ok::<_, std::io::Error>(text)
    };
    let text = tokio::time::timeout(Duration::from_secs(2), talk)
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())?;
    let body = text.split_once("\r\n\r\n").map_or("", |(_, b)| b);
    let value: Value = serde_json::from_str(body).map_err(|e| e.to_string())?;
    let models = value["models"].as_array().into_iter().flatten();
    Ok(models.filter_map(|m| m["name"].as_str().map(str::to_owned)).collect())
}

impl App {
    fn project(&self, id: &str) -> Answer<Project> {
        Project::open(&self.factory.root, id).map_err(|e| Failure(StatusCode::NOT_FOUND, e))
    }

    fn settings_file(&self) -> PathBuf {
        self.factory.root.join("private/ui.json")
    }

    fn settings(&self) -> Value {
        project::read(&self.settings_file()).unwrap_or_else(|_| json!({}))
    }

    /// The saved file as the factory sees it, without waiting if nothing changed.
    async fn lint(&self, project: &Project) -> Result<Value, String> {
        if !project.file.is_file() {
            return Err("Сначала нужна режиссура".into());
        }
        self.lint_file(&project.file).await
    }

    async fn lint_file(&self, file: &Path) -> Result<Value, String> {
        let changed = file.metadata().and_then(|m| m.modified()).ok();
        if let Some(seen) = self.checked.lock().unwrap().get(file)
            && seen.changed == changed
            // The reason may be outside the file: a missing picture that is back.
            && (seen.answer.is_ok() || seen.at.elapsed() < Duration::from_secs(10))
        {
            return seen.answer.clone();
        }
        let answer = self.factory.lint(file).await;
        let seen = Checked { changed, at: Instant::now(), answer: answer.clone() };
        self.checked.lock().unwrap().insert(file.to_owned(), seen);
        answer
    }

    /// The run a film job is writing now, or the one its last report names.
    fn run_state(&self, lint: &Result<Value, String>, job: Option<&Job>) -> Option<Value> {
        if let Some(began) = job.filter(|j| j.active()).and_then(|j| j.began) {
            let newest = std::fs::read_dir(&self.media.runs)
                .ok()?
                .flatten()
                .map(|e| e.path())
                .filter(|p| {
                    p.file_name().is_some_and(|n| n.len() == 32) && p.join("status.json").is_file()
                })
                .filter_map(|p| Some((p.join("plan.json").metadata().ok()?.modified().ok()?, p)))
                .filter(|(time, _)| *time >= began)
                // The sound of the whole film is mixed as a second run of its own.
                .filter(|(_, p)| {
                    project::read(&p.join("plan.json")).is_ok_and(|plan| {
                        plan["source"].as_str().is_some_and(|s| !s.ends_with("score.json"))
                    })
                })
                .max()?;
            return project::read(&newest.1.join("status.json")).ok();
        }
        let folder = lint.as_ref().ok()?["folder"].as_str()?;
        let report = project::read(&Path::new(folder).join("report.json")).ok()?;
        let run = report["run_id"].as_str()?;
        project::read(&self.media.runs.join(run).join("status.json")).ok()
    }

    async fn gpu(&self) -> String {
        if let Some((at, text)) = &*self.gpu.lock().unwrap()
            && at.elapsed() < Duration::from_secs(3)
        {
            return text.clone();
        }
        let mut command = tokio::process::Command::new("nvidia-smi");
        command.args([
            "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
            "--format=csv,noheader,nounits",
        ]);
        #[cfg(windows)]
        command.creation_flags(0x0800_0000);
        let output = tokio::time::timeout(Duration::from_secs(3), command.output()).await;
        let text = match output {
            Ok(Ok(out)) if out.status.success() => {
                String::from_utf8_lossy(&out.stdout).into_owned()
            }
            _ => String::new(),
        };
        let parts: Vec<f64> = text
            .lines()
            .next()
            .unwrap_or("")
            .split(',')
            .filter_map(|p| p.trim().parse().ok())
            .collect();
        let text = match parts[..] {
            [load, used, total, heat] => {
                format!(
                    "Видеокарта {load:.0}% · {:.0} из {:.0} ГБ · {heat:.0}°",
                    used / 1024.0,
                    total / 1024.0
                )
            }
            _ => String::new(),
        };
        *self.gpu.lock().unwrap() = Some((Instant::now(), text.clone()));
        text
    }
}

async fn home(State(app): Shared) -> Markup {
    view::home::render(&project::list(&app.factory.root))
}

async fn plot(State(app): Shared, Address(id): Address<String>) -> Answer<Markup> {
    let project = app.project(&id)?;
    let models = ask_ollama().await.unwrap_or_default();
    let settings = app.settings();
    let job = app.jobs.latest(&id, &[Kind::Rewrite, Kind::Write]);
    Ok(view::plot::render(
        &project,
        &models,
        settings["model"].as_str().unwrap_or_default(),
        job.as_ref(),
    ))
}

async fn plot_part(State(app): Shared, Address(id): Address<String>) -> Answer<Markup> {
    let project = app.project(&id)?;
    Ok(view::plot::part(&project, app.jobs.latest(&id, &[Kind::Rewrite, Kind::Write]).as_ref()))
}

async fn direction(State(app): Shared, Address(id): Address<String>) -> Answer<Markup> {
    Ok(view::direction::render(&app.project(&id)?))
}

async fn board_markup(app: &App, project: &Project) -> Markup {
    let lint = app.lint(project).await;
    // Filming draws the missing keyframes too.
    let job = app.jobs.latest(&project.id, &[Kind::Storyboard, Kind::Film]);
    view::board::part(&lint, &app.media, job.as_ref())
}

async fn board(State(app): Shared, Address(id): Address<String>) -> Answer<Markup> {
    let project = app.project(&id)?;
    let inside = board_markup(&app, &project).await;
    Ok(view::board::render(&project, app.settings()["takes"].as_u64().unwrap_or(4), inside))
}

async fn board_part(State(app): Shared, Address(id): Address<String>) -> Answer<Markup> {
    Ok(board_markup(&app, &app.project(&id)?).await)
}

async fn shoot_markup(app: &App, project: &Project) -> Markup {
    let lint = app.lint(project).await;
    let job = app.jobs.latest(&project.id, &FILMING);
    let state = app.run_state(&lint, job.as_ref());
    view::shoot::part(&lint, &app.media, job.as_ref(), state.as_ref())
}

async fn shoot(State(app): Shared, Address(id): Address<String>) -> Answer<Markup> {
    let project = app.project(&id)?;
    let inside = shoot_markup(&app, &project).await;
    Ok(view::shoot::render(&project, &app.settings(), inside))
}

async fn shoot_part(State(app): Shared, Address(id): Address<String>) -> Answer<Markup> {
    Ok(shoot_markup(&app, &app.project(&id)?).await)
}

async fn queue(State(app): Shared) -> Markup {
    view::work::queue(view::work::queue_part(&app.jobs.all(), app.jobs.busy_elsewhere()))
}

async fn queue_part(State(app): Shared) -> Markup {
    view::work::queue_part(&app.jobs.all(), app.jobs.busy_elsewhere())
}

async fn status(State(app): Shared) -> Markup {
    let active = app.jobs.all().into_iter().filter(Job::active).collect::<Vec<_>>();
    let gpu = app.gpu().await;
    html! {
        @if let Some(job) = active.first() {
            a.badge.run href="/queue" { (job.kind.title()) ": " (job.title) @if active.len() > 1 { " +" (active.len() - 1) } }
        } @else if app.jobs.busy_elsewhere() { span.badge.wait { "Идёт съёмка вне окна" } }
        span.muted { (gpu) }
    }
}

async fn films(State(app): Shared) -> Markup {
    let entries =
        std::fs::read_dir(app.media.runs.join("productions")).into_iter().flatten().flatten();
    let mut list: Vec<_> = entries
        .filter_map(|e| {
            let file = e.path().join("report.json");
            let time = file.metadata().ok()?.modified().ok()?;
            let report = project::read(&file).ok().filter(view::work::has_film)?;
            let frames = project::read(&e.path().join("storyboard.json")).unwrap_or_default();
            let mut frames = frames.as_array().into_iter().flatten();
            // Empty sets go first and say little about the film.
            let frame = frames.find(|f| f["id"].as_str().is_some_and(|id| !id.starts_with("set.")));
            let poster = frame.and_then(|f| app.media.url(f["path"].as_str()?));
            Some((time, (e.file_name().to_string_lossy().into_owned(), report, poster)))
        })
        .collect();
    list.sort_by_key(|(time, _)| std::cmp::Reverse(*time));
    view::work::films(&list.into_iter().map(|(_, film)| film).collect::<Vec<_>>())
}

async fn settings(State(app): Shared) -> Markup {
    let models = ask_ollama().await.unwrap_or_default();
    view::work::settings(&app.factory.root, &models, &app.settings())
}

async fn save_settings(State(app): Shared, Json(change): Json<Value>) -> Answer<()> {
    let _turn = app.edits.lock().await;
    let mut settings = app.settings();
    for (key, value) in change.as_object().into_iter().flatten() {
        let fits = match key.as_str() {
            "model" => value.is_string(),
            "out" => value
                .as_str()
                .is_some_and(|p| p.trim().is_empty() || Path::new(p.trim()).is_absolute()),
            "takes" => value.as_u64().is_some_and(|n| (1..=8).contains(&n)),
            "retries" => value.as_u64().is_some_and(|n| n <= 3),
            _ => false,
        };
        if !fits {
            return Err(match key.as_str() {
                "out" => "Укажите полный путь к папке",
                _ => "Такое значение не подходит",
            }
            .into());
        }
        settings[key] = value.clone();
    }
    std::fs::create_dir_all(app.factory.root.join("private")).map_err(|e| e.to_string())?;
    Ok(project::write(&app.settings_file(), &project::pretty(&settings))?)
}

async fn doctor(State(app): Shared) -> Markup {
    let args = ["doctor".to_owned()];
    let run = app.factory.run("video_factory", &args);
    let answer = tokio::time::timeout(Duration::from_secs(90), run)
        .await
        .unwrap_or_else(|_| Err("Проверка не ответила за полторы минуты".into()));
    view::work::doctor(&answer)
}

async fn create(State(app): Shared, Json(form): Json<Value>) -> Answer<Json<Value>> {
    let title = form["title"].as_str().unwrap_or_default().trim();
    if title.is_empty() {
        return Err("Дайте фильму название".into());
    }
    let project =
        Project::create(&app.factory.root, title, form["plot"].as_str().unwrap_or_default())?;
    Ok(Json(json!({"go": view::link("plot", &project.id)})))
}

async fn copy(State(app): Shared, Json(form): Json<Value>) -> Answer<Json<Value>> {
    let source = form["source"].as_str().unwrap_or_default().trim().trim_matches('"');
    let source = app.factory.root.join(source);
    let project = Project::duplicate(&app.factory.root, &source)?;
    Ok(Json(json!({"go": view::link("direction", &project.id)})))
}

async fn save_plot(
    State(app): Shared,
    Address(id): Address<String>,
    Json(form): Json<Value>,
) -> Answer<()> {
    let _turn = app.edits.lock().await;
    let project = app.project(&id)?;
    if let Some(text) = form["plot"].as_str() {
        project::write(&project.plot_file(), text)?;
    }
    let mut notes = project.notes();
    for key in ["format", "seconds", "review", "pictures"] {
        if let Some(value) = form.get(key) {
            notes[key] = value.clone();
        }
    }
    Ok(project.save_notes(&notes)?)
}

async fn own_plot(State(app): Shared, Address(id): Address<String>) -> Answer<()> {
    let project = app.project(&id)?;
    std::fs::rename(project.own_plot_file(), project.plot_file())
        .map_err(|e| Failure::from(e.to_string()))
}

async fn received(mut form: Multipart) -> Answer<(String, Vec<u8>)> {
    let field = form.next_field().await.map_err(|e| e.to_string())?.ok_or("Нет файла")?;
    let name = field.file_name().unwrap_or("file").to_owned();
    let bytes = field.bytes().await.map_err(|e| e.to_string())?;
    let kind = Path::new(&name).extension().unwrap_or_default().to_string_lossy().to_lowercase();
    if !MEDIA.contains(&kind.as_str()) {
        return Err(format!("{name}: нужна картинка PNG, JPG, WebP или звук").into());
    }
    Ok((name, bytes.to_vec()))
}

async fn picture(
    State(app): Shared,
    Address(id): Address<String>,
    form: Multipart,
) -> Answer<Markup> {
    let project = app.project(&id)?;
    let (name, bytes) = received(form).await?;
    let path = Path::new(&name);
    let kind = path.extension().unwrap_or_default().to_string_lossy().to_lowercase();
    if !PICTURES.contains(&kind.as_str()) {
        return Err(format!("{name}: нужна картинка PNG, JPG или WebP").into());
    }
    let title = path.file_stem().unwrap_or_default().to_string_lossy().replace('=', " ");
    let file = project.keep(&name, &bytes)?;
    Ok(view::plot::picture(&id, &json!({"file": file, "name": title, "kind": "character"})))
}

async fn upload(
    State(app): Shared,
    Address(id): Address<String>,
    form: Multipart,
) -> Answer<String> {
    let project = app.project(&id)?;
    let (name, bytes) = received(form).await?;
    Ok(project.keep(&name, &bytes)?)
}

async fn edit(
    State(app): Shared,
    Address(id): Address<String>,
    Json(edit): Json<Value>,
) -> Answer<Markup> {
    let _turn = app.edits.lock().await;
    let doc = app.project(&id)?.edit(&edit)?;
    Ok(view::direction::editor(&doc))
}

async fn raw(
    State(app): Shared,
    Address(id): Address<String>,
    Json(form): Json<Value>,
) -> Answer<()> {
    let _turn = app.edits.lock().await;
    let project = app.project(&id)?;
    let text = form["text"].as_str().unwrap_or_default();
    let doc: Value = serde_json::from_str(text)
        .map_err(|e| format!("Ошибка в JSON, строка {}: {e}", e.line()))?;
    if !doc["shots"].is_array() || !doc["setups"].is_object() {
        return Err("В режиссуре нужны setups и shots".into());
    }
    Ok(project::write(&project.draft_file(), &project::pretty(&doc))?)
}

async fn check(State(app): Shared, Address(id): Address<String>) -> Answer<Markup> {
    let project = app.project(&id)?;
    let file = if project.dirty() { project.draft_file() } else { project.file.clone() };
    Ok(view::direction::verdict(&app.lint_file(&file).await))
}

/// Only a file the factory accepts replaces the old one.
async fn save(State(app): Shared, Address(id): Address<String>) -> Answer<Markup> {
    let _turn = app.edits.lock().await;
    let project = app.project(&id)?;
    if project.dirty() {
        app.lint_file(&project.draft_file()).await?;
        project.replace(&project.draft_file())?;
    }
    Ok(view::direction::verdict(&app.lint_file(&project.file).await))
}

async fn discard(State(app): Shared, Address(id): Address<String>) -> Answer<()> {
    let _turn = app.edits.lock().await;
    Ok(app.project(&id)?.discard()?)
}

async fn back(State(app): Shared, Address(id): Address<String>) -> Answer<()> {
    let _turn = app.edits.lock().await;
    Ok(app.project(&id)?.bring_back()?)
}

fn writer_args(project: &Project, kind: Kind, model: &str) -> Result<Vec<String>, String> {
    if project.plot().trim().is_empty() {
        return Err("Напишите сюжет".into());
    }
    let notes = project.notes();
    let out = if kind == Kind::Rewrite { project.rewritten_file() } else { project.fresh_file() };
    let mut args: Vec<String> =
        vec!["--story-file".into(), project.plot_file().display().to_string()];
    args.extend(["--out".into(), out.display().to_string(), "--force".into()]);
    args.extend(["--format".into(), notes["format"].as_str().unwrap_or("16:9").into()]);
    if let Some(seconds) = notes["seconds"].as_u64() {
        args.extend(["--duration".into(), seconds.to_string()]);
    }
    if !model.is_empty() {
        args.extend(["--model".into(), model.into()]);
    }
    if kind == Kind::Rewrite {
        args.push("--rewrite".into());
    } else if notes["review"] == false {
        args.push("--no-review".into());
    }
    let mut names = Vec::new();
    for item in notes["pictures"].as_array().into_iter().flatten() {
        let name = item["name"].as_str().unwrap_or_default().trim();
        let file = item["file"].as_str().unwrap_or_default();
        if name.is_empty() || name.contains('=') {
            return Err("У каждой картинки должно быть имя без знака «=»".into());
        }
        if names.contains(&name) {
            return Err(format!("Имя «{name}» повторяется"));
        }
        names.push(name);
        let option = match item["kind"].as_str() {
            Some("background") => "--background",
            Some("prop") => "--prop",
            _ => "--character",
        };
        args.extend([option.into(), format!("{name}={}", project.folder().join(file).display())]);
    }
    if names.len() > 9 {
        return Err("Можно не больше девяти картинок".into());
    }
    Ok(args)
}

async fn run(State(app): Shared, Address((what, id)): Address<(String, String)>) -> Answer<()> {
    let project = app.project(&id)?;
    let settings = app.settings();
    let kind = match what.as_str() {
        "rewrite" => Kind::Rewrite,
        "write" => Kind::Write,
        "storyboard" => Kind::Storyboard,
        "film" => Kind::Film,
        _ => return Err("Неизвестное задание".into()),
    };
    let args = match kind {
        Kind::Rewrite | Kind::Write => {
            writer_args(&project, kind, settings["model"].as_str().unwrap_or_default())?
        }
        Kind::Storyboard | Kind::Film => {
            // A mistake found now does not wait for its turn in the queue.
            app.checked.lock().unwrap().remove(&project.file);
            app.lint(&project).await?;
            let mut args: Vec<String> = vec!["direct".into(), project.file.display().to_string()];
            args.extend(["--takes".into(), settings["takes"].as_u64().unwrap_or(4).to_string()]);
            if kind == Kind::Storyboard {
                args.extend(["--until".into(), "storyboard".into()]);
            } else {
                args.extend([
                    "--retries".into(),
                    settings["retries"].as_u64().unwrap_or(2).to_string(),
                ]);
                if let Some(out) = settings["out"].as_str().map(str::trim).filter(|o| !o.is_empty())
                {
                    args.extend(["--out".into(), out.into()]);
                }
            }
            args
        }
    };
    app.jobs.add(&project, kind, args)?;
    Ok(())
}

async fn stop(State(app): Shared, Address(id): Address<u64>) {
    app.jobs.stop(id).await;
}

fn report(app: &App, name: &str) -> Answer<PathBuf> {
    let one = Path::new(name).components().all(|c| matches!(c, Component::Normal(_)));
    if !one || name.contains(['/', '\\']) {
        return Err("Неверное имя".into());
    }
    let report = project::read(&app.media.runs.join("productions").join(name).join("report.json"))?;
    let film = view::shoot::film_of(&report)
        .ok_or(Failure(StatusCode::NOT_FOUND, "Файла фильма уже нет".into()))?;
    Ok(PathBuf::from(film))
}

async fn reveal(State(app): Shared, Address(name): Address<String>) -> Answer<()> {
    let film = report(&app, &name)?;
    let mut command = if cfg!(windows) {
        let mut c = std::process::Command::new("explorer");
        c.arg("/select,").arg(&film);
        c
    } else {
        let mut c = std::process::Command::new("xdg-open");
        c.arg(film.parent().unwrap_or(&film));
        c
    };
    command.spawn().map_err(|e| e.to_string())?;
    Ok(())
}

async fn send(path: &Path, request: Request) -> Response {
    let Ok(answer) = ServeFile::new(path).try_call(request).await else {
        return StatusCode::NOT_FOUND.into_response();
    };
    answer.map(Body::new)
}

async fn film(
    State(app): Shared,
    Address(name): Address<String>,
    request: Request,
) -> Answer<Response> {
    Ok(send(&report(&app, &name)?, request).await)
}

/// Give out pictures, films and sounds of one folder, nothing else.
async fn media(base: &Path, rest: &str, allowed: Option<&[&str]>, request: Request) -> Response {
    let path = Path::new(rest);
    let first = path.components().next().map(|c| c.as_os_str().to_string_lossy().into_owned());
    let kind = path.extension().unwrap_or_default().to_string_lossy().to_lowercase();
    let safe = path.components().all(|c| matches!(c, Component::Normal(_)))
        && MEDIA.contains(&kind.as_str())
        && allowed.is_none_or(|a| first.is_some_and(|f| a.contains(&f.as_str())));
    // A link inside the folder must not lead out of it.
    match plain(&base.join(path)) {
        Ok(full) if safe && full.starts_with(base) => send(&full, request).await,
        _ => StatusCode::NOT_FOUND.into_response(),
    }
}

async fn file(State(app): Shared, Address(rest): Address<String>, request: Request) -> Response {
    media(&app.factory.root, &rest, Some(&["private", "examples", "runs"]), request).await
}

async fn runs(State(app): Shared, Address(rest): Address<String>, request: Request) -> Response {
    media(&app.media.runs, &rest, None, request).await
}

async fn events(State(app): Shared) -> impl IntoResponse {
    let stream = BroadcastStream::new(app.jobs.changed.subscribe())
        .map(|_| Ok::<_, Infallible>(Event::default().event("change").data("")));
    Sse::new(stream).keep_alive(KeepAlive::default())
}

fn asset(kind: &'static str, text: &'static str) -> Response {
    ([(header::CONTENT_TYPE, kind), (header::CACHE_CONTROL, "no-cache")], text).into_response()
}

pub fn router(app: Arc<App>) -> Router {
    Router::new()
        .route("/", get(home))
        .route("/films", get(films))
        .route("/queue", get(queue))
        .route("/settings", get(settings))
        .route("/p/plot/{*id}", get(plot))
        .route("/p/direction/{*id}", get(direction))
        .route("/p/board/{*id}", get(board))
        .route("/p/shoot/{*id}", get(shoot))
        .route("/part/status", get(status))
        .route("/part/queue", get(queue_part))
        .route("/part/plot/{*id}", get(plot_part))
        .route("/part/board/{*id}", get(board_part))
        .route("/part/shoot/{*id}", get(shoot_part))
        .route("/events", get(events))
        .route("/api/new", post(create))
        .route("/api/copy", post(copy))
        .route("/api/settings", post(save_settings))
        .route("/api/doctor", post(doctor))
        .route("/api/plot/{*id}", post(save_plot))
        .route("/api/own-plot/{*id}", post(own_plot))
        .route("/api/picture/{*id}", post(picture))
        .route("/api/upload/{*id}", post(upload))
        .route("/api/edit/{*id}", post(edit))
        .route("/api/raw/{*id}", post(raw))
        .route("/api/check/{*id}", post(check))
        .route("/api/save/{*id}", post(save))
        .route("/api/discard/{*id}", post(discard))
        .route("/api/back/{*id}", post(back))
        .route("/api/run/{what}/{*id}", post(run))
        .route("/api/stop/{id}", post(stop))
        .route("/api/reveal/{name}", post(reveal))
        .route("/film/{name}", get(film))
        .route("/file/{*path}", get(file))
        .route("/runs/{*path}", get(runs))
        .route(
            "/app.css",
            get(async || asset("text/css; charset=utf-8", include_str!("../assets/app.css"))),
        )
        .route(
            "/app.js",
            get(async || asset("text/javascript; charset=utf-8", include_str!("../assets/app.js"))),
        )
        .layer(DefaultBodyLimit::max(64 << 20))
        .layer(middleware::from_fn_with_state(app.clone(), guard))
        .with_state(app)
}

fn build(factory: Factory, port: u16) -> Arc<App> {
    let config = project::read(&factory.root.join("factory.local.json")).unwrap_or_default();
    let runs = factory.root.join(config["runs"].as_str().unwrap_or("runs"));
    let _ = std::fs::create_dir_all(&runs);
    let runs = plain(&runs).unwrap_or(runs);
    Arc::new(App {
        jobs: Jobs::new(&factory.root),
        media: Media { root: factory.root.clone(), runs },
        factory,
        checked: Mutex::default(),
        edits: tokio::sync::Mutex::default(),
        gpu: Mutex::default(),
        port,
    })
}

/// Ctrl+C or the closed console window.
async fn closing() {
    #[cfg(windows)]
    if let Ok(mut window) = tokio::signal::windows::ctrl_close() {
        tokio::select! {
            _ = window.recv() => {}
            _ = tokio::signal::ctrl_c() => {}
        }
        return;
    }
    let _ = tokio::signal::ctrl_c().await;
}

pub async fn serve(factory: Factory, listener: TcpListener, port: u16) -> Result<(), String> {
    let app = build(factory, port);
    tokio::spawn(app.jobs.clone().work(app.factory.clone()));
    let server = axum::serve(listener, router(app.clone())).into_future();
    tokio::select! {
        ended = server => ended.map_err(|e| e.to_string())?,
        // Open pages keep their event streams, so there is nothing to wait for.
        () = closing() => {}
    }
    app.jobs.stop_all().await;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tower::ServiceExt;

    async fn get(path: &str, host: &str, origin: Option<&str>) -> StatusCode {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().to_owned();
        let app = build(Factory::find(Some(root)).unwrap(), 80);
        let mut request = Request::builder().uri(path).header("host", host);
        if let Some(origin) = origin {
            request = request.header("origin", origin);
        }
        router(app).oneshot(request.body(Body::empty()).unwrap()).await.unwrap().status()
    }

    #[tokio::test]
    async fn strangers_are_turned_away() {
        assert_eq!(get("/", "127.0.0.1:80", None).await, StatusCode::OK);
        assert_eq!(get("/", "evil.example", None).await, StatusCode::FORBIDDEN);
        assert_eq!(
            get("/", "127.0.0.1:80", Some("http://evil.example")).await,
            StatusCode::FORBIDDEN
        );
    }

    #[tokio::test]
    async fn only_media_leaves_the_folders() {
        for path in [
            "/file/pyproject.toml",
            "/file/examples/direction.json",
            "/file/..%2Fsecret.png",
            "/runs/..%2Fexamples%2Fa.png",
            "/film/..%2Fx",
            "/p/plot/..%2Fx.json",
        ] {
            assert_ne!(get(path, "localhost:80", None).await, StatusCode::OK, "{path}");
        }
    }
}
