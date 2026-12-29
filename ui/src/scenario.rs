//! Shared document, checked saves and editor widgets.
use crate::{direction, v4};
use eframe::egui::{self, RichText, TextEdit, Ui};
use serde_json::{Value, json};
use std::io::Write;
use std::path::{Path, PathBuf};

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
        if doc.get("direction").is_some() {
            if !doc["shots"].is_array() {
                return Err(format!("{shown}: в файле нет шотов"));
            }
        } else if !doc["scenes"].is_array() {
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
            created: Vec::new(),
        };
        let (from, to) = (folder(&self.path), folder(target));
        let written = if same_folder(from, to) {
            Ok(())
        } else {
            let gather = if self.is_direction() {
                direction::gather
            } else {
                v4::gather
            };
            gather(&mut draft.doc, from, to, &mut draft.created)
        }
        .and_then(|()| {
            let text = serde_json::to_string_pretty(&draft.doc).map_err(|e| e.to_string())?;
            let mut file = std::fs::File::create_new(&draft.path)
                .map_err(|e| format!("{}: {e}", draft.path.display()))?;
            draft.created.push(draft.path.clone());
            writeln!(file, "{text}").map_err(|e| e.to_string())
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
            && let Ok(mut file) = std::fs::File::create_new(outline)
        {
            // The outline is only a reading aid, so the scenario is saved without it too.
            let _ = file.write_all(story.as_bytes());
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
            let edit = if self.is_direction() {
                direction::edit
            } else {
                v4::edit
            };
            self.dirty |= edit(ui, &mut self.doc);
        }
    }

    pub fn text(&self) -> String {
        if self.is_direction() {
            direction::describe(&self.doc)
        } else {
            v4::describe(&self.doc)
        }
    }

    pub fn is_direction(&self) -> bool {
        self.doc.get("direction").is_some()
    }
}

/// A scenario on its way to the target, with the pictures copied for it.
pub struct Draft {
    pub path: PathBuf,
    pub target: PathBuf,
    doc: Value,
    created: Vec<PathBuf>,
}

impl Draft {
    /// Remove what was written. Files that were there before stay.
    pub fn discard(self) {
        for path in self.created {
            let _ = std::fs::remove_file(path);
        }
    }
}
/// Return the name of the same picture inside `to`, copying it when needed.
pub fn copy_picture(
    source: &Path,
    to: &Path,
    copied: &mut Vec<PathBuf>,
) -> std::io::Result<String> {
    let bytes = std::fs::read(source)?;
    let part = |p: Option<&std::ffi::OsStr>| p.unwrap_or_default().to_string_lossy().into_owned();
    let (stem, extension) = (part(source.file_stem()), part(source.extension()));
    for number in 1.. {
        let name = match number {
            1 => format!("{stem}.{extension}"),
            _ => format!("{stem}-{number}.{extension}"),
        };
        let path = to.join(&name);
        match std::fs::File::create_new(&path) {
            Ok(mut file) => {
                copied.push(path);
                file.write_all(&bytes)?;
                return Ok(name);
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e),
        }
        // A different picture may already have this name: leave it, try the next.
        if std::fs::read(&path)? == bytes {
            return Ok(name);
        }
    }
    unreachable!("the loop ends at the first free name")
}

fn folder(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
}

fn same_folder(a: &Path, b: &Path) -> bool {
    match (a.canonicalize(), b.canonicalize()) {
        (Ok(a), Ok(b)) => a == b,
        _ => a == b,
    }
}

/// A whole number stays an integer in JSON.
pub fn number(value: f64) -> Value {
    if value.fract() == 0.0 {
        json!(value as i64)
    } else {
        json!(value)
    }
}

pub fn items(value: &Value) -> impl Iterator<Item = &Value> {
    value.as_array().into_iter().flatten()
}

pub fn joined(value: &Value, separator: &str) -> String {
    let texts: Vec<_> = items(value).filter_map(Value::as_str).collect();
    texts.join(separator)
}

pub fn text_field(ui: &mut Ui, label: &str, value: &mut Value) -> bool {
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
