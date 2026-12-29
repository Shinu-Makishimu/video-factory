//! Authored directions. Walk the same fields in the editor and the reading view.
use crate::scenario::{copy_picture, items, joined, number, text_field};
use eframe::egui::{self, DragValue, RichText, Ui};
use serde_json::Value;
use std::fmt::Write as _;
use std::path::{Path, PathBuf};

pub fn gather(
    doc: &mut Value,
    from: &Path,
    to: &Path,
    copied: &mut Vec<PathBuf>,
) -> Result<(), String> {
    let base = std::path::absolute(from).map_err(|e| e.to_string())?;
    if let Some(Value::String(path)) = doc.get_mut("library") {
        *path = base.join(&*path).display().to_string();
    }
    relocate(doc, "", &base, to, copied)
}

// As in director.document.FILES, only named file fields are paths.
fn relocate(
    value: &mut Value,
    key: &str,
    from: &Path,
    to: &Path,
    copied: &mut Vec<PathBuf>,
) -> Result<(), String> {
    match value {
        Value::Object(fields) => {
            for (name, item) in fields {
                relocate(item, name, from, to, copied)?;
            }
        }
        Value::Array(values) => {
            for item in values {
                relocate(item, key, from, to, copied)?;
            }
        }
        Value::String(path) => match key {
            "picture" | "clothing" => {
                let source = from.join(&*path);
                *path = copy_picture(&source, to, copied)
                    .map_err(|e| format!("Картинка {}: {e}", source.display()))?;
            }
            "voice_sample" | "file" | "font" => *path = from.join(&*path).display().to_string(),
            _ => {}
        },
        _ => {}
    }
    Ok(())
}

fn total(doc: &Value) -> Option<f64> {
    items(&doc["shots"])
        .flat_map(|s| items(&s["beats"]))
        .map(|b| b["seconds"].as_f64())
        .sum()
}

pub fn edit(ui: &mut Ui, doc: &mut Value) -> bool {
    let mut changed = false;
    let mut view = View::Fields(ui, &mut changed);
    view.document(doc);
    changed
}

pub fn describe(doc: &Value) -> String {
    let mut out = String::new();
    View::Text(&mut out).document(&mut doc.clone());
    out
}

enum View<'a> {
    Fields(&'a mut Ui, &'a mut bool),
    Text(&'a mut String),
}

