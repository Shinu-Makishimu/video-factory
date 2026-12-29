//! Pages are written on the server. The script only sends edits and swaps ready parts.

pub mod board;
pub mod direction;
pub mod home;
pub mod plot;
pub mod shoot;
pub mod work;

use maud::{DOCTYPE, Markup, html};

use crate::jobs::{Job, State};
use crate::project::Project;

pub fn page(title: &str, here: &str, body: Markup) -> Markup {
    html! {
        (DOCTYPE)
        html lang="ru" {
            head {
                meta charset="utf-8";
                meta name="viewport" content="width=device-width, initial-scale=1";
                title { (title) " · Video Factory" }
                link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><circle cx='8' cy='8' r='6' fill='%23d9482b'/></svg>";
                link rel="stylesheet" href="/app.css";
                script src="/app.js" defer {}
            }
            body {
                header.top {
                    a.brand href="/" { span.rec {} "Video Factory" }
                    nav aria-label="Разделы" {
                        @for (href, name) in [("/", "Проекты"), ("/films", "Фильмы"), ("/queue", "Очередь"), ("/settings", "Настройки")] {
                            a href=(href) aria-current=[(href == here).then_some("page")] { (name) }
                        }
                    }
                    div.status data-live="/part/status" data-poll="5000" {}
                }
                main { (body) }
                div #toast role="status" aria-live="polite" {}
            }
        }
    }
}

pub fn project_page(project: &Project, tab: &str, body: Markup) -> Markup {
    let title = project.title();
    let inner = html! {
        div.project data-id=(project.id) {
            div.head {
                h1 { (title) }
                p.path { (project.id) }
            }
            nav.tabs aria-label="Этапы" {
                @for (key, name) in [("plot", "1. Сюжет"), ("direction", "2. Режиссура"), ("board", "3. Раскадровка"), ("shoot", "4. Съёмка")] {
                    a href=(link(key, &project.id)) aria-current=[(key == tab).then_some("page")] { (name) }
                }
            }
            (body)
        }
    };
    page(&title, "", inner)
}

/// Escape a path for an address, one part at a time.
pub fn url(path: &str) -> String {
    let mut out = String::new();
    for byte in path.replace('\\', "/").bytes() {
        match byte {
            b'a'..=b'z' | b'A'..=b'Z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'/' => {
                out.push(byte as char)
            }
            _ => out.push_str(&format!("%{byte:02X}")),
        }
    }
    out
}

pub fn link(tab: &str, id: &str) -> String {
    format!("/p/{tab}/{}", url(id))
}

pub fn time(seconds: u64) -> String {
    format!("{}:{:02}", seconds / 60, seconds % 60)
}

pub fn state(job: &Job) -> Markup {
    let (class, text) = match &job.state {
        State::Waiting => ("wait", "В очереди"),
        State::Running => ("run", "Идёт"),
        State::Done => ("done", "Готово"),
        State::Failed(_) => ("fail", "Ошибка"),
        State::Stopped => ("stop", "Остановлено"),
    };
    html! { span.badge.(class) { (text) } }
}

/// What a job is doing now, with its journal and the way to stop it.
pub fn progress(job: Option<&Job>) -> Markup {
    let Some(job) = job else { return html! {} };
    let spent = job.took.or_else(|| job.clock.map(|c| c.elapsed()));
    html! {
        section.job aria-label=(job.kind.title()) {
            div.row {
                strong { (job.kind.title()) }
                (state(job))
                @if let Some(spent) = spent { span.muted { (time(spent.as_secs())) } }
                @if job.active() {
                    button.quiet data-post=(format!("/api/stop/{}", job.id)) { "Остановить" }
                }
            }
            @if let State::Failed(reason) = &job.state { pre.error role="alert" { (reason) } }
            @if !job.log.is_empty() {
                @if job.active() { p.muted { (job.log.last().unwrap()) } }
                details data-key="log" { summary { "Журнал" } pre.log { (job.log.join("\n")) } }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn addresses_survive_any_name() {
        assert_eq!(super::url("a b/я#?.json"), "a%20b/%D1%8F%23%3F.json");
        assert_eq!(super::time(125), "2:05");
    }
}
