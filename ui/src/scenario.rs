//! Shows a scenario scene by scene, as editable fields or as plain text.

use std::fmt::Write as _;
use std::path::{Path, PathBuf};

use eframe::egui::{self, DragValue, RichText, TextEdit, Ui};
use serde_json::{Map, Value, json};

const SCENE_TEXTS: [(&str, &str); 6] = [
    ("opening_composition", "Первый кадр"),
    ("environment", "Место"),
    ("lighting", "Свет"),
    ("camera", "Камера"),
    ("visual_style", "Стиль"),
    ("ending_composition", "Последний кадр"),
];
const SCENE_LISTS: [(&str, &str); 2] = [
    ("constraints", "Условия"),
    ("negative_instructions", "Запреты"),
];

pub struct Scenario {
    pub path: PathBuf,
    pub doc: Value,
    /// The outline scenario-writer saves next to the scenario.
    pub story: Option<String>,
    pub dirty: bool,
    pub plain: bool,
}

impl Scenario {
    pub fn load(path: &Path) -> Result<Self, String> {
        let shown = path.display();
        let text = std::fs::read_to_string(path).map_err(|e| format!("{shown}: {e}"))?;
        let doc: Value = serde_json::from_str(text.trim_start_matches('\u{feff}'))
            .map_err(|e| format!("{shown}: {e}"))?;
        if !doc["scenes"].is_array() {
            return Err(format!("{shown}: в файле нет сцен"));
        }
        Ok(Self {
            path: path.to_owned(),
            doc,
            story: std::fs::read_to_string(path.with_extension("story.txt")).ok(),
            dirty: false,
            plain: false,
        })
    }

    /// Write an unchecked copy beside the target. A new folder also gets the pictures.
    pub fn write_draft(&self, target: &Path) -> Result<Draft, String> {
        let mut draft = Draft {
            path: target.with_extension("draft.json"),
            target: target.to_owned(),
            doc: self.doc.clone(),
            copied: Vec::new(),
        };
        let (from, to) = (folder(&self.path), folder(target));
        let written = if same_folder(from, to) {
            Ok(())
        } else {
            draft.gather(from, to)
        }
        .and_then(|()| {
            let text = serde_json::to_string_pretty(&draft.doc).map_err(|e| e.to_string())?;
            std::fs::write(&draft.path, text + "\n").map_err(|e| e.to_string())
        });
        match written {
            Ok(()) => Ok(draft),
            Err(error) => {
                draft.discard();
                Err(error)
            }
        }
    }

    /// Continue with the file that a checked draft has become.
    pub fn saved(&mut self, draft: Draft) -> Result<(), String> {
        if let Err(error) = std::fs::rename(&draft.path, &draft.target) {
            draft.discard();
            return Err(error.to_string());
        }
        let outline = draft.target.with_extension("story.txt");
        if let Some(story) = &self.story
            && !outline.exists()
        {
            // The outline is only a reading aid, so the scenario is saved without it too.
            let _ = std::fs::write(outline, story);
        }
        self.path = draft.target;
        self.doc = draft.doc;
        self.dirty = false;
        Ok(())
    }

    pub fn ui(&mut self, ui: &mut Ui) {
        if self.plain {
            let mut text = self.text();
            if let Some(story) = &self.story {
                text = format!("ИСТОРИЯ (как её написала модель)\n\n{story}\n\n{text}");
            }
            ui.add(egui::Label::new(text).selectable(true).wrap());
        } else {
            self.dirty |= edit(ui, &mut self.doc);
        }
    }

    pub fn text(&self) -> String {
        describe(&self.doc)
    }
}

/// A scenario on its way to the target, with the pictures copied for it.
pub struct Draft {
    pub path: PathBuf,
    pub target: PathBuf,
    doc: Value,
    copied: Vec<PathBuf>,
}

impl Draft {
    /// Remove what was written. Files that were there before stay.
    pub fn discard(self) {
        for path in self.copied.iter().chain([&self.path]) {
            let _ = std::fs::remove_file(path);
        }
    }

    /// Put every picture into `to` and point the scenario at the copies.
    fn gather(&mut self, from: &Path, to: &Path) -> Result<(), String> {
        let mut assets = self.doc["assets"].take();
        absolute(&mut self.doc, from);
        for (id, value) in assets.as_object_mut().into_iter().flatten() {
            let Some(name) = value.as_str() else {
                continue;
            };
            let source = from.join(name);
            let copy = self
                .copy(&source, to)
                .map_err(|e| format!("Картинка {id}, {}: {e}", source.display()))?;
            *value = json!(copy);
        }
        if assets.is_null() {
            if let Some(doc) = self.doc.as_object_mut() {
                doc.shift_remove("assets");
            }
        } else {
            self.doc["assets"] = assets;
        }
        Ok(())
    }

