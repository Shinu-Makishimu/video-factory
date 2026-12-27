use std::sync::Arc;
use std::time::{Duration, Instant};

use egui_kittest::{Harness, kittest::Queryable};
use serde_json::{Value, json};

use super::*;
use crate::scenario::tests::sample;

#[derive(Debug)]
struct File(PathBuf);

impl egui::DroppedFile for File {
    fn path(&self) -> &Path {
        &self.0
    }

    fn bytes(&self) -> Result<Vec<u8>, String> {
        std::fs::read(&self.0).map_err(|e| e.to_string())
    }
}

/// A folder that disappears with the test.
struct Folder(PathBuf);

impl Folder {
    fn new(name: &str) -> Self {
        let path = std::env::temp_dir().join(format!("writer-ui-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&path).unwrap();
        Self(path)
    }

    fn picture(&self, name: &str) -> PathBuf {
        let path = self.0.join(name);
        let color = image::Rgb([180, 120, 60]);
        image::RgbImage::from_pixel(60, 90, color)
            .save(&path)
            .unwrap();
        path
    }

    fn scenario(&self) -> PathBuf {
        let path = self.0.join("scenario.json");
        std::fs::write(&path, sample().to_string()).unwrap();
        path
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn window() -> Harness<'static, App> {
    let mut harness = Harness::builder()
        .with_size([1000.0, 820.0])
        .build_eframe(|cc| {
            load_fonts(&cc.egui_ctx);
            App::new(worker::find_root())
        });
    harness.run();
    harness
}

fn drop_on(harness: &mut Harness<App>, target: Target, path: &Path) {
    let (_, rect) = harness
        .state()
        .cards
        .iter()
        .find(|c| c.0 == target)
        .unwrap();
    harness.hover_at(rect.center());
    harness.run();
    let file = Arc::new(File(path.to_owned()));
    harness.input_mut().dropped_files.push(file);
    harness.run();
}

fn click(harness: &mut Harness<App>, label: &str) {
    harness.get_by_label(label).click();
    harness.run_steps(3);
}

fn wait(harness: &mut Harness<App>, done: impl Fn(&App) -> bool) {
    let begun = Instant::now();
    while !done(harness.state()) {
        assert!(begun.elapsed() < Duration::from_secs(600), "timed out");
        std::thread::sleep(Duration::from_millis(30));
        harness.step();
    }
    harness.run_steps(3);
}

fn picture_name(slot: &Slot) -> String {
    let (path, _) = slot.picture.as_ref().unwrap();
    path.file_name().unwrap().to_string_lossy().into_owned()
}

/// Save what the window looks like when WRITER_UI_SHOTS names a folder.
fn shoot(harness: &mut Harness<App>, name: &str) {
    if let Ok(folder) = std::env::var("WRITER_UI_SHOTS") {
        let image = harness.render().unwrap();
        image.save(Path::new(&folder).join(name)).unwrap();
    }
}

#[test]
fn pictures_land_on_the_card_under_the_cursor() {
    let files = Folder::new("drop");
    let mut harness = window();
    assert_eq!(harness.state().characters.len(), 1);
    click(&mut harness, "+ Добавить персонажа");
    drop_on(
        &mut harness,
        Target::Character(1),
        &files.picture("Ева.png"),
    );
    drop_on(
        &mut harness,
        Target::Background,
        &files.picture("Комната.png"),
    );
    drop_on(
        &mut harness,
        Target::Character(0),
        &files.picture("Мишка.png"),
    );
    let app = harness.state();
    assert_eq!(picture_name(&app.characters[0]), "Мишка.png");
    assert_eq!(picture_name(&app.characters[1]), "Ева.png");
    assert_eq!(app.background.name, "Комната");
    harness.state_mut().plot = "Мишка машет Еве.\nЕва говорит: «Привет»".into();
    harness.run();
    shoot(&mut harness, "setup.png");
    let args = harness
        .state()
        .arguments(Task::Generate, Path::new("out"))
        .unwrap();
    let options = |name| args.iter().filter(|a| *a == name).count();
    assert_eq!((options("--character"), options("--background")), (2, 1));
    assert!(
        args.iter()
            .any(|a| a.starts_with("Ева=") && a.ends_with("Ева.png"))
    );
}

#[test]
fn explains_what_is_missing() {
    let mut harness = window();
    let app = harness.state_mut();
    let out = Path::new("out");
    assert_eq!(
        app.arguments(Task::Generate, out).unwrap_err(),
        "Напишите сюжет"
    );
    app.plot = "Мишка машет".into();
    assert!(app.arguments(Task::Generate, out).is_ok());
    app.characters[0].name = "Мишка".into();
    assert!(
        app.arguments(Task::Generate, out)
            .unwrap_err()
            .contains("Добавьте картинку")
    );
}

#[test]
fn a_rewritten_plot_can_be_undone() {
    let mut harness = window();
    let app = harness.state_mut();
    app.plot = "ну там мишка".into();
    let args = app.arguments(Task::Rewrite, Path::new("out")).unwrap();
    assert!(args.contains(&"--rewrite".to_owned()));
    assert!(args.last().unwrap().ends_with("rewritten.txt"));
    let root = worker::find_root().unwrap();
    let code = "print('{\"plot\": \"Scene 1\"}')";
    let args = ["-c".to_owned(), code.to_owned()];
    app.job = Some(worker::start(&root, &worker::python(&root), &args, || {}).unwrap());
    wait(&mut harness, |app| app.job.is_none());
    assert_eq!(harness.state().plot, "Scene 1");
    shoot(&mut harness, "rewritten.png");
    click(&mut harness, "Вернуть мой текст");
    assert_eq!(harness.state().plot, "ну там мишка");
    assert!(harness.state().draft.is_none());
}

#[test]
fn edits_are_checked_and_saved() {
    let files = Folder::new("save");
    let path = files.scenario();
    let mut harness = window();
    let ctx = harness.ctx.clone();
    harness.state_mut().ask(&ctx, Next::Open(path.clone()));
    harness.run();
    shoot(&mut harness, "fields.png");
    let field = harness.get_by_label("Реплика: bear");
    field.focus();
    field.type_text("! ");
    harness.run();
    assert!(harness.state().unsaved());
    click(&mut harness, "Сохранить правки *");
    wait(&mut harness, |app| app.saving.is_none());
    assert_eq!(harness.state().error, None);
    let read = || -> Value { serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap() };
    let line = read()["scenes"][0]["dialogue"][0]["text"].clone();
    assert!(line.as_str().unwrap().contains('!'));

    // An invalid scenario never replaces the file.
    let scenario = harness.state_mut().scenario.as_mut().unwrap();
    scenario.doc["scenes"][0]["cast"] = json!(["ghost"]);
    scenario.dirty = true;
    harness.state_mut().save(&ctx, &path, None);
    wait(&mut harness, |app| app.saving.is_none());
    assert!(
        harness
            .state()
            .error
            .as_ref()
            .unwrap()
            .contains("Не сохранено")
    );
    assert!(harness.state().unsaved());
    assert_eq!(read()["scenes"][0]["cast"], json!(["bear"]));
    assert_eq!(std::fs::read_dir(&files.0).unwrap().count(), 1);

    harness.state_mut().scenario.as_mut().unwrap().plain = true;
    harness.run();
    shoot(&mut harness, "text.png");
}

#[test]
fn saving_elsewhere_brings_the_pictures() {
    let files = Folder::new("export");
    let (pictures, target) = (files.0.join("pictures"), files.0.join("ready"));
    std::fs::create_dir_all(&pictures).unwrap();
    std::fs::create_dir_all(&target).unwrap();
    for name in ["bear.png", "room.png"] {
        files.picture(&format!("pictures/{name}"));
    }
    // Another picture already uses this name in the chosen folder.
    std::fs::write(target.join("bear.png"), "other").unwrap();
    let source = files.scenario();
    let mut doc = sample();
    let absolute = pictures.join("room.png");
    doc["assets"] =
        json!({"bear": "pictures/bear.png", "room": absolute, "twin": "pictures/bear.png"});
    doc["characters"]["bear"]["reference_assets"] = json!(["bear"]);
    for scene in doc["scenes"].as_array_mut().unwrap() {
        scene["references"] =
            json!([{"asset": "bear", "role": "character", "description": "Bear"}]);
    }
    std::fs::write(&source, doc.to_string()).unwrap();
    let original = std::fs::read(&source).unwrap();

    let mut harness = window();
    let ctx = harness.ctx.clone();
    harness.state_mut().ask(&ctx, Next::Open(source.clone()));
    let names = || {
        let mut names: Vec<_> = std::fs::read_dir(&target)
            .unwrap()
            .map(|f| f.unwrap().file_name().into_string().unwrap())
            .collect();
        names.sort();
        names
    };

    // A rejected scenario leaves nothing behind.
    let output = target.join("video.json");
    harness.state_mut().scenario.as_mut().unwrap().doc["scenes"][0]["cast"] = json!(["ghost"]);
    harness.state_mut().save(&ctx, &output, None);
    wait(&mut harness, |app| app.saving.is_none());
    assert!(harness.state().error.is_some());
    assert_eq!(names(), ["bear.png"]);

    harness.state_mut().scenario.as_mut().unwrap().doc = doc;
    harness.state_mut().save(&ctx, &output, None);
    wait(&mut harness, |app| app.saving.is_none());
    assert_eq!(harness.state().error, None);
    shoot(&mut harness, "exported.png");
    assert_eq!(
        names(),
        ["bear-2.png", "bear.png", "room.png", "video.json"]
    );
    let saved: Value = serde_json::from_slice(&std::fs::read(&output).unwrap()).unwrap();
    let expected = json!({"bear": "bear-2.png", "room": "room.png", "twin": "bear-2.png"});
    assert_eq!(saved["assets"], expected);
    let copy = std::fs::read(target.join("bear-2.png")).unwrap();
    assert_eq!(copy, std::fs::read(pictures.join("bear.png")).unwrap());
    assert_eq!(std::fs::read(target.join("bear.png")).unwrap(), b"other");
    assert_eq!(std::fs::read(&source).unwrap(), original);
    assert_eq!(harness.state().scenario.as_ref().unwrap().path, output);
}

#[test]
fn unsaved_edits_are_not_lost_silently() {
    let files = Folder::new("ask");
    let mut harness = window();
    let ctx = harness.ctx.clone();
    harness.state_mut().ask(&ctx, Next::Open(files.scenario()));
    harness.state_mut().scenario.as_mut().unwrap().dirty = true;
    harness
        .state_mut()
        .ask(&ctx, Next::Open(files.0.join("other.json")));
    harness.run();
    click(&mut harness, "Отмена");
    assert!(harness.state().unsaved());
    assert!(harness.state().question.is_none());
}

/// Needs a model server: pass its options in WRITER_UI_ARGS, or leave it empty.
#[test]
#[ignore = "runs scenario-writer"]
fn writes_a_scenario_end_to_end() {
    let files = Folder::new("live");
    let mut harness = window();
    drop_on(
        &mut harness,
        Target::Character(0),
        &files.picture("Мишка.png"),
    );
    drop_on(
        &mut harness,
        Target::Background,
        &files.picture("Комната.png"),
    );
    harness.state_mut().plot = "Мишка берёт цветок. Мишка говорит: «Это тебе».".into();
    std::fs::write(files.0.join("plot.txt"), &harness.state().plot).unwrap();
    let mut args = harness.state().arguments(Task::Generate, &files.0).unwrap();
    let extra = std::env::var("WRITER_UI_ARGS").unwrap_or_default();
    args.extend(extra.split_whitespace().map(Into::into));
    let root = worker::find_root().unwrap();
    let job = worker::start(&root, &worker::python(&root), &args, || {}).unwrap();
    harness.state_mut().job = Some(job);
    wait(&mut harness, |app| app.job.is_none());
    assert_eq!(harness.state().error, None);
    assert!(!harness.state().log.is_empty());
    click(&mut harness, "Показать сценарий");
    assert!(harness.state().page == Page::Scenario);
    harness.get_by_label_contains("Сцена 1");
}
