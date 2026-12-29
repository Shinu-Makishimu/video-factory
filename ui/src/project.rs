//! Projects are the direction files of the factory. The window adds its own notes beside them.

use std::path::{Component, Path, PathBuf};
use std::time::SystemTime;

use serde_json::{Value, json};

use crate::doc;
use crate::factory::plain;

/// Copies of a direction kept before it is replaced.
const HISTORY: usize = 30;

pub struct Project {
    /// The path of the direction from the project folder, with forward slashes.
    pub id: String,
    pub file: PathBuf,
}

pub struct Card {
    pub id: String,
    pub title: String,
    pub shots: usize,
    pub changed: SystemTime,
    pub group: &'static str,
}

pub fn read(path: &Path) -> Result<Value, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    serde_json::from_str(text.trim_start_matches('\u{feff}'))
        .map_err(|e| format!("{}: {e}", path.display()))
}

/// Replace a file at once, so that a crash never leaves half of it.
pub fn write(path: &Path, text: &str) -> Result<(), String> {
    let part = path.with_extension("part");
    std::fs::write(&part, text)
        .and_then(|()| std::fs::rename(&part, path))
        .map_err(|e| format!("{}: {e}", path.display()))
}

pub fn pretty(value: &Value) -> String {
    serde_json::to_string_pretty(value).unwrap_or_default() + "\n"
}

pub fn stamp() -> String {
    SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_or(0, |d| d.as_millis())
        .to_string()
}

/// Make a new folder. Two projects of one moment never share it.
fn free_folder(home: &Path) -> Result<String, String> {
    let first: u128 = stamp().parse().unwrap_or(0);
    for number in first.. {
        match std::fs::create_dir(home.join(number.to_string())) {
            Ok(()) => return Ok(number.to_string()),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e.to_string()),
        }
    }
    unreachable!("the loop ends at the first free number")
}

impl Project {
    /// Only directions inside private and examples can be opened.
    pub fn open(root: &Path, id: &str) -> Result<Self, String> {
        let path = Path::new(id);
        let safe = path.components().all(|c| matches!(c, Component::Normal(_)));
        let first = path.components().next().map(|c| c.as_os_str().to_string_lossy().into_owned());
        if !safe
            || !matches!(first.as_deref(), Some("private" | "examples"))
            || path.extension().is_none_or(|e| e != "json")
        {
            return Err(format!("Не могу открыть {id}"));
        }
        let project = Self { id: id.to_owned(), file: root.join(path) };
        if !project.file.is_file() && !project.plot_file().is_file() {
            return Err(format!("Проекта {id} нет"));
        }
        Ok(project)
    }

    pub fn create(root: &Path, title: &str, plot: &str) -> Result<Self, String> {
        let home = root.join("private/scenarios");
        std::fs::create_dir_all(&home).map_err(|e| e.to_string())?;
        let name = free_folder(&home)?;
        let folder = home.join(&name);
        let project = Self {
            id: format!("private/scenarios/{name}/direction.json"),
            file: folder.join("direction.json"),
        };
        write(&project.plot_file(), plot)?;
        project.save_notes(&json!({"title": title}))?;
        Ok(project)
    }

    pub fn folder(&self) -> &Path {
        self.file.parent().unwrap_or(Path::new("."))
    }

    /// Many directions may share a folder, only a scenario has one of its own.
    fn beside(&self, name: &str) -> PathBuf {
        if self.file.file_name().is_some_and(|n| n == "direction.json") {
            self.folder().join(name)
        } else {
            self.file.with_extension(name)
        }
    }

    pub fn plot_file(&self) -> PathBuf {
        self.beside("plot.txt")
    }

    pub fn rewritten_file(&self) -> PathBuf {
        self.beside("rewritten.txt")
    }

    pub fn own_plot_file(&self) -> PathBuf {
        self.beside("own-plot.txt")
    }

