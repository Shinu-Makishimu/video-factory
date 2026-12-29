//! The queue, finished films and settings.

use std::path::Path;

use maud::{Markup, html};
use serde_json::Value;

use super::shoot::film_of;
use super::{link, page, progress, url};
use crate::jobs::Job;

pub fn queue_part(jobs: &[Job], busy: bool) -> Markup {
    html! {
        @if busy { p.bad { "Видеокарту занимает съёмка, запущенная вне этого окна. Очередь ждёт её конца." } }
        @if jobs.is_empty() { div.empty { p { "Очередь пуста." } } }
        @for job in jobs.iter().rev() {
            article.panel { h2 { a href=(link("shoot", &job.project)) { (job.title) } } (progress(Some(job))) }
        }
    }
}

pub fn queue(inside: Markup) -> Markup {
    page(
        "Очередь",
        "/queue",
        html! {
            div.head { h1 { "Очередь" } p.muted { "Видеокарта одна, поэтому задания идут по одному." } }
            div data-live="/part/queue" { (inside) }
        },
    )
}

pub fn films(list: &[(String, Value, Option<String>)]) -> Markup {
    page(
        "Фильмы",
        "/films",
        html! {
            div.head { h1 { "Фильмы" } }
            @if list.is_empty() { div.empty { p { "Готовых фильмов пока нет." } } }
            ul.films {
                @for (name, report, poster) in list {
                    li {
                        video src=(format!("/film/{}", url(name))) poster=[poster.as_deref()] controls preload="none" aria-label=(report["title"].as_str().unwrap_or("Фильм")) {}
                        strong { (report["title"].as_str().unwrap_or("Без названия")) }
                        span.muted { (report["seconds"]) " с" @if report["weak_shots"].as_array().is_some_and(|w| !w.is_empty()) { " · есть слабые шоты" } }
                        button.quiet data-post=(format!("/api/reveal/{}", url(name))) { "Показать в папке" }
                    }
                }
            }
        },
    )
}

pub fn has_film(report: &Value) -> bool {
    film_of(report).is_some()
}

pub fn doctor(answer: &Result<Value, String>) -> Markup {
    let title = |key: &str| {
        match key {
            "python" => "Python",
            "gpu" => "Видеокарта",
            "runs" => "Папка съёмок",
            "shared_outputs" => "Папка WanGP",
            "provider" => "Сервер WanGP",
            "missing_weights" => "Не хватает весов",
            other => other,
        }
        .to_owned()
    };
    html! {
        @match answer {
            Err(reason) => pre.error role="alert" { (reason) },
            Ok(value) => {
                dl.facts {
                    @for (key, item) in value.as_object().into_iter().flatten().filter(|(k, _)| !["profile", "declared_installed", "ready"].contains(&k.as_str())) {
                        dt { (title(key)) }
                        @if key == "provider" && item["errors"].is_array() { dd.muted { "Не запущен. Фабрика поднимет его сама перед съёмкой" } }
                        @else if let Some(errors) = item["errors"].as_array() { dd.miss { (errors.iter().filter_map(Value::as_str).collect::<Vec<_>>().join("; ")) } }
                        @else if let Some(list) = item.as_array() { dd { @if list.is_empty() { "нет" } @else { (list.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(", ")) } } }
                        @else { dd { (item.as_str().unwrap_or_default()) } }
                    }
                }
            }
        }
    }
}

pub fn settings(root: &Path, models: &[String], settings: &Value) -> Markup {
    let model = settings["model"].as_str().unwrap_or_default();
    page(
        "Настройки",
        "/settings",
        html! {
            div.head { h1 { "Настройки" } p.path { (root.display()) } }
            section.panel {
                label.field { span { "Модель сценариста" }
                    select data-setting="model" {
                        option value="" { "Из настроек фабрики" }
                        @for name in models { option value=(name) selected[name == model] { (name) } }
                    }
                }
                @if models.is_empty() { p.bad { "Ollama не отвечает, сценарист и проверка кадров работать не будут." } }
                label.field { span { "Куда класть готовые фильмы" } input type="text" value=(settings["out"].as_str().unwrap_or_default()) data-setting="out"; }
            }
            section.panel {
                h2 { "Готовность фабрики" }
                button data-into="#doctor" data-post="/api/doctor" { "Проверить" }
                div #doctor aria-live="polite" {}
            }
        },
    )
}
