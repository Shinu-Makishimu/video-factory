//! The window: pictures and plot on one page, the finished scenario on the other.

use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use eframe::egui::{
    self, Align2, Button, Color32, ComboBox, Context, DragValue, FontId, Pos2, Rect, RichText,
    ScrollArea, Sense, Stroke, StrokeKind, TextEdit, TextureHandle, Ui, Vec2,
};

use crate::scenario::{Draft, Scenario};
use crate::worker::{self, Event, Job};

const PICTURES: [&str; 4] = ["png", "jpg", "jpeg", "webp"];
/// scenario-writer accepts nine pictures, one of them is the background.
const MAX_CHARACTERS: usize = 8;
const FORMATS: [(&str, &str); 3] = [
    ("16:9", "16:9 горизонтальный"),
    ("9:16", "9:16 вертикальный"),
    ("1:1", "1:1 квадрат"),
];
const CARD: Vec2 = Vec2::new(190.0, 190.0);

#[derive(Default)]
struct Slot {
    name: String,
    picture: Option<(PathBuf, TextureHandle)>,
}

impl Slot {
    fn set(&mut self, ctx: &Context, path: &Path) -> Result<(), String> {
        let image = image::open(path)
            .map_err(|e| format!("Не удалось открыть {}: {e}", path.display()))?
            .thumbnail(384, 384)
            .to_rgba8();
        let size = [image.width() as usize, image.height() as usize];
        let pixels = egui::ColorImage::from_rgba_unmultiplied(size, &image);
        let texture = ctx.load_texture(path.to_string_lossy(), pixels, Default::default());
        self.picture = Some((path.to_owned(), texture));
        if self.name.trim().is_empty() {
            let stem = path.file_stem().unwrap_or_default().to_string_lossy();
            self.name = stem.replace('=', " ");
        }
        Ok(())
    }