    pub fn story_file(&self) -> PathBuf {
        self.file.with_extension("story.txt")
    }

    pub fn draft_file(&self) -> PathBuf {
        self.file.with_extension("draft.json")
    }

    pub fn fresh_file(&self) -> PathBuf {
        self.file.with_extension("fresh.json")
    }

    fn notes_file(&self) -> PathBuf {
        self.beside("notes.json")
    }

    pub fn plot(&self) -> String {
        std::fs::read_to_string(self.plot_file()).unwrap_or_default()
    }

    /// Settings of the writer: pictures, length, format.
    pub fn notes(&self) -> Value {
        read(&self.notes_file()).unwrap_or_else(|_| json!({}))
    }

    pub fn save_notes(&self, notes: &Value) -> Result<(), String> {
        write(&self.notes_file(), &pretty(notes))
    }

    pub fn title(&self) -> String {
        let doc = self.document().ok();
        let title = doc.as_ref().and_then(|d| d["title"].as_str()).map(str::to_owned);
        title
            .or_else(|| self.notes()["title"].as_str().filter(|t| !t.is_empty()).map(str::to_owned))
            .unwrap_or_else(|| "Без названия".into())
    }

    /// Unsaved edits if there are any, otherwise the file.
    pub fn document(&self) -> Result<Value, String> {
        read(&if self.dirty() { self.draft_file() } else { self.file.clone() })
    }

    pub fn dirty(&self) -> bool {
        self.draft_file().is_file()
    }

    pub fn edit(&self, edit: &Value) -> Result<Value, String> {
        let mut document = if self.file.is_file() || self.dirty() {
            self.document()?
        } else {
            doc::blank(&self.title())
        };
        doc::apply(&mut document, edit)?;
        write(&self.draft_file(), &pretty(&document))?;
        Ok(document)
    }

    fn history(&self) -> Result<Vec<PathBuf>, String> {
        let stem = self.file.file_stem().unwrap_or_default().to_string_lossy() + "-";
        let mut copies: Vec<PathBuf> = std::fs::read_dir(self.folder().join(".history"))
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path())
            .filter(|p| {
                let name = p.file_stem().unwrap_or_default().to_string_lossy();
                name.strip_prefix(&*stem).is_some_and(|t| t.chars().all(|c| c.is_ascii_digit()))
            })
            .collect();
        copies.sort();
        Ok(copies)
    }

    pub fn has_history(&self) -> bool {
        self.history().is_ok_and(|h| !h.is_empty())
    }

    /// Put a checked file in place of the direction and keep the old one.
    pub fn replace(&self, checked: &Path) -> Result<(), String> {
        if self.file.is_file() {
            let folder = self.folder().join(".history");
            std::fs::create_dir_all(&folder).map_err(|e| e.to_string())?;
            let stem = self.file.file_stem().unwrap_or_default().to_string_lossy();
            std::fs::copy(&self.file, folder.join(format!("{stem}-{}.json", stamp())))
                .map_err(|e| e.to_string())?;
            let copies = self.history()?;
            for old in &copies[..copies.len().saturating_sub(HISTORY)] {
                let _ = std::fs::remove_file(old);
            }
        }
        std::fs::rename(checked, &self.file).map_err(|e| e.to_string())
    }

    /// Show the last kept copy as unsaved edits. Nothing is lost until it is saved.
    pub fn bring_back(&self) -> Result<(), String> {
        let copies = self.history()?;
        let last = copies.last().ok_or("Прошлых версий нет")?;
        std::fs::copy(last, self.draft_file()).map_err(|e| e.to_string())?;
        Ok(())
    }

    pub fn discard(&self) -> Result<(), String> {
        match std::fs::remove_file(self.draft_file()) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(e.to_string()),
            _ => Ok(()),
        }
    }

    /// Keep an uploaded file next to the direction. A different file with the same name stays.
    pub fn keep(&self, name: &str, bytes: &[u8]) -> Result<String, String> {
        let name = Path::new(name)
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .replace(['=', ':'], " ");
        store(self.folder(), &name, bytes).map_err(|e| format!("{name}: {e}"))
    }

    /// Copy the direction with its pictures into a project of its own.
    pub fn duplicate(root: &Path, source: &Path) -> Result<Self, String> {
        let source = plain(source)?;
        let mut document = read(&source)?;
        if document["direction"] != 1 || !document["shots"].is_array() {
            return Err("Это не файл режиссуры: нет direction и shots".into());
        }
        let title = document["title"].as_str().unwrap_or("Без названия").to_owned();
        let project = Self::create(root, &title, "")?;
        let from = source.parent().unwrap_or(Path::new("."));
        if let Some(Value::String(path)) = document.get_mut("library") {
            *path = from.join(&*path).display().to_string();
        }
        let copied = gather(&mut document, "", from, project.folder())
            .and_then(|()| write(&project.file, &pretty(&document)));
        if let Err(error) = copied {
            let _ = std::fs::remove_dir_all(project.folder());
            return Err(error);
        }
        Ok(project)
    }
}

