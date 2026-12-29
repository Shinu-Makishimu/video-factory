//! Video Factory in the browser. Run it, and the window opens by itself.

mod doc;
mod factory;
mod jobs;
mod project;
mod server;
mod view;

use std::path::PathBuf;
use std::process::{Command, ExitCode};

struct Options {
    root: Option<PathBuf>,
    port: u16,
    open: bool,
}

fn options() -> Result<Options, String> {
    let mut options = Options { root: None, port: 7860, open: true };
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        let mut value = || args.next().ok_or(format!("После {arg} нужно значение"));
        match arg.as_str() {
            "--root" => options.root = Some(value()?.into()),
            "--port" => options.port = value()?.parse().map_err(|_| "Неверный порт")?,
            "--no-open" => options.open = false,
            _ => return Err("video-factory-ui [--root ПАПКА] [--port 7860] [--no-open]".into()),
        }
    }
    Ok(options)
}

/// Show the page as a window of its own where Edge allows it.
fn show(address: &str) {
    let result = if cfg!(windows) {
        Command::new("cmd")
            .args(["/C", "start", "", "msedge", &format!("--app={address}")])
            .status()
    } else {
        Command::new("xdg-open").arg(address).status()
    };
    if !result.is_ok_and(|s| s.success()) {
        println!("Откройте {address} в браузере");
    }
}

#[tokio::main]
async fn main() -> ExitCode {
    let started = async {
        let options = options()?;
        let factory = factory::Factory::find(options.root)?;
        let listener =
            tokio::net::TcpListener::bind(("127.0.0.1", options.port)).await.map_err(|e| {
                format!("Порт {} занят: {e}. Возьмите другой через --port", options.port)
            })?;
        let port = listener.local_addr().map_err(|e| e.to_string())?.port();
        let address = format!("http://127.0.0.1:{port}");
        println!("Video Factory: {address}\nCtrl+C останавливает программу и её задания");
        if options.open {
            show(&address);
        }
        server::serve(factory, listener, port).await
    };
    match started.await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