    /// Return the name of the same picture inside `to`, copying it when needed.
    fn copy(&mut self, source: &Path, to: &Path) -> std::io::Result<String> {
        let bytes = std::fs::read(source)?;
        let part =
            |p: Option<&std::ffi::OsStr>| p.unwrap_or_default().to_string_lossy().into_owned();
        let (stem, extension) = (part(source.file_stem()), part(source.extension()));
        for number in 1.. {
            let name = match number {
                1 => format!("{stem}.{extension}"),
                _ => format!("{stem}-{number}.{extension}"),
            };
            let path = to.join(&name);
            if !path.exists() {
                self.copied.push(path.clone());
                std::fs::write(&path, &bytes)?;
            }
            // A different picture may already have this name: leave it, try the next.
            if std::fs::read(&path)? == bytes {
                return Ok(name);
            }
        }
        unreachable!("the loop ends at the first free name")
    }
}

fn folder(path: &Path) -> &Path {
    path.parent().unwrap_or(Path::new(""))
}

fn same_folder(a: &Path, b: &Path) -> bool {
    match (a.canonicalize(), b.canonicalize()) {
        (Ok(a), Ok(b)) => a == b,
        _ => a == b,
    }
}

/// Hand-made scenarios may name videos and sounds. Those stay where they are.
fn absolute(value: &mut Value, from: &Path) {
    match value {
        Value::String(text) if from.join(&*text).is_file() => {
            *text = from.join(&*text).display().to_string();
        }
        Value::Array(items) => items.iter_mut().for_each(|v| absolute(v, from)),
        Value::Object(fields) => fields.values_mut().for_each(|v| absolute(v, from)),
        _ => {}
    }
}

/// A whole number stays an integer in JSON.
fn number(value: f64) -> Value {
    if value.fract() == 0.0 {
        json!(value as i64)
    } else {
        json!(value)
    }
}

fn items(value: &Value) -> impl Iterator<Item = &Value> {
    value.as_array().into_iter().flatten()
}

fn joined(value: &Value, separator: &str) -> String {
    let texts: Vec<_> = items(value).filter_map(Value::as_str).collect();
    texts.join(separator)
}

/// Keep scene and total durations equal to the sum of their parts.
fn retime(doc: &mut Value) {
    let Some(scenes) = doc["scenes"].as_array_mut() else {
        return;
    };
    let mut total = Some(0.0);
    for scene in scenes {
        let parts: Option<Vec<f64>> = scene["actions"]
            .as_array()
            .and_then(|a| a.iter().map(|x| x["duration_seconds"].as_f64()).collect());
        if let Some(parts) = parts.filter(|p| !p.is_empty()) {
            scene["duration_seconds"] = number(parts.iter().sum());
        }
        total = total
            .zip(scene["duration_seconds"].as_f64())
            .map(|(a, b)| a + b);
    }
    if let Some(total) = total {
        doc["duration_seconds"] = number(total);
    }
}

fn text_field(ui: &mut Ui, label: &str, value: &mut Value) -> bool {
    let Value::String(text) = value else {
        return false;
    };
    let name = ui.label(RichText::new(label).strong());
    let rows = 1 + text.len() / 110;
    let edit = TextEdit::multiline(text)
        .desired_rows(rows)
        .desired_width(f32::INFINITY);
    let changed = ui.add(edit).labelled_by(name.id).changed();
    ui.add_space(4.0);
    changed
}

fn list_field(ui: &mut Ui, label: &str, value: &mut Value) -> bool {
    if !value.is_array() {
        return false;
    }
    let id = ui.scope_id().with(label);
    // Blank lines must survive typing, so the raw text lives in egui's memory.
    let saved = joined(value, "\n");
    let mut text = ui
        .data(|d| d.get_temp::<String>(id))
        .filter(|t| lines(t).join("\n") == saved)
        .unwrap_or(saved);
    let name = ui.label(RichText::new(format!("{label} (по одному в строке)")).strong());
    let edit = TextEdit::multiline(&mut text)
        .desired_rows(2)
        .desired_width(f32::INFINITY);
    let changed = ui.add(edit).labelled_by(name.id).changed();
    if changed {
        *value = json!(lines(&text));
        ui.data_mut(|d| d.insert_temp(id, text));
    }
    ui.add_space(4.0);
    changed
}

fn lines(text: &str) -> Vec<&str> {
    text.lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .collect()
}