fn store(folder: &Path, name: &str, bytes: &[u8]) -> std::io::Result<String> {
    use std::io::Write;
    let path = Path::new(name);
    let stem = path.file_stem().unwrap_or_default().to_string_lossy();
    let extension = path.extension().unwrap_or_default().to_string_lossy();
    for number in 1.. {
        let name = match number {
            1 => format!("{stem}.{extension}"),
            _ => format!("{stem}-{number}.{extension}"),
        };
        let target = folder.join(&name);
        match std::fs::File::create_new(&target) {
            Ok(mut file) => {
                file.write_all(bytes)?;
                return Ok(name);
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e),
        }
        if std::fs::read(&target)? == bytes {
            return Ok(name);
        }
    }
    unreachable!("the loop ends at the first free name")
}

/// Copy pictures beside the new file and point other files at their old place.
/// As in director.document.FILES, only named fields are paths.
fn gather(value: &mut Value, key: &str, from: &Path, to: &Path) -> Result<(), String> {
    match value {
        Value::Object(fields) => {
            for (name, item) in fields {
                gather(item, name, from, to)?;
            }
        }
        Value::Array(items) => {
            for item in items {
                gather(item, key, from, to)?;
            }
        }
        Value::String(path) => match key {
            "picture" | "clothing" => {
                let source = from.join(&*path);
                let name = source.file_name().unwrap_or_default().to_string_lossy().into_owned();
                *path = std::fs::read(&source)
                    .and_then(|bytes| store(to, &name, &bytes))
                    .map_err(|e| format!("Картинка {}: {e}", source.display()))?;
            }
            "voice_sample" | "file" | "font" => *path = from.join(&*path).display().to_string(),
            _ => {}
        },
        _ => {}
    }
    Ok(())
}

fn card(root: &Path, file: &Path, group: &'static str) -> Option<Card> {
    let id = file.strip_prefix(root).ok()?.to_string_lossy().replace('\\', "/");
    let project = Project { id: id.clone(), file: file.to_owned() };
    let document = read(file).ok();
    if document.as_ref().is_some_and(|d| d.get("direction").is_none()) {
        return None;
    }
    let newest = [file.to_owned(), project.plot_file(), project.draft_file()];
    let changed = newest.iter().filter_map(|p| p.metadata().ok()?.modified().ok()).max()?;
    let shots = document.as_ref().and_then(|d| d["shots"].as_array()).map_or(0, Vec::len);
    Some(Card { id, title: project.title(), shots, changed, group })
}

