use std::path::Path;

use maud::{Markup, html};
use serde_json::Value;

use super::{progress, project_page, url};
use crate::jobs::Job;
use crate::project::{Project, read};
use crate::server::Media;

fn answers(row: &Value) -> Markup {
    let list: Vec<&Value> = row["answers"].as_array().into_iter().flatten().collect();
    html! {
        @if !list.is_empty() {
            ul.answers {
                @for a in list {
                    li.(if a["passed"] == true { "pass" } else { "miss" }) title=(a["reason"].as_str().unwrap_or_default()) {
                        (if a["passed"] == true { "✓ " } else { "✕ " }) (a["ask"].as_str().unwrap_or_default())
                        @if a["passed"] != true { " — " (said(&a["answer"])) ", нужно " (said(&a["expected"])) }
                    }
                }
            }
        }
    }
}

pub fn said(value: &Value) -> String {
    match value {
        Value::Bool(true) => "да".into(),
        Value::Bool(false) => "нет".into(),
        other => other.to_string(),
    }
}

fn rows(folder: &Path) -> Vec<Value> {
    match read(&folder.join("storyboard.json")) {
        Ok(Value::Array(rows)) => rows,
        _ => Vec::new(),
    }
}

fn grid(rows: &[Value], media: &Media) -> Markup {
    html! {
        ul.board {
            @for row in rows {
                @let name = row["id"].as_str().unwrap_or("?");
                @let path = row["path"].as_str().unwrap_or_default();
                li.weak[row["ok"] == false] {
                    @match media.url(path) {
                        Some(src) => button.shot data-zoom=(src) aria-label=(format!("Увеличить {name}")) { img src=(src) alt=(name) loading="lazy"; },
                        None => div.missing { "Картинки нет на диске" },
                    }
                    div.caption {
                        strong { (name) }
                        @match row["ok"].as_bool() {
                            Some(true) => span.badge.done { "Проверен" },
                            Some(false) => span.badge.fail { "Посмотрите" },
                            None => span.badge { "Без проверки" },
                        }
                    }
                    (answers(row))
                }
            }
        }
    }
}

pub fn part(lint: &Result<Value, String>, media: &Media, job: Option<&Job>) -> Markup {
    let folder = lint.as_ref().ok().and_then(|l| l["folder"].as_str()).map(Path::new);
    let planned = lint.as_ref().ok().and_then(|l| l["keyframes"].as_array()).map_or(0, Vec::len);
    let (cast, frames) = folder.map_or_else(Default::default, |f| (rows(&f.join("cast")), rows(f)));
    let weak = frames.iter().filter(|r| r["ok"] == false).count();
    html! {
        (progress(job))
        @if let Err(reason) = lint { pre.error role="alert" { (reason) } }
        @if cast.is_empty() && frames.is_empty() {
            div.empty { p { "Кадров пока нет. Нарисуйте раскадровку: это намного быстрее съёмки, и ошибки видны сразу." } }
        } @else {
            @if !cast.is_empty() { h2 { "Герои" } (grid(&cast, media)) }
            h2 { "Кадры" }
            p.muted { "Нарисовано " (frames.len()) " из " (planned) @if weak > 0 { ". Не прошли проверку: " (weak) } }
            (grid(&frames, media))
        }
    }
}

pub fn render(project: &Project, takes: u64, inside: Markup) -> Markup {
    let body = html! {
        div.bar {
            label.field.short { span { "Попыток на кадр" } input type="number" min="1" max="8" value=(takes) data-setting="takes"; }
            button.primary data-run="storyboard" { "Нарисовать раскадровку" }
            a href=(super::link("shoot", &project.id)) { "Кадры хороши, к съёмке →" }
        }
        @if project.dirty() { p.bad { "Есть несохранённые правки режиссуры, в раскадровку они не попадут." } }
        div data-live=(format!("/part/board/{}", url(&project.id))) { (inside) }
        dialog #zoom { img alt=""; button.quiet autofocus { "Закрыть" } }
    };
    project_page(project, "board", body)
}
