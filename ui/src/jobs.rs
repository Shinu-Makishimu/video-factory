//! One queue for everything that needs the GPU.

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime};

use serde_json::Value;
use tokio::sync::{Notify, broadcast};

use crate::factory::{self, Factory};
use crate::project::{self, Project};

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Kind {
    Rewrite,
    Write,
    Storyboard,
    Film,
}

impl Kind {
    pub fn title(self) -> &'static str {
        match self {
            Self::Rewrite => "Правка сюжета",
            Self::Write => "Режиссура по сюжету",
            Self::Storyboard => "Раскадровка",
            Self::Film => "Съёмка",
        }
    }
}

#[derive(Clone, PartialEq, Debug)]
pub enum State {
    Waiting,
    Running,
    Done,
    Failed(String),
    Stopped,
}

#[derive(Clone)]
pub struct Job {
    pub id: u64,
    pub project: String,
    pub title: String,
    pub kind: Kind,
    pub state: State,
    pub log: Vec<String>,
    pub began: Option<SystemTime>,
    pub clock: Option<Instant>,
    pub took: Option<Duration>,
    pub result: Option<Value>,
    args: Vec<String>,
    pid: Option<u32>,
}

impl Job {
    pub fn active(&self) -> bool {
        matches!(self.state, State::Waiting | State::Running)
    }
}

pub struct Jobs {
    list: Mutex<Vec<Job>>,
    wake: Notify,
    /// Pages listen here and ask for fresh parts of themselves.
    pub changed: broadcast::Sender<()>,
    lock: PathBuf,
}

impl Jobs {
    pub fn new(root: &Path) -> Arc<Self> {
        let config = project::read(&root.join("factory.local.json")).unwrap_or_default();
        let lock = match (config["lock"].as_str(), config["runs"].as_str()) {
            (Some(lock), _) => root.join(lock),
            (None, runs) => root.join(runs.unwrap_or("runs")).join("factory.lock"),
        };
        Arc::new(Self {
            list: Mutex::default(),
            wake: Notify::new(),
            changed: broadcast::channel(16).0,
            lock,
        })
    }

    fn tell(&self) {
        let _ = self.changed.send(());
    }

    pub fn all(&self) -> Vec<Job> {
        self.list.lock().unwrap().clone()
    }

    /// The newest job of a project, of one kind or of any.
    pub fn latest(&self, project: &str, kinds: &[Kind]) -> Option<Job> {
        let list = self.list.lock().unwrap();
        list.iter().rev().find(|j| j.project == project && kinds.contains(&j.kind)).cloned()
    }

    pub fn add(&self, project: &Project, kind: Kind, args: Vec<String>) -> Result<u64, String> {
        let mut list = self.list.lock().unwrap();
        if list.iter().any(|j| j.project == project.id && j.active()) {
            return Err("У этого проекта уже есть задание в очереди".into());
        }
        let id = list.last().map_or(1, |j| j.id + 1);
        list.push(Job {
            id,
            project: project.id.clone(),
            title: project.title(),
            kind,
            state: State::Waiting,
            log: Vec::new(),
            began: None,
            clock: None,
            took: None,
            result: None,
            args,
            pid: None,
        });
        drop(list);
        self.wake.notify_one();
        self.tell();
        Ok(id)
    }

    fn update(&self, id: u64, change: impl FnOnce(&mut Job)) {
        if let Some(job) = self.list.lock().unwrap().iter_mut().find(|j| j.id == id) {
            change(job);
        }
        self.tell();
    }

    pub async fn stop(&self, id: u64) {
        let mut pid = None;
        self.update(id, |job| {
            if job.active() {
                job.state = State::Stopped;
                pid = job.pid;
            }
        });
        if let Some(pid) = pid {
            factory::kill(pid).await;
        }
    }

    pub async fn stop_all(&self) {
        let active: Vec<u64> = self.all().iter().filter(|j| j.active()).map(|j| j.id).collect();
        for id in active {
            self.stop(id).await;
        }
    }

    /// Whether a render started elsewhere holds the lock of the factory.
    pub fn busy_elsewhere(&self) -> bool {
        let running = self.list.lock().unwrap().iter().any(|j| j.pid.is_some());
        let file = std::fs::OpenOptions::new().read(true).write(true).open(&self.lock);
        !running && file.is_ok_and(|f| f.try_lock().is_err())
    }

    /// Take jobs one by one for as long as the program lives.
    pub async fn work(self: Arc<Self>, factory: Factory) {
        loop {
            let next = self.all().into_iter().find(|j| j.state == State::Waiting);
            let Some(job) = next else {
                self.wake.notified().await;
                continue;
            };
            if self.busy_elsewhere() {
                tokio::time::sleep(Duration::from_secs(3)).await;
                continue;
            }
            let result = self.perform(&factory, &job).await;
            self.update(job.id, |j| {
                j.pid = None;
                j.took = j.clock.map(|c| c.elapsed());
                if j.state == State::Running {
                    match result {
                        Ok(value) => {
                            j.result = Some(value);
                            j.state = State::Done;
                        }
                        Err(error) => j.state = State::Failed(error),
                    }
                }
            });
        }
    }

    async fn perform(&self, factory: &Factory, job: &Job) -> Result<Value, String> {
        let module = match job.kind {
            Kind::Rewrite | Kind::Write => "video_factory.writer",
            Kind::Storyboard | Kind::Film => "video_factory",
        };
        let mut child = None;
        let mut failure = None;
        self.update(job.id, |j| {
            // The user may have stopped it a moment ago.
            if j.state != State::Waiting {
                return;
            }
            j.state = State::Running;
            j.began = Some(SystemTime::now());
            j.clock = Some(Instant::now());
            match factory.spawn(module, &j.args) {
                Ok(started) => {
                    j.pid = started.id();
                    child = Some(started);
                }
                Err(error) => failure = Some(error),
            }
        });
        let Some(mut child) = child else {
            return Err(failure.unwrap_or_else(|| "Остановлено".into()));
        };
        let result =
            factory::finish(&mut child, |line| self.update(job.id, |j| j.log.push(line))).await?;
        // A stopped writer must not touch the files any more.
        let running = self.all().iter().any(|j| j.id == job.id && j.state == State::Running);
        if running {
            settle(&factory.root, job)?;
        }
        Ok(result)
    }
}

/// Put what the writer made in its place. The old version can be returned.
fn settle(root: &Path, job: &Job) -> Result<(), String> {
    let project = Project::open(root, &job.project)?;
    match job.kind {
        Kind::Rewrite => {
            let text =
                std::fs::read_to_string(project.rewritten_file()).map_err(|e| e.to_string())?;
            project::write(&project.own_plot_file(), &project.plot())?;
            project::write(&project.plot_file(), &text)
        }
        Kind::Write => {
            project.replace(&project.fresh_file())?;
            let story = project.fresh_file().with_extension("story.txt");
            let _ = std::fs::rename(story, project.story_file());
            project.discard()
        }
        _ => Ok(()),
    }
}