fn json_files(folder: &Path) -> Vec<PathBuf> {
    let entries = std::fs::read_dir(folder).into_iter().flatten().flatten();
    let names = entries.map(|e| e.path()).filter(|p| {
        let name = p.file_name().unwrap_or_default().to_string_lossy();
        name.ends_with(".json")
            && ![".draft.json", ".fresh.json", ".notes.json"].iter().any(|s| name.ends_with(s))
    });
    names.collect()
}

pub fn list(root: &Path) -> Vec<Card> {
    let mut cards = Vec::new();
    let scenarios =
        std::fs::read_dir(root.join("private/scenarios")).into_iter().flatten().flatten();
    cards.extend(
        scenarios.filter_map(|e| card(root, &e.path().join("direction.json"), "Мои проекты")),
    );
    for folder in ["private", "private/directions"] {
        cards.extend(
            json_files(&root.join(folder)).iter().filter_map(|f| card(root, f, "Файлы режиссуры")),
        );
    }
    cards.extend(card(root, &root.join("examples/direction.json"), "Пример"));
    cards.sort_by_key(|c| std::cmp::Reverse(c.changed));
    cards
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Root(PathBuf);

    impl Root {
        fn new(name: &str) -> Self {
            let path = std::env::temp_dir().join(format!("factory-ui-{name}-{}", stamp()));
            std::fs::create_dir_all(&path).unwrap();
            Self(path)
        }
    }

    impl Drop for Root {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn only_own_folders_are_open() {
        let root = Root::new("open");
        for id in [
            "../x.json",
            "private/../../x.json",
            "runs/a.json",
            "private/a.txt",
            "C:a.json",
            "/a.json",
        ] {
            assert!(Project::open(&root.0, id).is_err(), "{id}");
        }
    }

    #[test]
    fn edits_wait_in_a_draft_and_old_versions_return() {
        let root = Root::new("draft");
        let project = Project::create(&root.0, "Кино", "сюжет").unwrap();
        assert_eq!((project.title(), project.plot()), ("Кино".into(), "сюжет".into()));
        let retitle = |t: &str| json!({"op": "set", "path": "/title", "value": t});
        for title in ["first", "second"] {
            project.edit(&retitle(title)).unwrap();
            project.replace(&project.draft_file()).unwrap();
        }
        assert!(!project.dirty() && project.title() == "second");
        project.bring_back().unwrap();
        assert!(project.dirty() && project.title() == "first");
        project.discard().unwrap();
        assert_eq!(project.title(), "second");
        assert_eq!(list(&root.0).len(), 1);
    }

    #[test]
    fn projects_of_one_moment_are_apart() {
        let root = Root::new("moment");
        let ids: std::collections::HashSet<_> =
            (0..50).map(|_| Project::create(&root.0, "x", "").unwrap().id).collect();
        assert_eq!(ids.len(), 50);
    }

    #[test]
    fn a_copy_brings_its_pictures() {
        let root = Root::new("copy");
        std::fs::write(root.0.join("face.png"), b"face").unwrap();
        let mut document = doc::blank("Copy");
        document["cast"] = json!({"a": {"look": "x", "picture": "face.png"}});
        document["music"] = json!({"file": "song.mp3"});
        let source = root.0.join("source.json");
        std::fs::write(&source, pretty(&document)).unwrap();
        let project = Project::duplicate(&root.0, &source).unwrap();
        let copy = project.document().unwrap();
        assert_eq!(copy["cast"]["a"]["picture"], "face.png");
        assert_eq!(std::fs::read(project.folder().join("face.png")).unwrap(), b"face");
        assert!(Path::new(copy["music"]["file"].as_str().unwrap()).is_absolute());
        // Another picture with the same name does not replace the first.
        assert_eq!(project.keep("face.png", b"other").unwrap(), "face-2.png");
        assert_eq!(project.keep("face.png", b"face").unwrap(), "face.png");
        std::fs::remove_file(root.0.join("face.png")).unwrap();
        assert!(Project::duplicate(&root.0, &source).is_err());
        assert_eq!(list(&root.0).len(), 1);
    }
}