fn edit(ui: &mut Ui, doc: &mut Value) -> bool {
    let mut changed = text_field(ui, "Название", &mut doc["title"]);
    let size = &doc["generation"];
    ui.label(format!(
        "{} с, {}×{}, seed {}",
        doc["duration_seconds"], size["width"], size["height"], size["seed"]
    ));
    if let Value::Object(people) = &mut doc["characters"] {
        egui::CollapsingHeader::new(format!("Персонажи: {}", people.len()))
            .id_salt("people")
            .show(ui, |ui| {
                for (id, person) in people {
                    changed |= text_field(ui, id, &mut person["appearance"]);
                }
            });
    }
    let Some(scenes) = doc["scenes"].as_array_mut() else {
        return changed;
    };
    let mut clock = 0.0;
    for (number, scene) in scenes.iter_mut().enumerate() {
        let length = scene["duration_seconds"].as_f64().unwrap_or(0.0);
        let title = format!("Сцена {}   {}–{} с", number + 1, clock, clock + length);
        clock += length;
        egui::CollapsingHeader::new(RichText::new(title).heading())
            .id_salt(("scene", number))
            .default_open(number == 0)
            .show(ui, |ui| changed |= edit_scene(ui, scene, number));
    }
    if changed {
        retime(doc);
    }
    changed
}

fn edit_scene(ui: &mut Ui, scene: &mut Value, number: usize) -> bool {
    let mut changed = false;
    ui.label(format!("В кадре: {}", joined(&scene["cast"], ", ")));
    let pictures: Vec<_> = items(&scene["references"])
        .filter_map(|r| r["asset"].as_str())
        .collect();
    if !pictures.is_empty() {
        ui.label(format!("Картинки: {}", pictures.join(", ")));
    }
    if scene["finish"]["mix"]["native"] == 0 {
        ui.label("Звук сцены выключен");
    }
    if number > 0 {
        let mut linked = scene["previous_frame"].as_bool().unwrap_or(false);
        if ui
            .checkbox(&mut linked, "Продолжать с последнего кадра прошлой сцены")
            .changed()
        {
            changed = true;
            if linked {
                scene["previous_frame"] = json!(true);
            } else if let Some(fields) = scene.as_object_mut() {
                fields.shift_remove("previous_frame");
            }
        }
    }
    ui.add_space(4.0);
    // Actions come right after the opening frame, in story order.
    changed |= scene_text(ui, scene, SCENE_TEXTS[0]);
    changed |= edit_actions(ui, scene);
    for field in &SCENE_TEXTS[1..] {
        changed |= scene_text(ui, scene, *field);
    }
    if let Some(Value::Object(props)) = scene.get_mut("props") {
        for (id, state) in props {
            changed |= text_field(ui, &format!("Предмет в начале: {id}"), state);
        }
    }
    for (key, label) in SCENE_LISTS {
        if let Some(value) = scene.get_mut(key) {
            changed |= list_field(ui, label, value);
        }
    }
    changed
}

fn scene_text(ui: &mut Ui, scene: &mut Value, (key, label): (&str, &str)) -> bool {
    scene
        .get_mut(key)
        .is_some_and(|value| text_field(ui, label, value))
}

fn edit_actions(ui: &mut Ui, scene: &mut Value) -> bool {
    let mut changed = false;
    let mut speech = scene.get("dialogue").cloned().unwrap_or(Value::Null);
    let Some(actions) = scene.get_mut("actions").and_then(Value::as_array_mut) else {
        return false;
    };
    for (i, action) in actions.iter_mut().enumerate() {
        ui.group(|ui| {
            ui.push_id(i, |ui| {
                ui.horizontal(|ui| {
                    ui.label(RichText::new(format!("Действие {}", i + 1)).strong());
                    if let Some(mut seconds) = action["duration_seconds"].as_f64() {
                        let drag = DragValue::new(&mut seconds)
                            .range(1.0..=20.0)
                            .speed(0.1)
                            .max_decimals(1)
                            .suffix(" с");
                        if ui.add(drag).changed() {
                            action["duration_seconds"] = number(seconds);
                            changed = true;
                        }
                    }
                    ui.label(joined(&action["actors"], ", "));
                });
                changed |= text_field(ui, "Что происходит", &mut action["action"]);
                if let Some(emotion) = action.get_mut("emotion") {
                    changed |= text_field(ui, "Эмоция", emotion);
                }
                let id = action["id"].clone();
                for line in speech.as_array_mut().into_iter().flatten() {
                    if line["action_id"] == id {
                        let speaker = line["speaker"].as_str().unwrap_or("?").to_owned();
                        changed |=
                            text_field(ui, &format!("Реплика: {speaker}"), &mut line["text"]);
                    }
                }
                if let Some(Value::Object(moves)) = action.get_mut("transitions") {
                    for (id, change) in moves {
                        changed |= text_field(ui, &format!("{id}: было"), &mut change["from"]);
                        changed |= text_field(ui, &format!("{id}: стало"), &mut change["to"]);
                    }
                }
            });
        });
        ui.add_space(4.0);
    }
    if changed && !speech.is_null() {
        scene["dialogue"] = speech;
    }
    changed
}