impl View<'_> {
    fn line(&mut self, text: &str) {
        match self {
            Self::Fields(ui, _) => {
                ui.label(text);
            }
            Self::Text(out) => {
                let _ = writeln!(out, "{text}");
            }
        }
    }

    fn field(&mut self, label: &str, value: &mut Value) {
        match self {
            Self::Fields(ui, changed) => **changed |= text_field(ui, label, value),
            Self::Text(out) => {
                if let Some(text) = value.as_str() {
                    let _ = writeln!(out, "{label}: {text}");
                }
            }
        }
    }

    fn fields(&mut self, entry: &mut Value, labels: &[(&str, &str)]) {
        for &(key, label) in labels {
            if let Some(value) = entry.get_mut(key) {
                self.field(label, value);
            }
        }
    }

    fn document(&mut self, doc: &mut Value) {
        self.fields(
            doc,
            &[
                ("title", "Название"),
                ("style", "Стиль"),
                ("sound", "Звук"),
                ("language", "Язык"),
            ],
        );
        if let Some(seconds) = total(doc) {
            self.line(&format!(
                "Всего: {} с",
                number((seconds * 1e6).round() / 1e6)
            ));
        }
        for (key, label) in [
            ("cast", "Персонажи"),
            ("places", "Места"),
            ("props", "Предметы"),
            ("setups", "Камеры"),
        ] {
            let Some(Value::Object(entries)) = doc.get_mut(key) else {
                continue;
            };
            if entries.is_empty() {
                continue;
            }
            match self {
                Self::Fields(ui, changed) => {
                    egui::CollapsingHeader::new(format!("{label}: {}", entries.len()))
                        .id_salt(key)
                        .show(ui, |ui| {
                            for (name, entry) in entries {
                                ui.group(|ui| View::Fields(ui, changed).entry(name, entry));
                            }
                        });
                }
                Self::Text(out) => {
                    let _ = writeln!(out, "\n{label}");
                    for (name, entry) in entries {
                        self.entry(name, entry);
                    }
                }
            }
        }
        for (i, shot) in doc
            .get_mut("shots")
            .and_then(Value::as_array_mut)
            .into_iter()
            .flatten()
            .enumerate()
        {
            let heading = format!(
                "Шот {} · {}",
                i + 1,
                shot["id"].as_str().unwrap_or_default()
            );
            match self {
                Self::Fields(ui, changed) => {
                    egui::CollapsingHeader::new(RichText::new(heading).heading())
                        .id_salt(("shot", i))
                        .default_open(i == 0)
                        .show(ui, |ui| View::Fields(ui, changed).shot(shot));
                }
                Self::Text(out) => {
                    let _ = writeln!(out, "\n{heading}");
                    self.shot(shot);
                }
            }
        }
    }

    fn entry(&mut self, name: &str, entry: &mut Value) {
        match entry["place"].as_str() {
            Some(place) => self.line(&format!("{name}, место: {place}")),
            None => self.line(name),
        }
        self.fields(
            entry,
            &[
                ("look", "Описание"),
                ("voice", "Голос"),
                ("starts", "В начале"),
                ("camera", "Камера"),
                ("light", "Свет"),
            ],
        );
        if let Some(Value::Object(looks)) = entry.get_mut("looks") {
            for (id, look) in looks {
                self.line(&format!("Образ: {id}"));
                self.fields(look, &[("look", "Описание"), ("match", "Что сохранить")]);
            }
        }
    }

    fn shot(&mut self, shot: &mut Value) {
        // Names tie the parts of the file together, so they are only shown.
        self.line(&format!(
            "Камера: {}",
            shot["setup"].as_str().unwrap_or("?")
        ));
        for (key, label) in [("cast", "В кадре"), ("props", "Предметы")] {
            if items(&shot[key]).next().is_some() {
                self.line(&format!("{label}: {}", joined(&shot[key], ", ")));
            }
        }
        if let Some(start) = shot.get_mut("start") {
            self.fields(start, &[("show", "Первый кадр")]);
            self.checks(start, "начало");
        } else {
            self.line("Продолжение с последнего кадра предыдущего шота этой камеры");
        }
        if let Some(Value::Array(beats)) = shot.get_mut("beats") {
            for (i, beat) in beats.iter_mut().enumerate() {
                match self {
                    Self::Fields(ui, changed) => {
                        ui.group(|ui| View::Fields(ui, changed).beat(i, beat));
                    }
                    Self::Text(_) => self.beat(i, beat),
                }
            }
        }
        if let Some(end) = shot.get_mut("end") {
            self.fields(end, &[("show", "Последний кадр")]);
            self.checks(end, "конец");
        }
        self.fields(shot, &[("light", "Свет"), ("sound", "Звук")]);
        self.checks(shot, "конец");
    }

    fn beat(&mut self, i: usize, beat: &mut Value) {
        let heading = format!("Действие {}", i + 1);
        if let Some(mut seconds) = beat["seconds"].as_f64() {
            match self {
                Self::Fields(ui, changed) => {
                    ui.horizontal(|ui| {
                        ui.strong(heading);
                        if ui
                            .add(
                                DragValue::new(&mut seconds)
                                    .speed(0.1)
                                    .range(f64::MIN_POSITIVE..=20.0)
                                    .clamp_existing_to_range(false)
                                    .suffix(" с"),
                            )
                            .changed()
                        {
                            beat["seconds"] = number(seconds);
                            **changed = true;
                        }
                    });
                }
                Self::Text(_) => self.line(&format!("{heading} [{seconds} с]")),
            }
        } else {
            let timing = if beat.get("say").is_some() {
                "по реплике"
            } else {
                "автоматически"
            };
            self.line(&format!("{heading} · время {timing}"));
        }
        self.fields(
            beat,
            &[("do", "Что происходит"), ("camera", "Движение камеры")],
        );
        if let Some(say) = beat.get_mut("say") {
            self.line(&format!("Говорит: {}", say["who"].as_str().unwrap_or("?")));
            self.fields(say, &[("text", "Реплика"), ("tone", "Тон")]);
        }
        if let Some(Value::Object(changes)) = beat.get_mut("change") {
            for (id, state) in changes {
                self.field(&format!("{id} после действия"), state);
            }
        }
    }

    fn checks(&mut self, entry: &mut Value, default: &str) {
        let Some(Value::Array(checks)) = entry.get_mut("check") else {
            return;
        };
        for check in checks {
            let moment = match check["at"].as_str() {
                Some("start") => "начало".into(),
                Some("all") => "весь шот".into(),
                Some("end") => "конец".into(),
                _ if check["at"].is_number() => format!("{} с", check["at"]),
                _ => default.to_owned(),
            };
            let answer = match check["is"].as_bool() {
                Some(true) => "да".into(),
                Some(false) => "нет".into(),
                None => check["is"].to_string(),
            };
            self.fields(check, &[("ask", "Вопрос")]);
            match self {
                Self::Text(_) => self.line(&format!("Ответ: {answer} · Когда: {moment}")),
                Self::Fields(ui, changed) => {
                    ui.horizontal_wrapped(|ui| {
                        let answer_label = ui.label("Ответ");
                        if let Some(Value::Bool(expected)) = check.get_mut("is") {
                            **changed |= ui.selectable_value(expected, true, "да").changed();
                            **changed |= ui.selectable_value(expected, false, "нет").changed();
                        } else if let Some(mut count) = check["is"].as_u64() {
                            if ui
                                .add(DragValue::new(&mut count).range(0..=99))
                                .labelled_by(answer_label.id)
                                .changed()
                            {
                                check["is"] = count.into();
                                **changed = true;
                            }
                        } else {
                            ui.label(answer);
                        }
                        let moment_label = ui.label("Когда");
                        if let Some(Value::String(at)) = check.get_mut("at") {
                            for (key, label) in
                                [("start", "начало"), ("end", "конец"), ("all", "весь шот")]
                            {
                                **changed |=
                                    ui.selectable_value(at, key.to_owned(), label).changed();
                            }
                        } else if let Some(mut time) = check["at"].as_f64() {
                            if ui
                                .add(
                                    DragValue::new(&mut time)
                                        .range(0.0..=f64::MAX)
                                        .speed(0.1)
                                        .suffix(" с"),
                                )
                                .labelled_by(moment_label.id)
                                .changed()
                            {
                                check["at"] = number(time);
                                **changed = true;
                            }
                        } else {
                            ui.label(moment);
                        }
                    });
                }
            }
        }
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use serde_json::json;
    pub fn sample() -> Value {
        json!({
        "direction":1,"title":"Тест","seed":1,"style":"style","language":"Russian","sound":"audio",
        "cast":{"c":{"look":"appearance","voice":"low","looks":{"v":{"look":"variant"}}}},
        "places":{"p":{"look":"place"}},"props":{"x":{"look":"prop","starts":"initial"}},
        "setups":{"s":{"place":"p","camera":"wide","light":"soft"}},
        "shots":[{"id":"a","setup":"s","cast":["c"],"props":["x"],
            "start":{"show":"first","check":[{"ask":"Count?","is":1}]},
            "beats":[{"do":"action","seconds":3,"change":{"x":"changed"}},
                     {"do":"speech","say":{"who":"c","text":"Реплика","tone":"quiet"}}],
            "end":{"show":"last","check":[{"ask":"Visible?","is":true}]},"light":"bright",
            "check":[{"ask":"Still?","is":false,"at":1.5},{"ask":"Always?","is":true,"at":"all"}]},
            {"id":"b","setup":"s","beats":[{"do":"continue","seconds":2.5}]}]
        })
    }

    #[test]
    fn reading_order_and_timing() {
        let mut doc = sample();
        let text = describe(&doc);
        assert!(!text.contains("Всего"));
        let mut rest = text.as_str();
        for part in [
            "Стиль: style",
            "Звук: audio",
            "Язык: Russian",
            "Голос: low",
            "variant",
            "place",
            "initial",
            "wide",
            "soft",
            "Шот 1",
            "Первый кадр: first",
            "Ответ: 1 · Когда: начало",
            "[3 с]",
            "action",
            "x после действия: changed",
            "время по реплике",
            "speech",
            "Говорит: c",
            "Реплика: Реплика",
            "Тон: quiet",
            "Последний кадр: last",
            "Ответ: да · Когда: конец",
            "Свет: bright",
            "Still?",
            "Ответ: нет · Когда: 1.5 с",
            "весь шот",
            "Шот 2",
            "последнего кадра предыдущего шота этой камеры",
            "continue",
        ] {
            rest = rest
                .split_once(part)
                .unwrap_or_else(|| panic!("missing {part} in {rest}"))
                .1;
        }
        doc["shots"][0]["beats"][1]["seconds"] = json!(2);
        assert!(describe(&doc).contains("Всего: 7.5 с"));
    }

    #[test]
    fn references_are_anchored_by_key() {
        let from = std::env::current_dir().unwrap();
        let mut doc = json!({"library":"shared.json","title":"Cargo.toml",
        "cast":{"c":{"voice_sample":"v.wav"}},"setups":{"s":{"overlays":[{"font":"f.ttf"}]}},
        "shots":[{"effects":[{"file":"e.wav"}]}],"music":{"file":"m.wav"}});
        gather(&mut doc, &from, &from, &mut vec![]).unwrap();
        for (pointer, name) in [
            ("/library", "shared.json"),
            ("/cast/c/voice_sample", "v.wav"),
            ("/setups/s/overlays/0/font", "f.ttf"),
            ("/shots/0/effects/0/file", "e.wav"),
            ("/music/file", "m.wav"),
        ] {
            assert_eq!(doc.pointer(pointer), Some(&json!(from.join(name))));
        }
        assert_eq!(doc["title"], "Cargo.toml");
    }
}
