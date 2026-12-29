use maud::{Markup, html};
use serde_json::Value;

use super::{progress, project_page, url};
use crate::jobs::Job;
use crate::project::Project;

const KINDS: [(&str, &str); 3] =
    [("character", "Персонаж"), ("background", "Фон"), ("prop", "Предмет")];

pub fn picture(id: &str, picture: &Value) -> Markup {
    let file = picture["file"].as_str().unwrap_or_default();
    let folder = id.rsplit_once('/').map_or("", |(f, _)| f);
    html! {
        li.picture data-file=(file) {
            img src=(format!("/file/{}", url(&format!("{folder}/{file}")))) alt="";
            label.field { span { "Имя" } input data-picture="name" value=(picture["name"].as_str().unwrap_or_default()); }
            label.field { span { "Что это" }
                select data-picture="kind" {
                    @for (key, name) in KINDS { option value=(key) selected[picture["kind"] == key] { (name) } }
                }
            }
            button.quiet type="button" data-picture="remove" { "Убрать" }
        }
    }
}

pub fn part(project: &Project, job: Option<&Job>) -> Markup {
    html! {
        (progress(job))
        @if job.is_some_and(|j| j.kind == crate::jobs::Kind::Write && j.state == crate::jobs::State::Done) {
            p.good { "Режиссура готова. " a href=(super::link("direction", &project.id)) { "Открыть и проверить" } }
        }
    }
}

pub fn render(project: &Project, models: &[String], model: &str, job: Option<&Job>) -> Markup {
    let notes = project.notes();
    let format = notes["format"].as_str().unwrap_or("16:9").to_owned();
    let body = html! {
        div.split {
            section {
                label.field { span { "Сюжет" }
                    textarea #plot rows="18" data-note="plot" placeholder="Место, свет, кто где стоит, что происходит и чем кончается. Точные реплики — в «кавычках»." { (project.plot()) }
                }
                div.row {
                    button data-run="rewrite" { "Переписать как сценарист" }
                    @if project.own_plot_file().is_file() {
                        button.quiet data-post=(format!("/api/own-plot/{}", url(&project.id))) data-reload { "Вернуть мой текст" }
                    }
                    label.button.quiet { "Взять из .txt" input.hidden #plot-file type="file" accept=".txt,text/plain"; }
                }
            }
            aside.panel {
                h2 { "Условия" }
                label.field { span { "Формат" }
                    select data-note="format" {
                        @for (key, name) in [("16:9", "16:9 горизонтальный"), ("9:16", "9:16 вертикальный"), ("1:1", "1:1 квадрат")] {
                            option value=(key) selected[key == format] { (name) }
                        }
                    }
                }
                label.field { span { "Длина, секунд" }
                    input type="number" min="5" max="600" data-note="seconds" value=[notes["seconds"].as_u64()] placeholder="По сюжету";
                }
                label.field { span { "Модель сценариста" }
                    select data-setting="model" {
                        option value="" { "Из настроек фабрики" }
                        @for name in models { option value=(name) selected[name == model] { (name) } }
                    }
                }
                label.check { input type="checkbox" data-note="review" checked[notes["review"] != false]; "Сверить с замыслом" }
                button.primary data-run="write" data-confirm=[project.file.is_file().then_some("Режиссура этого проекта будет написана заново. Нынешнюю можно вернуть кнопкой «Прошлая версия». Продолжить?")] { "Написать режиссуру" }
            }
        }
        section {
            h2 { "Картинки" }
            p.muted { "До девяти: герои, фон, предметы. Герой будет похож на свою картинку." }
            ul #pictures.pictures {
                @for item in notes["pictures"].as_array().into_iter().flatten() { (picture(&project.id, item)) }
            }
            label.drop #drop { "Перетащите картинки сюда или нажмите, чтобы выбрать" input.hidden #picture-file type="file" accept="image/png,image/jpeg,image/webp" multiple; }
        }
        div data-live=(format!("/part/plot/{}", url(&project.id))) { (part(project, job)) }
    };
    project_page(project, "plot", body)
}