fn describe(doc: &Value) -> String {
    let mut out = String::new();
    let size = &doc["generation"];
    let _ = writeln!(
        out,
        "{}\n{} с, {}×{}, сцен: {}",
        doc["title"].as_str().unwrap_or(""),
        doc["duration_seconds"],
        size["width"],
        size["height"],
        items(&doc["scenes"]).count()
    );
    for (id, person) in doc["characters"].as_object().unwrap_or(&Map::new()) {
        let _ = write!(
            out,
            "\n{id}: {}",
            person["appearance"].as_str().unwrap_or("")
        );
    }
    let mut clock = 0.0;
    for (number, scene) in items(&doc["scenes"]).enumerate() {
        let length = scene["duration_seconds"].as_f64().unwrap_or(0.0);
        let _ = write!(
            out,
            "\n\n\nСЦЕНА {}, {}–{} с\nВ кадре: {}",
            number + 1,
            clock,
            clock + length,
            joined(&scene["cast"], ", ")
        );
        clock += length;
        if scene["previous_frame"] == true {
            out.push_str("\nПродолжает последний кадр прошлой сцены");
        }
        let field = |out: &mut String, (key, label): (&str, &str)| {
            if let Some(text) = scene[key].as_str().filter(|t| !t.is_empty()) {
                let _ = write!(out, "\n{label}: {text}");
            }
        };
        field(&mut out, SCENE_TEXTS[0]);
        for action in items(&scene["actions"]) {
            let seconds = &action["duration_seconds"];
            let text = action["action"].as_str().unwrap_or("");
            let _ = write!(out, "\n  [{seconds} с] {text}");
            for line in items(&scene["dialogue"]).filter(|l| l["action_id"] == action["id"]) {
                let speaker = line["speaker"].as_str().unwrap_or("?");
                let _ = write!(
                    out,
                    "\n      {speaker}: «{}»",
                    line["text"].as_str().unwrap_or("")
                );
            }
            for (id, change) in action["transitions"].as_object().unwrap_or(&Map::new()) {
                let (from, to) = (&change["from"], &change["to"]);
                let _ = write!(out, "\n      {id}: {from} → {to}");
            }
        }
        for name in &SCENE_TEXTS[1..] {
            field(&mut out, *name);
        }
        for (key, label) in SCENE_LISTS {
            if items(&scene[key]).next().is_some() {
                let _ = write!(out, "\n{label}: {}", joined(&scene[key], "; "));
            }
        }
    }
    out
}

#[cfg(test)]
pub mod tests {
    use super::*;

    pub fn sample() -> Value {
        let scene = |id: &str| {
            json!({
                "id": id, "duration_seconds": 9, "cast": ["bear"], "references": [],
                "starting_frame": {"strategy": "generated"},
                "opening_composition": "Bear stands", "camera": "Locked wide shot",
                "props": {"cup": "on the table"},
                "actions": [
                    {"id": "a1", "duration_seconds": 4, "actors": ["bear"], "action": "Lifts the cup",
                     "transitions": {"cup": {"from": "on the table", "to": "in the paw"}}},
                    {"id": "a2", "duration_seconds": 5, "actors": ["bear"], "action": "Speaks"}
                ],
                "dialogue": [{"action_id": "a2", "speaker": "bear", "language": "Russian", "text": "Привет"}],
                "constraints": ["One bear"], "negative_instructions": ["extra limbs"]
            })
        };
        json!({
            "version": 4, "title": "Чай", "duration_seconds": 18,
            "characters": {"bear": {"appearance": "Brown teddy bear"}},
            "generation": {"width": 1024, "height": 576, "aspect_ratio": "16:9", "seed": 1},
            "scenes": [scene("scene_01"), scene("scene_02")]
        })
    }

    #[test]
    fn durations_follow_the_actions() {
        let mut doc = sample();
        doc["scenes"][0]["actions"][0]["duration_seconds"] = json!(6.5);
        retime(&mut doc);
        assert_eq!(doc["scenes"][0]["duration_seconds"], json!(11.5));
        assert_eq!(doc["duration_seconds"], json!(20.5));
        doc["scenes"][0]["actions"][0]["duration_seconds"] = json!("remaining");
        doc["scenes"][0]["duration_seconds"] = json!(9);
        retime(&mut doc);
        assert_eq!(doc["duration_seconds"], json!(18));
    }

    #[test]
    fn text_keeps_speech_with_its_action() {
        let text = describe(&sample());
        assert!(text.contains("СЦЕНА 2, 9–18 с"));
        assert!(text.contains("[5 с] Speaks\n      bear: «Привет»"));
        assert!(text.contains("Запреты: extra limbs"));
    }
}