    fn argument(&self) -> Option<String> {
        let (path, _) = self.picture.as_ref()?;
        Some(format!("{}={}", self.name.trim(), path.display()))
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Target {
    Character(usize),
    Background,
}

#[derive(Clone, Copy, PartialEq)]
enum Task {
    /// Turn the rough draft into a clear plot.
    Rewrite,
    /// Write the scenario.
    Generate,
}

#[derive(PartialEq)]
enum Page {
    Setup,
    Scenario,
}

/// What to do once the user has decided about unsaved edits.
#[derive(Clone, PartialEq)]
enum Next {
    Open(PathBuf),
    Close,
}

enum Question {
    Rendering(Task),
    Unsaved(Next),
    Running,
}

pub struct App {
    root: Option<PathBuf>,
    characters: Vec<Slot>,
    background: Slot,
    plot: String,
    /// The user's own text before the last rewrite.
    draft: Option<String>,
    timed: bool,
    seconds: u32,
    format: usize,
    page: Page,
    job: Option<Job>,
    log: Vec<String>,
    error: Option<String>,
    notice: Option<String>,
    result: Option<PathBuf>,
    scenario: Option<Scenario>,
    saving: Option<(Job, Draft, Option<Next>)>,
    question: Option<Question>,
    cards: Vec<(Target, Rect)>,
    closing: bool,
}

impl App {
    pub fn new(root: Option<PathBuf>) -> Self {
        let error = root.is_none().then(|| {
            "Не нашёл папку video-factory с окружением .venv. Запустите программу из неё".into()
        });
        Self {
            root,
            characters: vec![Slot::default()],
            background: Slot::default(),
            plot: String::new(),
            draft: None,
            timed: false,
            seconds: 60,
            format: 0,
            page: Page::Setup,
            job: None,
            log: Vec::new(),
            error,
            notice: None,
            result: None,
            scenario: None,
            saving: None,
            question: None,
            cards: Vec::new(),
            closing: false,
        }
    }

    /// Arguments for scenario-writer, or what the user still has to fill in.
    fn arguments(&self, task: Task, folder: &Path) -> Result<Vec<String>, String> {
        if self.plot.trim().is_empty() {
            return Err("Напишите сюжет".into());
        }
        let mut args: Vec<String> = ["-m", "video_factory.writer"].map(Into::into).into();
        let mut names: Vec<&str> = Vec::new();
        let people = self.characters.iter().map(|s| ("--character", s));
        for (option, slot) in people.chain([("--background", &self.background)]) {
            let name = slot.name.trim();
            let Some(value) = slot.argument() else {
                if name.is_empty() {
                    continue;
                }
                return Err(format!("Добавьте картинку для «{name}» или уберите имя"));
            };
            if name.is_empty() {
                return Err("У каждой картинки должно быть имя".into());
            }
            if name.contains('=') {
                return Err(format!("Уберите знак «=» из имени «{name}»"));
            }
            if names.contains(&name) {
                return Err(format!("Имя «{name}» повторяется"));
            }
            names.push(name);
            args.extend([option.into(), value]);
        }
        args.extend(["--format".into(), FORMATS[self.format].0.into()]);
        if self.timed {
            args.extend(["--duration".into(), self.seconds.to_string()]);
        }
        let output = match task {
            Task::Rewrite => {
                args.push("--rewrite".into());
                "rewritten.txt"
            }
            Task::Generate => "direction.json",
        };
        for (option, file) in [("--story-file", "plot.txt"), ("--out", output)] {
            args.extend([option.into(), folder.join(file).display().to_string()]);
        }
        Ok(args)
    }

    /// Start a task unless a render is using the GPU.
    fn request(&mut self, ctx: &Context, task: Task) {
        if worker::rendering() {
            self.question = Some(Question::Rendering(task));
        } else {
            self.run(ctx, task);
        }
    }

    fn run(&mut self, ctx: &Context, task: Task) {
        self.error = None;
        self.notice = None;
        if let Err(error) = self.launch(ctx, task) {
            self.error = Some(error);
        }
    }

    fn launch(&mut self, ctx: &Context, task: Task) -> Result<(), String> {
        let root = self.root.clone().ok_or("Не найдена папка video-factory")?;
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |d| d.as_millis());
        let folder = root.join("private/scenarios").join(stamp.to_string());
        let args = self.arguments(task, &folder)?;
        std::fs::create_dir_all(&folder).map_err(|e| e.to_string())?;
        std::fs::write(folder.join("plot.txt"), &self.plot).map_err(|e| e.to_string())?;
        self.log.clear();
        if task == Task::Generate {
            self.result = None;
        }
        let ctx = ctx.clone();
        let wake = move || ctx.request_repaint();
        self.job = Some(worker::start(&root, &worker::python(&root), &args, wake)?);
        Ok(())
    }

    fn poll(&mut self, ctx: &Context) {
        let events: Vec<_> = self.job.iter().flat_map(|j| j.events.try_iter()).collect();
        for event in events {
            match event {
                Event::Log(line) => self.log.push(line),
                Event::Done(result) => {
                    self.job = None;
                    match result {
                        Ok(value) if value["plot"].is_string() => {
                            let text = value["plot"].as_str().unwrap_or_default().to_owned();
                            self.draft = Some(std::mem::replace(&mut self.plot, text));
                            self.notice =
                                Some("Сюжет переписан. Прочитайте и поправьте его".into());
                        }
                        Ok(value) => {
                            self.result = value["written"].as_str().map(PathBuf::from);
                            self.notice = Some("Сценарий готов".into());
                        }
                        Err(error) => self.error = Some(error),
                    }
                }
            }
        }
        let checked = self.saving.as_ref().and_then(|(job, ..)| {
            job.events.try_iter().find_map(|e| match e {
                Event::Done(result) => Some(result),
                Event::Log(_) => None,
            })
        });
        if let Some(result) = checked
            && let Some((_, draft, next)) = self.saving.take()
            && let Some(scenario) = &mut self.scenario
        {
            let before = scenario.path.clone();
            let saved = match result {
                Ok(_) => scenario.saved(draft),
                Err(error) => {
                    draft.discard();
                    Err(error)
                }
            };
            match saved {
                Ok(()) => {
                    if self.result.as_ref() == Some(&before) {
                        // «Показать сценарий» returns to the saved copy, not the old file.
                        self.result = None;
                    }
                    let path = scenario.path.display();
                    self.notice = Some(format!("Сохранено и проверено: {path}"));
                    if let Some(next) = next {
                        self.proceed(ctx, next);
                    }
                }
                Err(error) => {
                    self.error = Some(format!("Не сохранено. {error}"));
                }
            }
        }
    }

    /// Save only what video-factory accepts: check a draft, then replace the file.
    fn save(&mut self, ctx: &Context, target: &Path, next: Option<Next>) {
        self.error = None;
        self.notice = None;
        let (Some(root), Some(scenario)) = (&self.root, &self.scenario) else {
            return;
        };
        let started = scenario.write_draft(target).and_then(|draft| {
            let file = draft.path.display().to_string();
            let mut args: Vec<String> = ["-m", "video_factory"].map(Into::into).into();
            if scenario.is_direction() {
                args.extend(["direct".into(), file, "--until".into(), "lint".into()]);
            } else {
                args.extend(["validate".into(), file]);
            }
            let ctx = ctx.clone();
            let wake = move || ctx.request_repaint();
            match worker::start(root, &worker::python(root), &args, wake) {
                Ok(job) => Ok((job, draft, next)),
                Err(error) => {
                    draft.discard();
                    Err(error)
                }
            }
        });
        match started {
            Ok(saving) => self.saving = Some(saving),
            Err(error) => self.error = Some(error),
        }
    }

    fn unsaved(&self) -> bool {
        self.scenario.as_ref().is_some_and(|s| s.dirty)
    }

    /// Go on, unless edits would be lost.
    fn ask(&mut self, ctx: &Context, next: Next) {
        if self.unsaved() {
            self.question = Some(Question::Unsaved(next));
        } else {
            self.proceed(ctx, next);
        }
    }

    fn proceed(&mut self, ctx: &Context, next: Next) {
        match next {
            Next::Open(path) => match Scenario::load(&path) {
                Ok(scenario) => {
                    self.scenario = Some(scenario);
                    self.page = Page::Scenario;
                    self.error = None;
                }
                Err(error) => self.error = Some(error),
            },
            Next::Close => {
                self.closing = true;
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            }
        }
    }

    fn slot(&mut self, target: Target) -> &mut Slot {
        match target {
            Target::Character(i) => &mut self.characters[i],
            Target::Background => &mut self.background,
        }
    }

    fn free_target(&mut self) -> Option<Target> {
        if let Some(i) = self.characters.iter().position(|s| s.picture.is_none()) {
            return Some(Target::Character(i));
        }
        if self.background.picture.is_none() {
            return Some(Target::Background);
        }
        if self.characters.len() == MAX_CHARACTERS {
            return None;
        }
        self.characters.push(Slot::default());
        Some(Target::Character(self.characters.len() - 1))
    }

    /// The first file goes to the card under the cursor, the rest to free cards.
    fn accept(&mut self, ctx: &Context, files: &[PathBuf], mut target: Option<Target>) {
        self.error = None;
        for path in files {
            let kind = path.extension().unwrap_or_default().to_ascii_lowercase();
            let kind = kind.to_string_lossy();
            let result = if PICTURES.contains(&&*kind) {
                match target.take().or_else(|| self.free_target()) {
                    Some(target) => self.slot(target).set(ctx, path),
                    None => Err(format!("Можно не больше {MAX_CHARACTERS} персонажей")),
                }
            } else if kind == "txt" {
                self.read_plot(path)
            } else {
                Err(format!(
                    "{}: нужна картинка PNG, JPG или WebP",
                    path.display()
                ))
            };
            if let Err(error) = result {
                self.error = Some(error);
            }
        }
    }

    fn read_plot(&mut self, path: &Path) -> Result<(), String> {
        let text = std::fs::read_to_string(path)
            .map_err(|e| format!("Не удалось прочитать {}: {e}", path.display()))?;
        self.plot = text.trim_start_matches('\u{feff}').to_owned();
        Ok(())
    }

    fn drops(&mut self, ctx: &Context) {
        let files: Vec<PathBuf> = ctx.input(|i| {
            let dropped = i.raw.dropped_files.iter();
            dropped.map(|f| f.path().to_owned()).collect()
        });
        if !files.is_empty() && self.page == Page::Setup && self.job.is_none() {
            let target = self.card_under_cursor(ctx);
            self.accept(ctx, &files, target);
        }
    }

    fn card_under_cursor(&self, ctx: &Context) -> Option<Target> {
        let at = cursor(ctx)?;
        let hit = self.cards.iter().find(|(_, rect)| rect.contains(at));
        hit.map(|(target, _)| *target)
    }

    fn card(&mut self, ui: &mut Ui, target: Target, hint: &str, aimed: Option<Target>) -> bool {
        let mut remove = false;
        let removable = match target {
            Target::Character(_) => self.characters.len() > 1,
            Target::Background => false,
        };
        let mut chosen = None;
        let slot = self.slot(target);
        let rect = ui
            .vertical(|ui| {
                ui.set_width(CARD.x);
                let (rect, response) = ui.allocate_exact_size(CARD, Sense::click());
                let visuals = ui.style().interact(&response);
                let stroke = if aimed == Some(target) {
                    Stroke::new(3.0, ui.visuals().selection.stroke.color)
                } else {
                    visuals.bg_stroke
                };
                let fill = ui.visuals().extreme_bg_color;
                ui.painter()
                    .rect(rect, 8.0, fill, stroke, StrokeKind::Inside);
                if let Some((_, texture)) = &slot.picture {
                    let size = texture.resolution_vec2();
                    let inner = rect.shrink(6.0);
                    let scale = (inner.width() / size.x).min(inner.height() / size.y);
                    let place = Rect::from_center_size(inner.center(), size * scale);
                    let uv = Rect::from_min_max(Pos2::ZERO, Pos2::new(1.0, 1.0));
                    ui.painter().image(texture.id(), place, uv, Color32::WHITE);
                } else {
                    ui.painter().text(
                        rect.center(),
                        Align2::CENTER_CENTER,
                        "Перетащите картинку\nили нажмите",
                        FontId::proportional(14.0),
                        ui.visuals().weak_text_color(),
                    );
                }
                if response.clicked() {
                    chosen = rfd::FileDialog::new()
                        .add_filter("Картинки", &PICTURES)
                        .pick_file();
                }
                ui.add(
                    TextEdit::singleline(&mut slot.name)
                        .hint_text(hint)
                        .desired_width(CARD.x),
                );
                ui.horizontal(|ui| {
                    if slot.picture.is_some() && ui.small_button("Очистить").clicked() {
                        *slot = Slot::default();
                    }
                    remove = removable && ui.small_button("Удалить").clicked();
                });
                rect
            })
            .inner;
        self.cards.push((target, rect.intersect(ui.clip_rect())));
        if let Some(path) = chosen {
            self.accept(ui.ctx(), &[path], Some(target));
        }
        remove
    }

    fn setup(&mut self, ui: &mut Ui) {
        let hovering = ui.input(|i| !i.raw.hovered_files.is_empty());
        let aimed = hovering.then(|| self.card_under_cursor(ui.ctx())).flatten();
        if hovering {
            // Windows reports no cursor movement during a drag, so keep looking.
            ui.ctx().request_repaint();
        }
        self.cards.clear();
        let idle = self.job.is_none();
        ui.add_enabled_ui(idle, |ui| {
            ui.heading("Персонажи");
            let mut removed = None;
            ui.horizontal_wrapped(|ui| {
                for i in 0..self.characters.len() {
                    let hint = format!("Имя персонажа {}", i + 1);
                    if self.card(ui, Target::Character(i), &hint, aimed) {
                        removed = Some(i);
                    }
                }
            });
            if let Some(i) = removed {
                self.characters.remove(i);
            }
            let room = self.characters.len() < MAX_CHARACTERS;
            if ui
                .add_enabled(room, Button::new("+ Добавить персонажа"))
                .clicked()
            {
                self.characters.push(Slot::default());
            }
            ui.add_space(12.0);
            ui.heading("Фон");
            self.card(ui, Target::Background, "Название места", aimed);
            ui.add_space(12.0);
            ui.horizontal(|ui| {
                ui.heading("Сюжет");
                if ui.button("Взять из файла").clicked()
                    && let Some(path) = rfd::FileDialog::new()
                        .add_filter("Текст", &["txt"])
                        .pick_file()
                    && let Err(error) = self.read_plot(&path)
                {
                    self.error = Some(error);
                }
                let written = self.root.is_some() && !self.plot.trim().is_empty();
                if ui
                    .add_enabled(written, Button::new("Переписать как сценарист"))
                    .on_hover_text("Сделать из черновика ясный сюжет по сценам")
                    .clicked()
                {
                    self.request(ui.ctx(), Task::Rewrite);
                }
                if self.draft.is_some() && ui.button("Вернуть мой текст").clicked() {
                    self.plot = self.draft.take().unwrap_or_default();
                }
            });
            ui.add(
                TextEdit::multiline(&mut self.plot)
                    .hint_text("Что происходит, по порядку. Реплики так: Имя говорит: «Текст»")
                    .desired_rows(8)
                    .desired_width(f32::INFINITY),
            );
            ui.add_space(8.0);
            ui.horizontal_wrapped(|ui| {
                ComboBox::from_label("Формат")
                    .selected_text(FORMATS[self.format].1)
                    .show_ui(ui, |ui| {
                        for (i, (_, label)) in FORMATS.iter().enumerate() {
                            ui.selectable_value(&mut self.format, i, *label);
                        }
                    });
                ui.checkbox(&mut self.timed, "Задать длину");
                ui.add_enabled(
                    self.timed,
                    DragValue::new(&mut self.seconds)
                        .range(5..=600)
                        .suffix(" с"),
                );
            });
        });
        if !self.log.is_empty() {
            ui.add_space(12.0);
            ui.heading("Ход работы");
            ui.label(self.log.join("\n"));
        }
    }

    fn toolbar(&mut self, ui: &mut Ui) {
        ui.add_space(6.0);
        ui.horizontal_wrapped(|ui| {
            if self.page == Page::Setup {
                self.setup_buttons(ui);
            } else {
                self.scenario_buttons(ui);
            }
        });
        if let Some(error) = &self.error {
            ui.colored_label(ui.visuals().error_fg_color, error);
        } else if let Some(notice) = &self.notice {
            ui.label(notice);
        }
        ui.add_space(6.0);
    }

    fn setup_buttons(&mut self, ui: &mut Ui) {
        if self.job.is_some() {
            if ui.button("Остановить").clicked()
                && let Some(job) = &self.job
            {
                job.stop();
            }
            ui.spinner();
            ui.label(self.log.last().map_or("Запускаю", |l| l.trim()));
            return;
        }
        let ready = self.root.is_some();
        let button = Button::new(RichText::new("Сгенерировать").strong());
        if ui.add_enabled(ready, button).clicked() {
            self.request(ui.ctx(), Task::Generate);
        }
        let shown = self.scenario.as_ref().map(|s| &s.path);
        let opened = shown.is_some() && (self.result.is_none() || self.result.as_ref() == shown);
        let available = opened || self.result.is_some();
        if ui
            .add_enabled(available, Button::new("Показать сценарий"))
            .clicked()
        {
            if opened {
                self.page = Page::Scenario;
            } else if let Some(path) = self.result.clone() {
                self.ask(ui.ctx(), Next::Open(path));
            }
        }
        if ui.button("Открыть JSON").clicked()
            && let Some(path) = rfd::FileDialog::new()
                .add_filter("Сценарий", &["json"])
                .pick_file()
        {
            self.ask(ui.ctx(), Next::Open(path));
        }
    }

    fn scenario_buttons(&mut self, ui: &mut Ui) {
        if ui.button("Назад").clicked() {
            self.page = Page::Setup;
        }
        let busy = self.saving.is_some();
        let Some(scenario) = &mut self.scenario else {
            return;
        };
        ui.selectable_value(&mut scenario.plain, false, "Поля");
        ui.selectable_value(&mut scenario.plain, true, "Текст");
        if ui.button("Скопировать текст").clicked() {
            ui.ctx().copy_text(scenario.text());
        }
        let label = if scenario.dirty {
            "Сохранить правки *"
        } else {
            "Сохранить правки"
        };
        let save = ui.add_enabled(scenario.dirty && !busy, Button::new(label));
        let export = ui
            .add_enabled(!busy, Button::new("Сохранить JSON"))
            .on_hover_text("В выбранную папку, вместе с картинками");
        let path = scenario.path.clone();
        ui.label(RichText::new(path.display().to_string()).weak());
        if save.clicked() {
            self.save(ui.ctx(), &path, None);
        } else if export.clicked() {
            let name = path.file_name().unwrap_or_default().to_string_lossy();
            if let Some(target) = rfd::FileDialog::new()
                .add_filter("Сценарий", &["json"])
                .set_file_name(name)
                .save_file()
            {
                self.save(ui.ctx(), &target, None);
            }
        }
    }

    fn dialog(&mut self, ctx: &Context) {
        let Some(question) = &self.question else {
            return;
        };
        let (text, buttons): (_, &[&str]) = match question {
            Question::Rendering(_) => (
                "Сейчас идёт рендер видео. Модель займёт ту же видеокарту: рендер может \
                 замедлиться или упасть.",
                &["Всё равно запустить", "Отмена"],
            ),
            Question::Unsaved(_) => (
                "В сценарии есть несохранённые правки.",
                &["Сохранить", "Не сохранять", "Отмена"],
            ),
            Question::Running => (
                "Сценарий ещё пишется. Если закрыть окно, работа пропадёт.",
                &["Закрыть", "Отмена"],
            ),
        };
        let mut pressed = None;
        egui::Modal::new(egui::Id::unique("question")).show(ctx, |ui| {
            ui.set_max_width(380.0);
            ui.label(text);
            ui.add_space(8.0);
            ui.horizontal(|ui| {
                for button in buttons {
                    if ui.button(*button).clicked() {
                        pressed = Some(*button);
                    }
                }
            });
        });
        let Some(pressed) = pressed else {
            return;
        };
        match (self.question.take(), pressed) {
            (_, "Отмена") | (None, _) => {}
            (Some(Question::Rendering(task)), _) => self.run(ctx, task),
            (Some(Question::Running), _) => {
                self.job = None;
                self.ask(ctx, Next::Close);
            }
            (Some(Question::Unsaved(next)), "Сохранить") => {
                if let Some(path) = self.scenario.as_ref().map(|s| s.path.clone()) {
                    self.save(ctx, &path, Some(next));
                }
            }
            (Some(Question::Unsaved(next)), _) => {
                if let Some(scenario) = &mut self.scenario {
                    scenario.dirty = false;
                }
                self.proceed(ctx, next);
            }
        }
    }

    fn guard_close(&mut self, ctx: &Context) {
        if self.closing || !ctx.input(|i| i.viewport().close_requested()) {
            return;
        }
        if self.job.is_some() {
            self.question = Some(Question::Running);
        } else if self.unsaved() {
            self.question = Some(Question::Unsaved(Next::Close));
        } else {
            return;
        }
        ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose);
    }
}

