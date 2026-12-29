#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod app;
mod direction;
mod scenario;
mod v4;
mod worker;

fn main() -> eframe::Result {
    let options = eframe::NativeOptions {
        viewport: eframe::egui::ViewportBuilder::default()
            .with_inner_size([1000.0, 820.0])
            .with_min_inner_size([640.0, 480.0]),
        ..Default::default()
    };
    eframe::run_native(
        "Scenario Writer",
        options,
        Box::new(|cc| {
            app::load_fonts(&cc.egui_ctx);
            Ok(Box::new(app::App::new(worker::find_root())))
        }),
    )
}
