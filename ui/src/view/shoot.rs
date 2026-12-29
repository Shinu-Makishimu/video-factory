use std::path::Path;

use maud::{Markup, html};
use serde_json::Value;

use super::board::said;
use super::{progress, project_page, url};
use crate::jobs::Job;
use crate::project::{Project, read};
use crate::server::Media;

fn faults(scene: &Value) -> Vec<String> {
    let mut list: Vec<String> = scene["semantic"]["results"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|r| r["passed"] == false)
        .map(|r| {
            let ask = r["ask"].as_str().unwrap_or_default();
            format!(
                "{ask} — {}, нужно {} ({} с)",
                said(&r["answer"]),
                said(&r["expected"]),
                r["seconds"]
            )
        })
        .collect();
    if scene["speech"]["failed_must"].as_u64().unwrap_or(0) > 0 {
        list.push("Речь не совпала со сценарием".into());
    }
    list.extend(
        scene["unavailable"]
            .as_object()
            .into_iter()
            .flatten()
            .map(|(k, v)| format!("Проверка {k} недоступна: {}", v.as_str().unwrap_or_default())),
    );
    list
}

fn takes(state: &Value, shots: &[Value], media: &Media, running: bool) -> Markup {
    let single = [state.clone()];
    let scenes: &[Value] = match state["scenes"].as_array() {
        Some(scenes) => scenes,
        None if state["master"].is_string() => &single,
        None => &[],
    };
    html! {
        ol.takes {
            @for (i, shot) in shots.iter().enumerate() {
                @let id = shot["id"].as_str().unwrap_or("?");
                @let scene = scenes.get(i);
                li {
                    div.caption {
                        strong { (id) }
                        span.muted { (shot["seconds"]) " с" }
                        @match scene {
                            Some(s) if s["continuity"]["blocked"] == true => span.badge.fail { "Посмотрите" },
                            Some(_) => span.badge.done { "Снят" },
                            None if running && i == scenes.len() => span.badge.run { "Снимается, дубль " (state["attempt"].as_u64().unwrap_or(0) + 1) },
                            None => span.badge.wait { "Не снят" },
                        }
                        @if let Some(count) = scene.and_then(|s| s["attempts"].as_array()).map(Vec::len) { span.muted { "дублей: " (count) } }
                    }
                    @if let Some(scene) = scene {
                        @if let Some(src) = scene["final"].as_str().or(scene["master"].as_str()).and_then(|p| media.url(p)) {
                            video src=(src) controls preload="none" aria-label=(format!("Шот {id}")) {}
                        }
                        @let list = faults(scene);
                        @if !list.is_empty() { ul.answers { @for fault in list { li.miss { "✕ " (fault) } } } }
                    }
                }
            }
        }
    }
}

fn summary(report: &Value) -> Markup {
    let count = |key: &str| report[key].as_array().map_or(0, Vec::len);
    html! {
        dl.facts {
            dt { "Длина" } dd { (report["seconds"]) " с" }
            dt { "Слабые шоты" } dd { @if count("weak_shots") == 0 { "нет" } @else { @for s in report["weak_shots"].as_array().into_iter().flatten() { (s.as_str().unwrap_or_default()) " " } } }
            dt { "Озвучено действий" } dd { (count("foley")) }
            dt { "Немые действия" } dd { @if count("mute_beats") == 0 { "нет" } @else { @for m in report["mute_beats"].as_array().into_iter().flatten() { (m["shot"].as_str().unwrap_or_default()) " №" (m["beat"]) " " } } }
            dt { "Фон выровнен" } dd { "действий: " (count("levels")) }
        }
    }
}

pub fn film_of(report: &Value) -> Option<&str> {
    report["film"].as_str().filter(|f| Path::new(f).is_file())
}

pub fn part(
    lint: &Result<Value, String>,
    media: &Media,
    job: Option<&Job>,
    state: Option<&Value>,
) -> Markup {
    let folder = lint.as_ref().ok().and_then(|l| l["folder"].as_str()).map(Path::new);
    let report = folder.and_then(|f| read(&f.join("report.json")).ok());
    let running = job.is_some_and(Job::active);
    let shots =
        lint.as_ref().ok().and_then(|l| l["shots"].as_array()).map_or(&[][..], Vec::as_slice);
    html! {
        (progress(job))
        @if let Err(reason) = lint { pre.error role="alert" { (reason) } }
        @if let Some(report) = report.as_ref().filter(|r| !running && film_of(r).is_some()) {
            section.film {
                h2 { "Фильм" }
                video #film src=(format!("/film/{}", url(&folder.and_then(Path::file_name).unwrap_or_default().to_string_lossy()))) controls preload="metadata" aria-label="Готовый фильм" {}
                (summary(report))
                p.path { (film_of(report).unwrap_or_default()) }
                button.quiet data-post=(format!("/api/reveal/{}", url(&folder.and_then(Path::file_name).unwrap_or_default().to_string_lossy()))) { "Показать в папке" }
            }
        }
        @if !shots.is_empty() {
            h2 { "Шоты" }
            (takes(state.unwrap_or(&Value::Null), shots, media, running))
        }
    }
}

pub fn render(project: &Project, settings: &Value, inside: Markup) -> Markup {
    let body = html! {
        div.bar {
            label.field.short { span { "Пересъёмок на шот" } input type="number" min="0" max="3" value=(settings["retries"].as_u64().unwrap_or(2)) data-setting="retries"; }
            label.field.wide { span { "Куда положить фильм" } input type="text" value=(settings["out"].as_str().unwrap_or_default()) data-setting="out" placeholder="Останется в папке фабрики"; }
            button.primary.rec-button data-run="film" { "Снять фильм" }
        }
        p.muted { "Снятые шоты берутся из кэша: заново снимется только то, что вы изменили." }
        @if project.dirty() { p.bad { "Есть несохранённые правки режиссуры, в съёмку они не попадут." } }
        div data-live=(format!("/part/shoot/{}", url(&project.id))) { (inside) }
    };
    project_page(project, "shoot", body)
}
