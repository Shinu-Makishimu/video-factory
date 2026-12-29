//! The whole direction as a form. Labels are Russian, texts for the models stay as written.

use maud::{Markup, html};
use serde_json::{Map, Value, json};

use super::{project_page, url};
use crate::doc::escape;
use crate::project::Project;

/// How the script reads a field: text, area, number, whole, file, list, json.
type Field = (&'static str, &'static str, &'static str);

fn shown(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

fn field(base: &str, entry: &Value, (key, label, kind): Field) -> Markup {
    let path = format!("{base}/{key}");
    let value = &entry[key];
    let text = match kind {
        "list" => value.as_array().into_iter().flatten().map(shown).collect::<Vec<_>>().join("\n"),
        "json" if !value.is_null() => serde_json::to_string_pretty(value).unwrap_or_default(),
        _ if value.is_array() => serde_json::to_string_pretty(value).unwrap_or_default(),
        _ => shown(value),
    };
    // A picture may also be a list with its own rules. It is edited as JSON.
    let kind =
        if kind == "file" && !(value.is_null() || value.is_string()) { "json" } else { kind };
    html! {
        label.field.(kind) {
            span { (label) }
            @match kind {
                "area" | "list" | "json" => textarea data-path=(path) data-kind=(kind) rows=(text.lines().count().max(1 + text.chars().count() / 90)) { (text) },
                "number" | "whole" => input type="number" step=(if kind == "whole" { "1" } else { "any" }) data-path=(path) data-kind=(kind) value=(text);,
                _ => input type="text" data-path=(path) data-kind=(kind) value=(text);,
            }
        }
        @if kind == "file" {
            label.button.quiet.upload { "Загрузить" input.hidden type="file" data-upload=(path) aria-label=(format!("Загрузить: {label}")); }
        }
    }
}

fn fields(base: &str, entry: &Value, list: &[Field]) -> Markup {
    html! { @for item in list { (field(base, entry, *item)) } }
}

fn flag(base: &str, entry: &Value, key: &str, label: &str, default: bool) -> Markup {
    let on = entry[key].as_bool().unwrap_or(default);
    html! {
        label.check { input type="checkbox" data-path=(format!("{base}/{key}")) data-kind="flag" data-default=(default) checked[on]; (label) }
    }
}

fn choice(
    path: &str,
    label: &str,
    value: &str,
    options: &[(String, String)],
    empty: Option<&str>,
) -> Markup {
    let known = value.is_empty() || options.iter().any(|(k, _)| k == value);
    html! {
        label.field { span { (label) }
            select data-path=(path) data-kind="text" {
                @if let Some(empty) = empty { option value="" { (empty) } }
                @if !known { option value=(value) selected { (value) " — нет такого" } }
                @if value.is_empty() && empty.is_none() { option value="" selected { "Выберите" } }
                @for (key, name) in options { option value=(key) selected[key == value] { (name) } }
            }
        }
    }
}

fn names(section: &Value) -> Vec<(String, String)> {
    section.as_object().into_iter().flat_map(Map::keys).map(|k| (k.clone(), k.clone())).collect()
}

/// Names that can be in a list, each switched on or off.
fn members(path: &str, label: &str, value: &Value, section: &Value) -> Markup {
    let list: Vec<&str> =
        value.as_array().into_iter().flatten().filter_map(Value::as_str).collect();
    let mut all: Vec<&str> =
        section.as_object().into_iter().flat_map(Map::keys).map(String::as_str).collect();
    all.extend(list.iter().filter(|n| section.get(**n).is_none()));
    html! {
        @if !all.is_empty() {
            fieldset.members data-members=(path) { legend { (label) }
                @for name in all { label.chip { input type="checkbox" value=(name) checked[list.contains(&name)]; (name) } }
            }
        }
    }
}

fn tools(path: &str, what: &str, movable: bool) -> Markup {
    html! {
        div.tools {
            @if movable {
                button.icon data-op="up" data-at=(path) aria-label=(format!("Выше: {what}")) { "↑" }
                button.icon data-op="down" data-at=(path) aria-label=(format!("Ниже: {what}")) { "↓" }
            }
            button.icon data-op="remove" data-at=(path) aria-label=(format!("Удалить: {what}")) { "✕" }
        }
    }
}

fn add(path: &str, text: &str, stem: &str, value: Value) -> Markup {
    html! { button.quiet.add data-op="add" data-at=(path) data-stem=(stem) data-value=(value.to_string()) { "+ " (text) } }
}

fn checks(base: &str, entry: &Value, timed: bool) -> Markup {
    let path = format!("{base}/check");
    let moment = |v: &Value| match v.as_str() {
        Some("start") => "начало".to_owned(),
        Some("end") => "конец".into(),
        Some("all") => "весь шот".into(),
        _ => shown(v),
    };
    html! {
        div.checks {
            @for (i, check) in entry["check"].as_array().into_iter().flatten().enumerate() {
                @let at = format!("{path}/{i}");
                div.check-row {
                    label.field { span { "Вопрос к кадру" } input type="text" data-path=(format!("{at}/ask")) data-kind="text" value=(shown(&check["ask"])); }
                    label.field.short { span { "Ответ" } input type="text" list="answers" data-path=(format!("{at}/is")) data-kind="answer" value=(match check["is"].as_bool() { Some(true) => "да".into(), Some(false) => "нет".into(), None => shown(&check["is"]) }); }
                    @if timed {
                        label.field.short { span { "Когда" } input type="text" list="moments" data-path=(format!("{at}/at")) data-kind="moment" placeholder="конец" value=(moment(&check["at"])); }
                    }
                    label.field.short { span { "Важность" }
                        select data-path=(format!("{at}/weight")) data-kind="text" {
                            option value="" { "Обязательно" }
                            option value="prefer" selected[check["weight"] == "prefer"] { "Желательно" }
                        }
                    }
                    (tools(&at, "вопрос", false))
                }
            }
            (add(&path, "Вопрос для проверки", "", json!({"ask": "Is the picture correct?", "is": true})))
        }
    }
}

fn entry(section: &str, name: &str, value: &Value, doc: &Value) -> Markup {
    let base = format!("/{section}/{}", escape(name));
    html! {
        details.entry data-key=(base) {
            summary { strong { (name) } span.muted { (shown(&value[if section == "setups" { "camera" } else { "look" }])) } }
            div.row.end {
                label.field { span { "Имя в файле" } input type="text" data-rename=(base) value=(name); }
                (tools(&base, name, false))
            }
            @match section {
                "cast" => {
                    (fields(&base, value, &[("look", "Внешность", "area"), ("voice", "Голос", "area"), ("picture", "Портрет", "file"), ("voice_sample", "Образец голоса", "file"), ("noun", "Короткое название", "text"), ("match", "Что сохранить от картинки", "area")]))
                    (flag(&base, value, "unseen", "Слышно, но не видно", false))
                    @for (look, item) in value["looks"].as_object().into_iter().flatten() {
                        @let at = format!("{base}/looks/{}", escape(look));
                        div.sub {
                            div.row.end { label.field { span { "Костюм" } input type="text" data-rename=(at) value=(look); } (tools(&at, look, false)) }
                            (fields(&at, item, &[("look", "Как выглядит", "area"), ("clothing", "Картинка одежды", "file"), ("picture", "Портрет в костюме", "file"), ("match", "Что сохранить", "area")]))
                        }
                    }
                    (add(&format!("{base}/looks"), "Костюм", "look", json!({"look": "another outfit"})))
                }
                "places" => (fields(&base, value, &[("look", "Описание", "area"), ("picture", "Картинка", "file")])),
                "props" => (fields(&base, value, &[("look", "Описание", "area"), ("starts", "Состояние в начале", "text"), ("picture", "Картинка", "file"), ("noun", "Короткое название", "text")])),
                _ => {
                    (choice(&format!("{base}/place"), "Место", value["place"].as_str().unwrap_or_default(), &names(&doc["places"]), None))
                    (fields(&base, value, &[("camera", "Кадрирование", "area"), ("light", "Свет", "area"), ("picture", "Готовая декорация", "file")]))
                    @let others: Vec<_> = names(&doc["setups"]).into_iter().filter(|(k, _)| k != name).collect();
                    (choice(&format!("{base}/relight"), "Тот же вид с другим светом", value["relight"].as_str().unwrap_or_default(), &others, Some("Нет")))
                    (fields(&base, value, &[("crop", "Вырезка крупного плана (JSON)", "json"), ("overlays", "Рисунки и надписи (JSON)", "json")]))
                }
            }
        }
    }
}

fn frame(base: &str, shot: &Value, key: &str, label: &str, doc: &Value) -> Markup {
    let at = format!("{base}/{key}");
    let value = &shot[key];
    html! {
        div.sub {
            h4 { (label) }
            @if value.is_null() {
                p.muted { @if key == "start" { "Продолжается с последнего кадра прошлого шота этой камеры." } @else { "Не задан: чем закончить, решит видеомодель." } }
                (add_frame(&at, label))
            } @else {
                (fields(&at, value, &[("show", "Что видно", "area"), ("picture", "Точная картинка", "file"), ("from", "За основу взять кадр", "text")]))
                @if value.get("cast").is_some() || key == "start" || key == "end" {
                    (members(&format!("{at}/cast"), "Кто на кадре (если не все)", &value["cast"], &pick(&shot["cast"], &doc["cast"])))
                }
                @if key == "start" {
                    (flag(&at, value, "cut", "Прошло время, это новая сцена", false))
                    (fields(&at, value, &[("state", "Предметы, изменившиеся за кадром (JSON)", "json")]))
                }
                (checks(&at, value, false))
                button.quiet data-op="remove" data-at=(at) { "Убрать кадр" }
            }
        }
    }
}

fn add_frame(path: &str, label: &str) -> Markup {
    html! { button.quiet.add data-op="set" data-at=(path) data-value=(json!({"show": "describe the frame"}).to_string()) { "+ " (label) } }
}

fn pick(list: &Value, section: &Value) -> Value {
    let names = list.as_array().into_iter().flatten().filter_map(Value::as_str);
    Value::Object(names.map(|n| (n.to_owned(), section[n].clone())).collect())
}

fn beat(base: &str, i: usize, beat: &Value, shot: &Value, doc: &Value) -> Markup {
    let at = format!("{base}/beats/{i}");
    let cast = pick(&shot["cast"], &doc["cast"]);
    html! {
        div.beat {
            div.row { h4 { "Действие " (i + 1) } (tools(&at, &format!("действие {}", i + 1), true)) }
            (fields(&at, beat, &[("do", "Что происходит", "area")]))
            div.line {
                (field(&at, beat, ("seconds", "Секунд", "number")))
                (choice(&format!("{at}/say/who"), "Говорит", beat["say"]["who"].as_str().unwrap_or_default(), &names(&cast), Some("Никто")))
                (field(&format!("{at}/say"), &beat["say"], ("text", "Реплика", "area")))
                (field(&format!("{at}/say"), &beat["say"], ("tone", "Тон", "text")))
            }
            @for prop in shot["props"].as_array().into_iter().flatten().filter_map(Value::as_str) {
                (named(&format!("{at}/change/{}", escape(prop)), &format!("{prop}: стало"), &shown(&beat["change"][prop])))
            }
            details data-key=(format!("{at}/more")) { summary { "Ещё" }
                (members(&format!("{at}/who"), "Кто действует", &beat["who"], &cast))
                (fields(&at, beat, &[("feel", "Настроение", "text"), ("camera", "Движение камеры", "area"), ("sound", "Звук действия", "area")]))
                (flag(&at, beat, "steps", "Слышны шаги", false))
            }
        }
    }
}

fn named(path: &str, label: &str, value: &str) -> Markup {
    html! { label.field { span { (label) } input type="text" data-path=(path) data-kind="text" value=(value); } }
}

fn shot(i: usize, shot: &Value, doc: &Value) -> Markup {
    let base = format!("/shots/{i}");
    let id = shot["id"].as_str().unwrap_or("?");
    let first = shot["beats"][0]["do"].as_str().unwrap_or_default();
    let next = json!({"do": "what happens", "seconds": 3});
    let picked = pick(&shot["cast"], &doc["cast"]);
    html! {
        details.entry.shot data-key=(format!("shot-{id}")) {
            summary { strong { (i + 1) ". " (id) } span.muted { (first) } }
            div.row.end {
                label.field { span { "Имя шота" } input type="text" data-rename=(format!("{base}/id")) value=(id); }
                (choice(&format!("{base}/setup"), "Камера", shot["setup"].as_str().unwrap_or_default(), &names(&doc["setups"]), None))
                (tools(&base, &format!("шот {id}"), true))
            }
            (members(&format!("{base}/cast"), "Герои в шоте", &shot["cast"], &doc["cast"]))
            (members(&format!("{base}/props"), "Предметы в шоте", &shot["props"], &doc["props"]))
            @for (name, _) in names(&picked) {
                @let looks = names(&doc["cast"][&name]["looks"]);
                @if !looks.is_empty() {
                    (choice(&format!("{base}/wear/{}", escape(&name)), &format!("Костюм: {name}"), shot["wear"][&name].as_str().unwrap_or_default(), &looks, Some("Обычный")))
                }
            }
            (frame(&base, shot, "start", "Первый кадр", doc))
            @for (n, item) in shot["beats"].as_array().into_iter().flatten().enumerate() { (beat(&base, n, item, shot, doc)) }
            (add(&format!("{base}/beats"), "Действие", "", next))
            (frame(&base, shot, "end", "Последний кадр", doc))
            div.sub { h4 { "Проверка готового видео" } (checks(&base, shot, true)) }
            details data-key=(format!("more-{id}")) { summary { "Дополнительно" }
                (fields(&base, shot, &[("light", "Свет шота", "area"), ("sound", "Общий звук шота", "area"), ("keep", "Что не должно измениться (по строке)", "list"), ("seed", "Своё зерно", "whole"), ("effects", "Звуковые файлы (JSON)", "json"), ("caption", "Титр (JSON)", "json")]))
                (flag(&base, shot, "check_cast", "Искать двойников и чужие реплики на губах", true))
                (flag(&base, shot, "check_props", "Проверять предметы в конце", true))
                (flag(&base, shot, "set_change", "Предмет исчезнет или переместится по замыслу", false))
                (flag(&base, shot, "allow_unscripted", "Допустимы посторонние голоса", false))
            }
        }
    }
}

pub fn editor(doc: &Value) -> Markup {
    let formats = ["16:9", "9:16", "1:1"].map(|f| (f.to_owned(), f.to_owned()));
    let shots = doc["shots"].as_array().map_or(&[][..], Vec::as_slice);
    let setup = names(&doc["setups"]).first().map(|(k, _)| k.clone()).unwrap_or_default();
    let mut fresh = json!({"id": free_id(shots), "setup": setup, "beats": [{"do": "what happens", "seconds": 4}]});
    // From a camera that was already used, a shot goes on where the last one ended.
    if !shots.iter().any(|s| s["setup"] == setup) {
        fresh["start"] = json!({"show": "describe the first frame"});
    }
    html! {
        datalist #answers { option value="да"; option value="нет"; option value="1"; option value="2"; }
        datalist #moments { option value="начало"; option value="конец"; option value="весь шот"; }
        section.panel {
            (fields("", doc, &[("title", "Название", "text"), ("style", "Стиль", "area"), ("sound", "Общий звук", "area")]))
            div.line {
                (choice("/format", "Формат", doc["format"].as_str().unwrap_or("16:9"), &formats, None))
                (fields("", doc, &[("language", "Язык реплик", "text"), ("seed", "Зерно", "whole")]))
                (choice("/dialogue", "Реплики", doc["dialogue"].as_str().unwrap_or_default(), &[("sound_first".into(), "Сначала записать голос".into())], Some("Вместе с видео")))
                (choice("/foley", "Звук действий", doc["foley"].as_str().unwrap_or_default(), &[("mute".into(), "И там, где вышло немо".into())], Some("Только описанный")))
            }
            details data-key="film-more" { summary { "Музыка и запреты" }
                (fields("/music", &doc["music"], &[("prompt", "Музыка: описание", "area"), ("file", "Музыка: файл", "file"), ("level", "Громкость музыки", "number")]))
                (fields("", doc, &[("avoid", "Чего не должно быть (по строке)", "list"), ("library", "Общая библиотека сериала", "text")]))
            }
        }
        @for (key, title, single, stem, value) in [
            ("cast", "Герои", "Герой", "hero", json!({"look": "describe the look"})),
            ("places", "Места", "Место", "place", json!({"look": "describe the place"})),
            ("props", "Предметы", "Предмет", "prop", json!({"look": "one object", "starts": "on the table"})),
            ("setups", "Камеры", "Камера", "camera", json!({"place": first(&doc["places"]), "camera": "locked medium shot at eye level"})),
        ] {
            section {
                h2 { (title) }
                @for (name, item) in doc[key].as_object().into_iter().flatten() { (entry(key, name, item, doc)) }
                (add(&format!("/{key}"), single, stem, value))
            }
        }
        section {
            h2 { "Шоты" }
            @for (i, item) in shots.iter().enumerate() { (shot(i, item, doc)) }
            (add("/shots", "Шот", "", fresh))
        }
    }
}

fn first(section: &Value) -> String {
    names(section).into_iter().next().map(|(k, _)| k).unwrap_or_default()
}

fn free_id(shots: &[Value]) -> String {
    (shots.len() + 1..)
        .map(|n| format!("shot{n}"))
        .find(|id| !shots.iter().any(|s| s["id"] == **id))
        .expect("endless range")
}

/// What the factory says about the file before anything is drawn.
pub fn verdict(answer: &Result<Value, String>) -> Markup {
    html! {
        @match answer {
            Ok(value) => {
                p.good { "Ошибок нет. Шотов: " (value["shots"].as_array().map_or(0, Vec::len)) ", секунд: " (value["seconds"]) }
                @let notes: Vec<_> = value["notes"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
                @if !notes.is_empty() { details data-key="notes" { summary { "Замечания: " (notes.len()) } ul { @for note in notes { li { (note) } } } } }
            }
            Err(reason) => {
                p.bad { "Фабрика не примет этот файл" }
                ul.problems role="alert" { @for line in reason.split("; ") { li { (line) } } }
            }
        }
    }
}

pub fn render(project: &Project) -> Markup {
    let id = url(&project.id);
    let body = match project.document() {
        Err(_) if !project.file.is_file() => html! {
            div.empty { p { "Режиссуры пока нет. Её напишет сценарист по сюжету, или начните с пустого файла." }
                button.primary data-op="set" data-at="/title" data-value=(json!(project.title()).to_string()) data-reload { "Начать с пустого файла" } }
        },
        Err(error) => html! { pre.error role="alert" { (error) } },
        Ok(doc) => html! {
            div.bar {
                span #dirty.badge.wait hidden[!project.dirty()] { "Есть несохранённые правки" }
                button.primary #save data-save { "Сохранить" }
                button.quiet data-post=(format!("/api/discard/{id}")) data-reload data-confirm="Убрать несохранённые правки?" { "Отменить правки" }
                @if project.has_history() { button.quiet data-post=(format!("/api/back/{id}")) data-reload { "Прошлая версия" } }
                button.quiet data-toggle="#raw" { "Файл целиком" }
                @if project.story_file().is_file() { button.quiet data-toggle="#story" { "История сценариста" } }
            }
            div #verdict.verdict data-check=(format!("/api/check/{id}")) aria-live="polite" { p.muted { "Проверяю…" } }
            @if let Ok(story) = std::fs::read_to_string(project.story_file()) { pre #story.log hidden { (story) } }
            section #raw.panel hidden {
                label.field { span { "JSON режиссуры" } textarea #raw-text rows="24" spellcheck="false" { (serde_json::to_string_pretty(&doc).unwrap_or_default()) } }
                button data-raw { "Применить" }
            }
            div #editor { (editor(&doc)) }
        },
    };
    project_page(project, "direction", body)
}