impl eframe::App for App {
    fn ui(&mut self, ui: &mut Ui, _frame: &mut eframe::Frame) {
        let ctx = ui.ctx().clone();
        self.poll(&ctx);
        self.drops(&ctx);
        self.guard_close(&ctx);
        egui::Panel::bottom("toolbar").show(ui, |ui| self.toolbar(ui));
        egui::CentralPanel::default().show(ui, |ui| {
            let page = self.page == Page::Setup;
            ScrollArea::vertical()
                .id_salt(page)
                .auto_shrink(false)
                .show(ui, |ui| match (&self.page, &mut self.scenario) {
                    (Page::Scenario, Some(scenario)) => {
                        ui.add_enabled_ui(self.saving.is_none(), |ui| scenario.ui(ui));
                    }
                    _ => self.setup(ui),
                });
        });
        self.dialog(&ctx);
    }
}

/// Add system fonts behind the built-in one, which lacks many symbols.
pub fn load_fonts(ctx: &Context) {
    let Some(windows) = std::env::var_os("SystemRoot") else {
        return;
    };
    let mut fonts = egui::FontDefinitions::default();
    for name in ["segoeui.ttf", "seguisym.ttf"] {
        let Ok(bytes) = std::fs::read(Path::new(&windows).join("Fonts").join(name)) else {
            continue;
        };
        let data = egui::FontData::from_owned(bytes);
        fonts.font_data.insert(name.into(), data.into());
        for family in fonts.families.values_mut() {
            family.push(name.into());
        }
    }
    ctx.set_fonts(fonts);
}

/// Cursor position in window points. egui does not learn it while files are dragged.
fn cursor(ctx: &Context) -> Option<Pos2> {
    #[cfg(windows)]
    if let Some(window) = ctx.input(|i| i.viewport().inner_rect) {
        use windows_sys::Win32::{Foundation::POINT, UI::WindowsAndMessaging::GetCursorPos};
        let mut point = POINT { x: 0, y: 0 };
        // SAFETY: the pointer is valid for the whole call.
        if unsafe { GetCursorPos(&raw mut point) } != 0 {
            let at = Pos2::new(point.x as f32, point.y as f32) / ctx.pixels_per_point();
            return Some(at - window.min.to_vec2());
        }
    }
    ctx.input(|i| i.pointer.latest_pos())
}

#[cfg(test)]
mod tests;
